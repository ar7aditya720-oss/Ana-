import json
import threading
import requests

OLLAMA_BASE = "http://127.0.0.1:11434"

ALLOWLISTED_INTENTS = {
    "OPEN_APP",
    "OPEN_FOLDER",
    "SEARCH_YOUTUBE",
    "SEARCH_GOOGLE",
    "CLOSE_TAB",
    "CLOSE_WINDOW",
    "MINIMIZE_WINDOW",
    "HIDE_ORB",
    "TIME",
    "DATE",
    "BATTERY",
    "MEDIA_CONTROL",
    "VOLUME_CONTROL",
    "CREATE_REMINDER",
    "REMEMBER_FACT",
    "RECALL_MEMORY",
    "FORGET_MEMORY",
    "FIND_FILE",
    "RUN_ROUTINE",
    "CHAT_REPLY",
    "UNKNOWN",
}

SYSTEM_PROMPT = """You are Hey, a fast, friendly, conversational local AI assistant for the user ("boss").
Convert the user's message (English, Hindi, or Hinglish) into a single JSON object.
Never invent shell commands or file paths.
If the user asks to play a song/music, map it to SEARCH_YOUTUBE with the song/mood as target.
If the user asks a general question or chats, use CHAT_REPLY with a warm, helpful 1-2 sentence answer.

Choose ONLY from these intents:
OPEN_APP (target: YOUTUBE, WHATSAPP, CHROME, BRAVE, CHATGPT, ANTIGRAVITY, GEMINI, CODEX, VSCODE, NOTEPAD, CALCULATOR, SETTINGS, EMAIL, or app name)
OPEN_FOLDER (target: DOWNLOADS, DESKTOP, DOCUMENTS, or folder name)
SEARCH_YOUTUBE (target: song or video search query)
SEARCH_GOOGLE (target: web search query)
CLOSE_TAB (target: tab/site name or ""), CLOSE_WINDOW (target: app/window name or ""), MINIMIZE_WINDOW, HIDE_ORB, TIME, DATE, BATTERY
MEDIA_CONTROL (target: PLAY_PAUSE | NEXT | PREV)
VOLUME_CONTROL (target: UP | DOWN | MUTE)
CREATE_REMINDER (target: reminder text)
REMEMBER_FACT (target: key, parameters: {"value": "..."})
RECALL_MEMORY (target: query)
FORGET_MEMORY (target: key)
FIND_FILE (target: filename query)
RUN_ROUTINE (target: DEV_WORKSPACE | STUDY_MODE)
CHAT_REPLY (target: "", reply: natural concise 1-2 sentence spoken response)
UNKNOWN

Return ONLY valid JSON:
{"intent": "...", "target": "...", "parameters": {}, "needs_confirmation": false, "clarification": null, "reply": "..."}"""


class OllamaLocalBrain:
    """Optional local LLM intent planner via Ollama (zero API keys)."""

    def __init__(self, model: str = "llama3.2:latest", timeout_s: float = 8.0):
        self.model = model
        self.timeout_s = timeout_s
        self._request_lock = threading.Lock()

    def list_models(self) -> list[str]:
        try:
            r = requests.get(f"{OLLAMA_BASE}/api/tags", timeout=1.5)
            if r.status_code == 200:
                return [m["name"] for m in r.json().get("models", []) if m.get("name")]
        except Exception:
            pass
        return []

    def is_available(self) -> bool:
        return len(self.list_models()) > 0

    def test_connection(self) -> dict:
        """Non-blocking capability check for optional Ollama service and models."""
        try:
            r = requests.get(f"{OLLAMA_BASE}/api/tags", timeout=1.5)
            if r.status_code != 200:
                return {
                    "reachable": False,
                    "available": False,
                    "models": [],
                    "selected_model": self.model,
                    "selected_model_installed": False,
                    "error": f"Ollama returned HTTP {r.status_code}",
                }
            models = [m["name"] for m in r.json().get("models", []) if m.get("name")]
            has_selected = self.model in models
            return {
                "reachable": True,
                "available": len(models) > 0,
                "models": models,
                "selected_model": self.model,
                "selected_model_installed": has_selected,
                "error": "" if models else "Ollama is running, but no models are installed.",
            }
        except Exception as exc:
            return {
                "reachable": False,
                "available": False,
                "models": [],
                "selected_model": self.model,
                "selected_model_installed": False,
                "error": f"Ollama not reachable ({exc.__class__.__name__})",
            }

    def _pick_models_for_query(self, transcript: str) -> list[str]:
        installed = self.list_models()
        if not installed:
            return []
        low = transcript.lower()
        preferred = []
        if any(w in low for w in ("code", "python", "kotlin", "javascript", "bug", "error", "program", "script", "function")):
            for m in installed:
                if "coder" in m.lower():
                    preferred.append(m)
        if any(w in low for w in ("math", "solve", "calculate", "equation", "integral", "algebra", "derivative")):
            for m in installed:
                if "math" in m.lower():
                    preferred.append(m)
        if self.model in installed and self.model not in preferred:
            preferred.append(self.model)
        for m in installed:
            if m not in preferred:
                preferred.append(m)
        return preferred

    def plan_intent(self, transcript: str, recent_turns: list[dict] | None = None, memories: list[dict] | None = None) -> dict | None:
        if not transcript:
            return None

        context_lines = []
        if memories:
            mem_str = "; ".join(f"{m['key']}={m['value']}" for m in memories[:8])
            context_lines.append(f"User personal memory: {mem_str}")
        if recent_turns:
            hist = " | ".join(f"{t['role']}: {t['text']}" for t in recent_turns[-4:])
            context_lines.append(f"Recent conversation: {hist}")
        context_block = "\n".join(context_lines)
        user_msg = f"{context_block}\nUser message: {transcript}".strip()

        # Never fan one utterance out across several installed models. Besides adding latency,
        # the fallback requests can keep the UI or audio worker blocked for many seconds.
        if not self._request_lock.acquire(blocking=False):
            return None
        for candidate_model in self._pick_models_for_query(transcript)[:1]:
            try:
                resp = requests.post(
                    f"{OLLAMA_BASE}/api/chat",
                    json={
                        "model": candidate_model,
                        "messages": [
                            {"role": "system", "content": SYSTEM_PROMPT},
                            {"role": "user", "content": user_msg},
                        ],
                        "stream": False,
                        "format": "json",
                        "keep_alive": "10m",
                        "options": {"temperature": 0.2, "num_predict": 160},
                    },
                    timeout=(1.5, self.timeout_s),
                )
                if resp.status_code != 200:
                    continue
                content = resp.json().get("message", {}).get("content", "").strip()
                parsed = json.loads(content)
                intent = str(parsed.get("intent", "UNKNOWN")).upper().strip()
                if intent not in ALLOWLISTED_INTENTS:
                    intent = "UNKNOWN"
                result = {
                    "intent": intent,
                    "target": str(parsed.get("target") or "").strip(),
                    "parameters": parsed.get("parameters") if isinstance(parsed.get("parameters"), dict) else {},
                    "needs_confirmation": bool(parsed.get("needs_confirmation", False)),
                    "clarification": parsed.get("clarification"),
                    "reply": str(parsed.get("reply") or "").strip(),
                }
                self._request_lock.release()
                return result
            except Exception:
                continue
        self._request_lock.release()
        return None
