import ctypes
import datetime
import json
import os
import random
import re
import subprocess
import urllib.parse
import webbrowser
from config import REMINDERS_PATH, ensure_data_dir
from intent_learner import AdaptiveIntentLearner, normalize_text
from pc_index import PcResourceIndex

WM_CLOSE = 0x0010
SW_MINIMIZE = 6
VK_CONTROL = 0x11
VK_W = 0x57
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3


def _send_vk(vk_code: int):
    try:
        user32 = ctypes.windll.user32
        user32.keybd_event(vk_code, 0, 0, 0)
        user32.keybd_event(vk_code, 0, 2, 0)
    except Exception:
        pass


def _close_active_tab():
    try:
        user32 = ctypes.windll.user32
        user32.keybd_event(VK_CONTROL, 0, 0, 0)
        user32.keybd_event(VK_W, 0, 0, 0)
        user32.keybd_event(VK_W, 0, 2, 0)
        user32.keybd_event(VK_CONTROL, 0, 2, 0)
        return True
    except Exception:
        return False


def get_active_window_hwnd() -> int:
    try:
        return int(ctypes.windll.user32.GetForegroundWindow())
    except Exception:
        return 0


def _close_tab_or_window_by_name(target_name: str) -> tuple[bool, str]:
    """
    Finds a visible window whose title contains target_name (e.g. 'youtube', 'chatgpt', 'gemini').
    If it's a browser window, brings it to focus and sends Ctrl+W to close that tab;
    otherwise sends WM_CLOSE to that window. Never opens anything.
    """
    t = target_name.lower().strip()
    aliases = {"yt": "youtube", "gpt": "chatgpt", "gem": "gemini", "bro": "brave"}
    needle = aliases.get(t, t)
    matches = []

    try:
        user32 = ctypes.windll.user32
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value
            if needle in title.lower():
                matches.append((hwnd, title))
            return True

        user32.EnumWindows(WNDENUMPROC(cb), 0)
        if matches:
            hwnd, title = matches[0]
            tl = title.lower()
            is_browser = any(b in tl for b in ("chrome", "brave", "edge", "firefox", "opera", "mozilla"))
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
            if is_browser:
                import time as _t
                _t.sleep(0.08)
                _close_active_tab()
                return True, f"Closed {needle} tab."
            close_window_hwnd(hwnd)
            return True, f"Closed {needle}."
    except Exception:
        pass
    return False, f"I didn't see {needle} open."


def close_window_hwnd(hwnd: int) -> bool:
    try:
        target = hwnd or get_active_window_hwnd()
        if target:
            ctypes.windll.user32.PostMessageW(target, WM_CLOSE, 0, 0)
            return True
    except Exception:
        pass
    return False


def minimize_window_hwnd(hwnd: int) -> bool:
    try:
        target = hwnd or get_active_window_hwnd()
        if target:
            ctypes.windll.user32.ShowWindow(target, SW_MINIMIZE)
            return True
    except Exception:
        pass
    return False


ALLOWLISTED_CLOSE_PROCS = {
    "chrome": "chrome.exe",
    "google chrome": "chrome.exe",
    "brave": "brave.exe",
    "bro": "brave.exe",
    "edge": "msedge.exe",
    "microsoft edge": "msedge.exe",
    "firefox": "firefox.exe",
    "notepad": "notepad.exe",
    "notes": "notepad.exe",
    "calculator": "CalculatorApp.exe",
    "vs code": "Code.exe",
    "vscode": "Code.exe",
    "visual studio code": "Code.exe",
    "whatsapp": "WhatsApp.exe",
    "spotify": "Spotify.exe",
    "discord": "Discord.exe",
    "explorer": "explorer.exe",
    "outlook": "olk.exe",
    "microsoft outlook": "olk.exe",
}


class WindowsCommandRouter:
    """
    Allow-listed, offline-capable Windows command engine.
    """

    def __init__(
        self,
        learner: AdaptiveIntentLearner,
        pc_index: PcResourceIndex,
        on_hide_window=None,
        on_quit_self=None,
        on_open_self=None,
        get_target_hwnd=None,
        memory=None,
        brain=None,
        get_cfg=None,
    ):
        self.learner = learner
        self.pc_index = pc_index
        self.on_hide_window = on_hide_window
        self.on_quit_self = on_quit_self
        self.on_open_self = on_open_self
        self.get_target_hwnd = get_target_hwnd
        self.memory = memory
        self.brain = brain
        self.get_cfg = get_cfg
        self.last_opened_kind = "window"  # "tab" | "window"
        self.last_opened_app = ""  # "youtube" | "brave" | "google" | "chrome" | "whatsapp" | "files"
        self.pending_confirmation = None  # {"action": callable, "description": str}

    def execute(self, raw_text: str) -> dict:
        text = (raw_text or "").strip()
        if not text:
            return {"ok": False, "reply": "Say it again.", "intent_id": "empty"}

        if self.memory:
            self.memory.add_turn("user", text)

        res = self._execute_inner(text)
        if self.memory:
            self.memory.add_turn("assistant", res.get("reply", ""), res.get("intent_id", ""))
            self.memory.log_execution(text, res.get("intent_id", "unknown"), "", bool(res.get("ok")))
        return res

    def _execute_inner(self, text: str) -> dict:
        stripped = re.sub(r"^(hey|hi|ok|okay)\s+(ana|anna|hana|hannah)[,\s]*", "", text, flags=re.I).strip()
        stripped = re.sub(
            r"^(?:hey|ok|okay|please|can you|could you|would you)\s+(?=(?:open|close|exit|quit|kill|stop|shut|minimize|minimise|search|find|look|what|who|how|when|where|tell|play|pause|next|prev|volume|turn|create|remind|remember|forget|recall)\b)",
            "",
            stripped,
            flags=re.I,
        ).strip()
        stripped = re.sub(r"[.?!,]+$", "", stripped).strip()
        norm = normalize_text(stripped)
        if not norm:
            return {"ok": True, "reply": "Yes, I'm listening.", "intent_id": "greeting"}

        # Handle pending confirmation ("yes" / "haan" / "confirm" vs "no" / "cancel")
        if self.pending_confirmation is not None:
            pending = self.pending_confirmation
            if norm in ("yes", "yeah", "yep", "haan", "ha", "confirm", "do it", "ok", "okay", "sure"):
                self.pending_confirmation = None
                return pending["action"]()
            if norm in ("no", "nope", "nahi", "cancel", "stop", "dont", "don t"):
                self.pending_confirmation = None
                return {"ok": True, "reply": "Cancelled.", "intent_id": "cancelled"}
            self.pending_confirmation = None

        # 0. Bare "open" / "open hey" / "open yourself" -> open Hey Settings & Phone Link window
        if norm in ("open", "open hey", "open yourself", "open hey settings", "show hey", "phone link"):
            if self.on_open_self:
                self.on_open_self()
            return {"ok": True, "reply": "Opening Hey settings.", "intent_id": "open_self"}

        # 1. Close Hey orb ("close yourself", "close hey", "hide") -> hides orb while keeping Hey listening alive!
        if norm in ("exit hey completely", "shut down hey", "quit hey completely"):
            if self.on_quit_self:
                self.on_quit_self()
            return {"ok": True, "reply": "Goodbye.", "intent_id": "close_self", "quit_self": True}

        if norm in ("close yourself", "close hey", "exit hey", "quit hey", "quit", "exit", "shut down yourself", "turn off hey"):
            if self.on_hide_window:
                self.on_hide_window()
            return {"ok": True, "reply": "Okay, call me when you need me.", "intent_id": "hide_ana", "hide": True}

        # 2. Minimize active window ("minimize window", "minimize it", "minimize")
        if norm in ("minimize", "minimise", "minimize it", "minimise it", "minimize window", "minimise window", "minimize this", "minimize app"):
            hwnd = self.get_target_hwnd() if self.get_target_hwnd else 0
            ok = minimize_window_hwnd(hwnd)
            return {"ok": ok, "reply": random.choice(["Minimized it.", "Tucked that away."]) if ok else "No active window to minimize.", "intent_id": "minimize_window"}

        # 3. Close active tab/window or allow-listed app ("close", "close it", "close tab", "close chrome")
        if norm in ("close tab", "close this tab"):
            ok = _close_active_tab()
            return {"ok": ok, "reply": "Closed that tab." if ok else "Could not close tab.", "intent_id": "close_tab"}

        if norm in ("close", "close it", "close this", "close window", "close app"):
            if norm in ("close", "close it", "close this") and self.last_opened_kind == "tab":
                self.last_opened_kind = "window"
                ok = _close_active_tab()
                return {"ok": ok, "reply": random.choice(["Closed that tab.", "Done, closed the recent tab."]) if ok else "Could not close tab.", "intent_id": "close_tab"}
            hwnd = self.get_target_hwnd() if self.get_target_hwnd else 0
            ok = close_window_hwnd(hwnd)
            return {"ok": ok, "reply": random.choice(["Done, closed it.", "Closed that window."]) if ok else "No active window to close.", "intent_id": "close_window"}

        m_close = re.match(
            r"^(?:close|exit|quit|kill|stop|shut\s+down)\s+(?:the\s+|my\s+)?(.+?)(?:\s+tab|\s+window|\s+app|\s+application|\s+please)?$",
            norm,
        )
        if m_close:
            target = m_close.group(1).strip()
            ok, msg = _close_tab_or_window_by_name(target)
            if ok:
                return {"ok": True, "reply": msg, "intent_id": "close_tab"}
            proc = ALLOWLISTED_CLOSE_PROCS.get(target)
            if proc:
                try:
                    cp = subprocess.run(
                        ["taskkill", "/IM", proc],
                        creationflags=subprocess.CREATE_NO_WINDOW,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=3,
                    )
                    if cp.returncode == 0:
                        return {"ok": True, "reply": f"Closed {target}.", "intent_id": "close_app"}
                except Exception:
                    pass
            return {"ok": False, "reply": msg, "intent_id": "close_tab"}

        # 4. Brave search ("brave search X", "bro search X", "in brave search X")
        br_q = self._extract_brave_search(stripped)
        if br_q:
            webbrowser.open("https://search.brave.com/search?q=" + urllib.parse.quote_plus(br_q))
            self.last_opened_kind = "tab"
            self.last_opened_app = "brave"
            self.learner.learn(norm, "search_brave")
            return {"ok": True, "reply": f"Searching Brave for {br_q}.", "intent_id": "search_brave"}

        # 5. Context-aware bare "search / find / look up <query>" based on last opened app
        m_bare_search = re.match(r"^(?:search|find|look up|lookup)\s+(?:for\s+|about\s+)?(.+)$", stripped, flags=re.I)
        if m_bare_search and not re.match(r"^(?:search|find)\s+(?:on\s+|in\s+)?(?:youtube|yt|google|brave|bro|file|the file)\b", stripped, flags=re.I):
            q_val = m_bare_search.group(1).strip()
            if q_val:
                if self.last_opened_app == "youtube":
                    webbrowser.open("https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q_val))
                    self.last_opened_kind = "tab"
                    return {"ok": True, "reply": f"Searching YouTube for {q_val}.", "intent_id": "search_youtube"}
                if self.last_opened_app == "brave":
                    webbrowser.open("https://search.brave.com/search?q=" + urllib.parse.quote_plus(q_val))
                    self.last_opened_kind = "tab"
                    return {"ok": True, "reply": f"Searching Brave for {q_val}.", "intent_id": "search_brave"}
                if self.last_opened_app == "files" and self.memory:
                    return self._search_files_reply(q_val)

        # 6. YouTube search
        yt_q = self._extract_youtube_search(stripped)
        if yt_q:
            webbrowser.open("https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(yt_q))
            self.last_opened_kind = "tab"
            self.last_opened_app = "youtube"
            self.learner.learn(norm, "search_youtube")
            return {"ok": True, "reply": random.choice([f"Looking up {yt_q} on YouTube.", f"Searching YouTube for {yt_q}."]), "intent_id": "search_youtube"}

        # 7. Google search
        g_q = self._extract_google_search(stripped)
        if g_q:
            webbrowser.open("https://www.google.com/search?q=" + urllib.parse.quote_plus(g_q))
            self.last_opened_kind = "tab"
            self.last_opened_app = "google"
            self.learner.learn(norm, "search_google")
            return {"ok": True, "reply": random.choice([f"Checking Google for {g_q}.", f"Searching Google for {g_q}."]), "intent_id": "search_google"}

        # 6. Reminder creation
        rem_q = self._extract_reminder(stripped)
        if rem_q:
            self._save_local_reminder(rem_q)
            self.learner.learn(norm, "create_reminder")
            return {"ok": True, "reply": f"Saved reminder: {rem_q}.", "intent_id": "create_reminder"}

        # 6b. Multi-step routines ("start dev workspace", "coding mode", "study mode")
        if norm in ("start dev workspace", "launch dev workspace", "dev workspace", "coding mode", "work mode"):
            return self._run_dev_workspace_routine()
        if norm in ("study mode", "start study mode"):
            return self._run_study_mode_routine()

        # 6c. Opt-in personal memory ("remember ...", "what do you remember ...", "forget ...")
        mem_res = self._handle_memory_commands(stripped, norm)
        if mem_res is not None:
            return mem_res

        # 6d. Safe filename/metadata search ("find file <name>", "search file <name>")
        m_file = re.match(r"^(?:find|search|locate)\s+(?:the\s+)?file\s+(.+)$", norm)
        if m_file and self.memory:
            q_file = m_file.group(1).strip()
            matches = self.memory.search_files(q_file, limit=3)
            if not matches:
                return {"ok": False, "reply": f"I couldn't find any indexed file matching {q_file}.", "intent_id": "find_file"}
            top = matches[0]
            self.pending_confirmation = {
                "description": f"Open {top['name']}",
                "action": lambda p=top["path"], n=top["name"]: (os.startfile(p), {"ok": True, "reply": f"Opening {n}.", "intent_id": "open_file"})[1],
            }
            return {
                "ok": True,
                "reply": f"Found {top['name']} in {os.path.basename(os.path.dirname(top['path']))}. Should I open it?",
                "intent_id": "find_file",
            }

        # 6e. Natural/Hinglish shortcuts
        if "watch something" in norm or "youtube open" in norm:
            return self._run_intent("open_youtube", norm)
        if "kya time" in norm or "time kya" in norm:
            return self._run_intent("time", norm)

        # 7. Direct built-in intent matching
        direct = self._match_direct(norm)
        if direct:
            res = self._run_intent(direct, norm)
            if res["ok"]:
                self.learner.learn(norm, direct)
            return res

        # 8. Dynamic "open / launch / start <app or folder>" OR bare app/folder name
        # Never treat close/exit/quit/minimize/hide commands as an open target.
        non_open_verbs = ("close", "closed", "exit", "quit", "kill", "stop", "shut", "minimize", "minimise", "hide", "delete", "forget", "remove")
        first_word = norm.split()[0] if norm.split() else ""
        open_target = self._extract_open_target(norm) or (
            norm if (len(norm.split()) <= 3 and first_word not in non_open_verbs) else None
        )
        if open_target:
            found = self.pc_index.find_any(open_target)
            if found:
                kind, item = found
                if kind == "app" and self.pc_index.launch_app(item):
                    self.learner.learn(norm, "open_pc_app", item["norm"], save_alias=True)
                    return {"ok": True, "reply": f"Opening {item['label']}.", "intent_id": "open_pc_app"}
                if kind == "folder" and self.pc_index.open_folder(item):
                    self.learner.learn(norm, "open_pc_folder", item["norm"], save_alias=True)
                    return {"ok": True, "reply": f"Opening {item['label']} folder.", "intent_id": "open_pc_folder"}

        # 9. Adaptive ML Intent Learner fallback
        pred = self.learner.predict(norm)
        if pred:
            iid = pred["intent_id"]
            arg = pred.get("argument")
            if iid == "open_pc_app" and arg:
                item = self.pc_index.find_app(arg)
                if item and self.pc_index.launch_app(item):
                    self.learner.learn(norm, iid, arg)
                    return {"ok": True, "reply": f"Opening {item['label']}.", "intent_id": iid}
            elif iid == "open_pc_folder" and arg:
                item = self.pc_index.find_folder(arg)
                if item and self.pc_index.open_folder(item):
                    self.learner.learn(norm, iid, arg)
                    return {"ok": True, "reply": f"Opening {item['label']} folder.", "intent_id": iid}
            else:
                res = self._run_intent(iid, norm)
                if res["ok"]:
                    self.learner.learn(norm, iid)
                    return res

        # 10. Optional Local Brain (Ollama) structured intent planner (strict allowlist)
        if self.brain and (not self.get_cfg or self.get_cfg().get("ollama_enabled", True)):
            turns = self.memory.get_recent_turns(6) if self.memory else []
            mems = self.memory.list_memories() if self.memory else []
            plan = self.brain.plan_intent(stripped, recent_turns=turns, memories=mems)
            if plan and plan.get("intent") not in (None, "UNKNOWN"):
                planned_res = self._execute_llm_plan(plan, norm)
                if planned_res is not None:
                    return planned_res

        return {"ok": False, "reply": "Say it again.", "intent_id": "unknown"}

    def _run_dev_workspace_routine(self) -> dict:
        opened = []
        vs = self._run_intent("open_vscode", "open vs code")
        if vs.get("ok"):
            opened.append("VS Code")
        notes = self._run_intent("open_notes", "open notes")
        if notes.get("ok"):
            opened.append("Notes")
        proj_folder = self.pc_index.find_folder("Ana_Assistant_Project") or self.pc_index.find_folder("Desktop")
        if proj_folder and self.pc_index.open_folder(proj_folder):
            opened.append(proj_folder["label"])
        summary = ", ".join(opened) if opened else "workspace"
        return {"ok": True, "reply": f"Dev workspace ready: opened {summary}.", "intent_id": "run_routine"}

    def _run_study_mode_routine(self) -> dict:
        self._run_intent("open_notes", "open notes")
        docs = self.pc_index.find_folder("Documents")
        if docs:
            self.pc_index.open_folder(docs)
        return {"ok": True, "reply": "Study mode ready: opened Notes and Documents.", "intent_id": "run_routine"}

    def _search_files_reply(self, q_file: str) -> dict:
        matches = self.memory.search_files(q_file, limit=3)
        if not matches:
            return {"ok": False, "reply": f"I couldn't find any indexed file matching {q_file}.", "intent_id": "find_file"}
        top = matches[0]
        self.pending_confirmation = {
            "description": f"Open {top['name']}",
            "action": lambda p=top["path"], n=top["name"]: (os.startfile(p), {"ok": True, "reply": f"Opening {n}.", "intent_id": "open_file"})[1],
        }
        return {
            "ok": True,
            "reply": f"Found {top['name']} in {os.path.basename(os.path.dirname(top['path']))}. Should I open it?",
            "intent_id": "find_file",
        }

    @staticmethod
    def _extract_brave_search(raw: str) -> str | None:
        lower = raw.lower().strip()
        patterns = [
            r"^(?:open\s+)?(?:brave|bro)\s+and\s+search\s+(?:for\s+)?(.+)$",
            r"^(?:in|on)\s+(?:brave|bro)\s+search\s+(?:for\s+)?(.+)$",
            r"^(?:brave|bro)\s+search\s+(?:for\s+)?(.+)$",
        ]
        for pat in patterns:
            m = re.match(pat, lower)
            if m and m.group(1).strip():
                return m.group(1).strip()
        return None

    @staticmethod
    def _extract_youtube_search(raw: str) -> str | None:
        lower = raw.lower().strip()
        if lower in ("play a song", "play song", "play some music", "play music"):
            return "trending songs"
        patterns = [
            r"^(?:open\s+)?(?:youtube|yt)\s+and\s+(?:search|find|play)\s+(?:for\s+)?(.+)$",
            r"^(?:in|on)\s+(?:youtube|yt)\s+(?:search|find|play)\s+(?:for\s+)?(.+)$",
            r"^search\s+(?:on\s+|in\s+)?(?:youtube|yt)\s+(?:for\s+)?(.+)$",
            r"^(?:youtube|yt)\s+search\s+(?:for\s+)?(.+)$",
            r"^play\s+(.+?)\s+on\s+(?:youtube|yt)$",
            r"^play\s+(?:song\s+)?(.+)$",
            r"^(?:youtube|yt)\s+(.+)$",
        ]
        for pat in patterns:
            m = re.match(pat, lower)
            if m:
                q = m.group(1).strip()
                if q and q not in ("open", "media", "pause", "or pause"):
                    return q
        return None

    @staticmethod
    def _extract_google_search(raw: str) -> str | None:
        lower = raw.lower().strip()
        patterns = [
            r"^(?:open\s+)?(?:google|chrome)\s+and\s+search\s+(?:for\s+)?(.+)$",
            r"^search\s+(?:on\s+)?google\s+(?:for\s+)?(.+)$",
            r"^google\s+search\s+(?:for\s+)?(.+)$",
            r"^google\s+(.+)$",
            r"^search\s+(?:for\s+)?(.+)$",
        ]
        for pat in patterns:
            m = re.match(pat, lower)
            if m:
                q = m.group(1).strip()
                if q and q != "open" and not q.startswith("youtube"):
                    return q
        return None

    @staticmethod
    def _extract_reminder(raw: str) -> str | None:
        lower = raw.lower().strip()
        m = re.match(r"^(?:create|set|add)\s+(?:a\s+)?reminder\s+(?:to\s+|for\s+)?(.+)$", lower)
        if not m:
            m = re.match(r"^remind\s+me\s+(?:to\s+)?(.+)$", lower)
        return m.group(1).strip() if m and m.group(1).strip() else None

    @staticmethod
    def _extract_open_target(norm: str) -> str | None:
        m = re.match(r"^(?:open|launch|start)\s+(.+)$", norm)
        return m.group(1).strip() if m and m.group(1).strip() else None

    @staticmethod
    def _match_direct(q: str) -> str | None:
        if q in ("hello", "hi", "hey", "hello ana", "hi ana", "hey boss"):
            return "greeting"
        if any(x in q for x in ["how are you", "how r u", "whats up"]):
            return "how_are_you"
        if any(x in q for x in ["who are you", "what is your name", "whats your name"]):
            return "who_are_you"
        if q in ("thanks", "thank you", "thank u"):
            return "thanks"
        if any(x in q for x in ["what time", "current time", "time is it"]) or q == "time":
            return "time"
        if "date" in q or "what day is it" in q:
            return "date"
        if "battery" in q:
            return "battery"
        if q in ("open youtube", "launch youtube", "youtube", "open yt", "yt"):
            return "open_youtube"
        if q in ("open brave", "launch brave", "brave", "open bro", "bro"):
            return "open_brave"
        if q in ("open chatgpt", "launch chatgpt", "chatgpt", "open gpt", "gpt"):
            return "open_chatgpt"
        if q in ("open antigravity", "launch antigravity", "antigravity", "open gravity", "gravity"):
            return "open_antigravity"
        if q in ("open gemini", "launch gemini", "gemini", "open gem", "gem"):
            return "open_gemini"
        if q in ("open codex", "launch codex", "codex", "open code", "code"):
            return "open_codex"
        if q in ("open google", "launch google", "google"):
            return "open_google"
        if q in ("open chrome", "launch chrome", "chrome"):
            return "open_chrome"
        if "open whatsapp" in q or "launch whatsapp" in q or q == "whatsapp":
            return "open_whatsapp"
        if "open email" in q or "open mail" in q or "open gmail" in q or "open outlook" in q or q in ("email", "mail", "gmail", "outlook"):
            return "open_email"
        if "open vs code" in q or "open visual studio code" in q or "open vscode" in q or q in ("vs code", "vscode", "visual studio code", "vs", "open vs"):
            return "open_vscode"
        if "wifi settings" in q or "wi fi settings" in q or "open wifi" in q or q in ("wifi", "wi fi"):
            return "open_wifi"
        if "bluetooth settings" in q or "open bluetooth" in q or q == "bluetooth":
            return "open_bluetooth"
        if "open settings" in q or "windows settings" in q or q == "settings":
            return "open_settings"
        if "open calculator" in q or q == "calculator":
            return "open_calculator"
        if "open notes" in q or "open notepad" in q or "open note" in q or q in ("notes", "notepad", "note"):
            return "open_notes"
        if q in ("create a reminder", "set a reminder", "reminder"):
            return "create_reminder"
        if any(x in q for x in ["play media", "pause media", "play or pause", "pause music", "resume music"]):
            return "media_play_pause"
        if "next track" in q or "next song" in q:
            return "media_next"
        if "previous track" in q or "previous song" in q:
            return "media_prev"
        if "volume up" in q or "increase volume" in q:
            return "volume_up"
        if "volume down" in q or "decrease volume" in q:
            return "volume_down"
        if "mute volume" in q:
            return "volume_mute"
        if q in ("hide ana", "hide", "hide it", "hide yourself", "close ana", "minimize ana", "dismiss", "cancel", "never mind", "nevermind", "bye", "go away"):
            return "hide_ana"
        return None

    def _run_intent(self, iid: str, norm: str) -> dict:
        if iid == "greeting":
            return {"ok": True, "reply": random.choice(["Hey boss! What's the work?", "I'm here boss! What do you need?", "Ready when you are, boss!"]), "intent_id": iid}
        if iid == "how_are_you":
            return {"ok": True, "reply": random.choice(["Doing great and ready to help, boss!", "Running smooth! What's the work?"]), "intent_id": iid}
        if iid == "who_are_you":
            return {"ok": True, "reply": "I'm Hey, your personal local assistant.", "intent_id": iid}
        if iid == "thanks":
            return {"ok": True, "reply": random.choice(["Anytime, boss!", "You got it!", "Happy to help!"]), "intent_id": iid}
        if iid == "time":
            t = datetime.datetime.now().strftime("%I:%M %p")
            return {"ok": True, "reply": random.choice([f"It's {t}.", f"Right now it's {t}."]), "intent_id": iid}
        if iid == "date":
            d = datetime.datetime.now().strftime("%A, %B %d")
            return {"ok": True, "reply": f"Today is {d}.", "intent_id": iid}
        if iid == "battery":
            try:
                import psutil
                b = psutil.sensors_battery()
                if b:
                    msg = f"Heads up, battery is at {b.percent} percent." if b.percent <= 20 else f"You're at {b.percent} percent battery."
                else:
                    msg = "Battery info isn't available on this PC."
            except Exception:
                msg = "Battery info isn't available."
            return {"ok": True, "reply": msg, "intent_id": iid}
        if iid == "open_youtube":
            self.last_opened_kind = "tab"
            self.last_opened_app = "youtube"
            webbrowser.open("https://www.youtube.com")
            return {"ok": True, "reply": random.choice(["On it, opening YouTube.", "Launching YouTube for you."]), "intent_id": iid}
        if iid == "open_brave":
            self.last_opened_kind = "window"
            self.last_opened_app = "brave"
            app = self.pc_index.find_app("brave")
            if app and self.pc_index.launch_app(app):
                return {"ok": True, "reply": random.choice(["On it, opening Brave.", "Launching Brave browser."]), "intent_id": iid}
            try:
                subprocess.Popen(["cmd", "/c", "start", "brave"], creationflags=subprocess.CREATE_NO_WINDOW)
                return {"ok": True, "reply": "Opening Brave browser.", "intent_id": iid}
            except Exception:
                return {"ok": False, "reply": "Brave browser was not found on this PC.", "intent_id": iid}
        if iid == "open_chatgpt":
            app = self.pc_index.find_app("chatgpt")
            if app and self.pc_index.launch_app(app):
                self.last_opened_kind = "window"
                return {"ok": True, "reply": "On it, opening ChatGPT.", "intent_id": iid}
            self.last_opened_kind = "tab"
            webbrowser.open("https://chatgpt.com")
            return {"ok": True, "reply": "Opening ChatGPT.", "intent_id": iid}
        if iid == "open_antigravity":
            self.last_opened_kind = "window"
            app = self.pc_index.find_app("antigravity")
            if app and self.pc_index.launch_app(app):
                return {"ok": True, "reply": "On it, opening Antigravity.", "intent_id": iid}
            for cand in [
                os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Antigravity", "Antigravity.exe"),
                os.path.join(os.environ.get("LOCALAPPDATA", ""), "Antigravity", "Antigravity.exe"),
            ]:
                if os.path.exists(cand):
                    os.startfile(cand)
                    return {"ok": True, "reply": "Opening Antigravity.", "intent_id": iid}
            return {"ok": False, "reply": "Antigravity was not found on this PC.", "intent_id": iid}
        if iid == "open_gemini":
            self.last_opened_kind = "tab"
            webbrowser.open("https://gemini.google.com")
            return {"ok": True, "reply": "Opening Gemini.", "intent_id": iid}
        if iid == "open_codex":
            app = self.pc_index.find_app("codex")
            if app and self.pc_index.launch_app(app):
                self.last_opened_kind = "window"
                return {"ok": True, "reply": "Opening Codex.", "intent_id": iid}
            self.last_opened_kind = "tab"
            webbrowser.open("https://chatgpt.com/codex")
            return {"ok": True, "reply": "Opening Codex.", "intent_id": iid}
        if iid == "open_google":
            self.last_opened_kind = "tab"
            webbrowser.open("https://www.google.com")
            return {"ok": True, "reply": random.choice(["Opening Google.", "Pulling up Google."]), "intent_id": iid}
        if iid == "open_chrome":
            app = self.pc_index.find_app("google chrome") or self.pc_index.find_app("chrome")
            if app and self.pc_index.launch_app(app):
                return {"ok": True, "reply": "Opening Chrome.", "intent_id": iid}
            try:
                subprocess.Popen(["cmd", "/c", "start", "chrome"], creationflags=subprocess.CREATE_NO_WINDOW)
                return {"ok": True, "reply": "Opening Chrome.", "intent_id": iid}
            except Exception:
                webbrowser.open("https://www.google.com")
                return {"ok": True, "reply": "Opening browser.", "intent_id": iid}
        if iid == "open_whatsapp":
            app = self.pc_index.find_app("whatsapp")
            if app and self.pc_index.launch_app(app):
                return {"ok": True, "reply": "Opening WhatsApp.", "intent_id": iid}
            webbrowser.open("https://web.whatsapp.com")
            return {"ok": True, "reply": "Opening WhatsApp Web.", "intent_id": iid}
        if iid == "open_email":
            app = self.pc_index.find_app("outlook") or self.pc_index.find_app("mail") or self.pc_index.find_app("thunderbird")
            if app and self.pc_index.launch_app(app):
                return {"ok": True, "reply": f"Opening {app['label']}.", "intent_id": iid}
            webbrowser.open("https://mail.google.com")
            return {"ok": True, "reply": "Opening Email.", "intent_id": iid}
        if iid == "open_vscode":
            try:
                subprocess.Popen(["code"], creationflags=subprocess.CREATE_NO_WINDOW)
                return {"ok": True, "reply": "Opening Visual Studio Code.", "intent_id": iid}
            except Exception:
                app = self.pc_index.find_app("visual studio code")
                if app and self.pc_index.launch_app(app):
                    return {"ok": True, "reply": "Opening Visual Studio Code.", "intent_id": iid}
                return {"ok": False, "reply": "I could not find Visual Studio Code.", "intent_id": iid}
        if iid == "open_settings":
            subprocess.Popen(["cmd", "/c", "start", "ms-settings:"], creationflags=subprocess.CREATE_NO_WINDOW)
            return {"ok": True, "reply": "Opening Windows settings.", "intent_id": iid}
        if iid == "open_wifi":
            subprocess.Popen(["cmd", "/c", "start", "ms-settings:network-wifi"], creationflags=subprocess.CREATE_NO_WINDOW)
            return {"ok": True, "reply": "Opening Wi-Fi settings.", "intent_id": iid}
        if iid == "open_bluetooth":
            subprocess.Popen(["cmd", "/c", "start", "ms-settings:bluetooth"], creationflags=subprocess.CREATE_NO_WINDOW)
            return {"ok": True, "reply": "Opening Bluetooth settings.", "intent_id": iid}
        if iid == "open_calculator":
            subprocess.Popen(["calc"])
            return {"ok": True, "reply": "Opening Calculator.", "intent_id": iid}
        if iid == "open_notes":
            app = self.pc_index.find_app("sticky notes") or self.pc_index.find_app("notepad")
            if app and self.pc_index.launch_app(app):
                return {"ok": True, "reply": f"Opening {app['label']}.", "intent_id": iid}
            subprocess.Popen(["notepad"])
            return {"ok": True, "reply": "Opening Notepad.", "intent_id": iid}
        if iid == "create_reminder":
            reminders = self._load_reminders()
            return {"ok": True, "reply": f"You have {len(reminders)} saved reminders. Say 'remind me to ...' to add one.", "intent_id": iid}
        if iid == "media_play_pause":
            _send_vk(VK_MEDIA_PLAY_PAUSE)
            return {"ok": True, "reply": "Toggled media playback.", "intent_id": iid}
        if iid == "media_next":
            _send_vk(VK_MEDIA_NEXT_TRACK)
            return {"ok": True, "reply": "Skipped to next track.", "intent_id": iid}
        if iid == "media_prev":
            _send_vk(VK_MEDIA_PREV_TRACK)
            return {"ok": True, "reply": "Returned to previous track.", "intent_id": iid}
        if iid == "volume_up":
            _send_vk(VK_VOLUME_UP)
            return {"ok": True, "reply": "Volume increased.", "intent_id": iid}
        if iid == "volume_down":
            _send_vk(VK_VOLUME_DOWN)
            return {"ok": True, "reply": "Volume decreased.", "intent_id": iid}
        if iid == "volume_mute":
            _send_vk(VK_VOLUME_MUTE)
            return {"ok": True, "reply": "Toggled mute.", "intent_id": iid}
        if iid == "hide_ana":
            if self.on_hide_window:
                self.on_hide_window()
            return {"ok": True, "reply": "Okay.", "intent_id": iid, "hide": True}
        # 10. Optional Local Brain (Ollama) structured intent planner (strict allowlist)
        if self.brain and (not self.get_cfg or self.get_cfg().get("ollama_enabled", True)):
            turns = self.memory.get_recent_turns(6) if self.memory else []
            mems = self.memory.list_memories() if self.memory else []
            plan = self.brain.plan_intent(stripped, recent_turns=turns, memories=mems)
            if plan and plan.get("intent") not in (None, "UNKNOWN"):
                planned_res = self._execute_llm_plan(plan, norm)
                if planned_res is not None:
                    return planned_res

        return {"ok": False, "reply": "Say it again.", "intent_id": "unknown"}

    def _run_dev_workspace_routine(self) -> dict:
        opened = []
        vs = self._run_intent("open_vscode", "open vs code")
        if vs.get("ok"):
            opened.append("VS Code")
        notes = self._run_intent("open_notes", "open notes")
        if notes.get("ok"):
            opened.append("Notes")
        proj_folder = self.pc_index.find_folder("Ana_Assistant_Project") or self.pc_index.find_folder("Desktop")
        if proj_folder and self.pc_index.open_folder(proj_folder):
            opened.append(proj_folder["label"])
        summary = ", ".join(opened) if opened else "workspace"
        return {"ok": True, "reply": f"Dev workspace ready: opened {summary}.", "intent_id": "run_routine"}

    def _run_study_mode_routine(self) -> dict:
        self._run_intent("open_notes", "open notes")
        docs = self.pc_index.find_folder("Documents")
        if docs:
            self.pc_index.open_folder(docs)
        return {"ok": True, "reply": "Study mode ready: opened Notes and Documents.", "intent_id": "run_routine"}

    def _handle_memory_commands(self, stripped: str, norm: str) -> dict | None:
        if not self.memory:
            return None
        m_rem = re.match(r"^remember\s+(?:that\s+)?(.+?)\s+(?:is|=)\s+(.+)$", stripped, flags=re.I)
        if m_rem:
            k, v = m_rem.group(1).strip(), m_rem.group(2).strip()
            self.memory.remember(k, v)
            return {"ok": True, "reply": f"Got it, I'll remember {k} is {v}.", "intent_id": "remember_fact"}
        m_rem2 = re.match(r"^remember\s+(?:that\s+)?(.+)$", stripped, flags=re.I)
        if m_rem2:
            fact = m_rem2.group(1).strip()
            self.memory.remember(f"note_{datetime.datetime.now().strftime('%H%M%S')}", fact)
            return {"ok": True, "reply": f"Got it, remembered: {fact}.", "intent_id": "remember_fact"}
        if norm.startswith("what do you remember") or norm.startswith("recall ") or norm == "my memory":
            q = re.sub(r"^(what do you remember( about)?|recall)\s*", "", norm).strip()
            items = self.memory.search_memories(q) if q else self.memory.list_memories()
            if not items:
                return {"ok": True, "reply": "I don't have any saved memory matching that yet.", "intent_id": "recall_memory"}
            joined = "; ".join(f"{m['key']}: {m['value']}" for m in items[:3])
            return {"ok": True, "reply": f"Here is what I remember: {joined}.", "intent_id": "recall_memory"}
        m_forget = re.match(r"^(?:forget|delete memory)\s+(.+)$", norm)
        if m_forget:
            key = m_forget.group(1).strip()
            self.pending_confirmation = {
                "description": f"Forget {key}",
                "action": lambda k=key: {"ok": self.memory.delete_memory(k), "reply": f"Forgot {k}.", "intent_id": "forget_memory"},
            }
            return {"ok": True, "reply": f"Confirm: should I delete memory for {key}?", "intent_id": "forget_memory"}
        return None

    def _execute_llm_plan(self, plan: dict, norm: str) -> dict | None:
        intent = plan["intent"]
        target = plan.get("target", "")
        params = plan.get("parameters") or {}
        if plan.get("clarification"):
            return {"ok": True, "reply": str(plan["clarification"]), "intent_id": "clarify"}

        if intent == "CHAT_REPLY" and plan.get("reply"):
            return {"ok": True, "reply": plan["reply"], "intent_id": "chat_reply"}
        if intent == "OPEN_APP" and target:
            return self._execute_inner(f"open {target}")
        if intent == "OPEN_FOLDER" and target:
            folder = self.pc_index.find_folder(target)
            if folder and self.pc_index.open_folder(folder):
                return {"ok": True, "reply": f"Opening {folder['label']} folder.", "intent_id": "open_pc_folder"}
        if intent == "SEARCH_YOUTUBE" and target:
            return self._execute_inner(f"search youtube for {target}")
        if intent == "SEARCH_GOOGLE" and target:
            return self._execute_inner(f"search google for {target}")
        if intent == "CLOSE_TAB":
            return self._execute_inner(f"close {target} tab" if target else "close tab")
        if intent == "CLOSE_WINDOW":
            return self._execute_inner(f"close {target}" if target else "close window")
        if intent == "MINIMIZE_WINDOW":
            return self._execute_inner("minimize window")
        if intent == "HIDE_ORB":
            return self._run_intent("hide_ana", norm)
        if intent == "TIME":
            return self._run_intent("time", norm)
        if intent == "DATE":
            return self._run_intent("date", norm)
        if intent == "BATTERY":
            return self._run_intent("battery", norm)
        if intent == "CREATE_REMINDER" and target:
            self._save_local_reminder(target)
            return {"ok": True, "reply": f"Saved reminder: {target}.", "intent_id": "create_reminder"}
        if intent == "REMEMBER_FACT" and target and self.memory:
            val = str(params.get("value") or target)
            self.memory.remember(target, val)
            return {"ok": True, "reply": f"Remembered {target} is {val}.", "intent_id": "remember_fact"}
        if intent == "RECALL_MEMORY" and self.memory:
            items = self.memory.search_memories(target) if target else self.memory.list_memories()
            if items:
                return {"ok": True, "reply": "; ".join(f"{m['key']}: {m['value']}" for m in items[:3]), "intent_id": "recall_memory"}
        if intent == "FIND_FILE" and target:
            return self._execute_inner(f"find file {target}")
        if intent == "RUN_ROUTINE":
            return self._run_study_mode_routine() if "STUDY" in target.upper() else self._run_dev_workspace_routine()
        return None

    @staticmethod
    def _load_reminders() -> list:
        if not os.path.exists(REMINDERS_PATH):
            return []
        try:
            with open(REMINDERS_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []

    def _save_local_reminder(self, text: str):
        ensure_data_dir()
        items = self._load_reminders()
        items.append({"text": text, "created_at": datetime.datetime.now().isoformat()})
        with open(REMINDERS_PATH, "w", encoding="utf-8") as f:
            json.dump(items, f, indent=2)
