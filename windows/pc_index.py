import json
import os
import re
import subprocess
import threading


def _norm(s: str) -> str:
    s = s.lower()
    s = s.replace("whats app", "whatsapp").replace("you tube", "youtube").replace("vs code", "visual studio code")
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


class PcResourceIndex:
    """
    Safely indexes installed Windows Start Menu / UWP apps and user folders
    so Ana can open apps and folders via allow-listed launches (no arbitrary shell execution).
    """

    def __init__(self):
        self._lock = threading.Lock()
        self.apps: list[dict] = []
        self.folders: list[dict] = []
        self._indexed = False

    def ensure_indexed(self):
        with self._lock:
            if not self._indexed:
                self._build_index()

    def refresh(self):
        with self._lock:
            self._build_index()

    def _build_index(self):
        apps: list[dict] = []
        seen_app_keys = set()

        # 1. Start Menu shortcuts (.lnk / .url)
        start_dirs = [
            os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
            os.path.join(os.environ.get("PROGRAMDATA", ""), r"Microsoft\Windows\Start Menu\Programs"),
            os.path.join(os.path.expanduser("~"), "Desktop"),
        ]
        for base in start_dirs:
            if not base or not os.path.isdir(base):
                continue
            for root_dir, _, files in os.walk(base):
                for fname in files:
                    lower = fname.lower()
                    if not (lower.endswith(".lnk") or lower.endswith(".url")):
                        continue
                    label = os.path.splitext(fname)[0]
                    if "uninstall" in label.lower():
                        continue
                    n = _norm(label)
                    if not n or n in seen_app_keys:
                        continue
                    seen_app_keys.add(n)
                    apps.append({
                        "label": label,
                        "norm": n,
                        "kind": "shortcut",
                        "target": os.path.join(root_dir, fname),
                    })

        # 1b. Per-user AppData\Local\Programs executables (Antigravity, VS Code, etc.)
        local_programs = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")
        if local_programs and os.path.isdir(local_programs):
            try:
                for entry in os.scandir(local_programs):
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    for sub in os.scandir(entry.path):
                        if sub.is_file() and sub.name.lower().endswith(".exe"):
                            label = os.path.splitext(sub.name)[0]
                            if any(bad in label.lower() for bad in ("unins", "update", "crash", "helper")):
                                continue
                            n = _norm(label)
                            if n and n not in seen_app_keys:
                                seen_app_keys.add(n)
                                apps.append({
                                    "label": label,
                                    "norm": n,
                                    "kind": "shortcut",
                                    "target": sub.path,
                                })
            except Exception:
                pass

        # 2. Windows Store / UWP & Start Apps (covers WhatsApp Desktop, Clock, Store, etc.)
        try:
            ps = "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command", ps],
                creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=6,
                text=True,
                encoding="utf-8",
                errors="ignore",
            ).strip()
            if out:
                parsed = json.loads(out)
                if isinstance(parsed, dict):
                    parsed = [parsed]
                for item in parsed:
                    label = (item.get("Name") or "").strip()
                    appid = (item.get("AppID") or "").strip()
                    n = _norm(label)
                    if label and appid and n and n not in seen_app_keys:
                        seen_app_keys.add(n)
                        apps.append({
                            "label": label,
                            "norm": n,
                            "kind": "uwp",
                            "target": appid,
                        })
        except Exception:
            pass

        # 3. Safe User & PC Folders (depth <= 2 for Desktop/Documents/Downloads + user root)
        folders: list[dict] = []
        seen_folders = set()
        home = os.path.expanduser("~")
        primary_names = ["Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos"]
        for name in primary_names:
            p = os.path.join(home, name)
            if os.path.isdir(p):
                n = _norm(name)
                seen_folders.add(os.path.normcase(p))
                folders.append({"label": name, "norm": n, "path": p})

        # Also check OneDrive variants if present
        onedrive = os.environ.get("OneDrive")
        if onedrive and os.path.isdir(onedrive):
            for name in ["Desktop", "Documents", "Pictures"]:
                p = os.path.join(onedrive, name)
                if os.path.isdir(p) and os.path.normcase(p) not in seen_folders:
                    seen_folders.add(os.path.normcase(p))
                    folders.append({"label": name, "norm": _norm(name), "path": p})

        # Index top-level & second-level subfolders of Desktop, Documents, Downloads, Home
        scan_roots = [
            home,
            os.path.join(home, "Desktop"),
            os.path.join(home, "Documents"),
            os.path.join(home, "Downloads"),
        ]
        if onedrive and os.path.isdir(onedrive):
            scan_roots.append(os.path.join(onedrive, "Desktop"))
            scan_roots.append(os.path.join(onedrive, "Documents"))

        for sr in scan_roots:
            if not os.path.isdir(sr):
                continue
            try:
                with os.scandir(sr) as it:
                    for entry in it:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        if entry.name.startswith(".") or entry.name.startswith("$"):
                            continue
                        norm_path = os.path.normcase(entry.path)
                        if norm_path in seen_folders:
                            continue
                        seen_folders.add(norm_path)
                        folders.append({
                            "label": entry.name,
                            "norm": _norm(entry.name),
                            "path": entry.path,
                        })
            except Exception:
                pass

        self.apps = apps
        self.folders = folders
        self._indexed = True

    def find_app(self, query: str) -> dict | None:
        self.ensure_indexed()
        return self._match(query, self.apps)

    def find_folder(self, query: str) -> dict | None:
        self.ensure_indexed()
        return self._match(query, self.folders)

    def find_any(self, query: str) -> tuple[str, dict] | None:
        self.ensure_indexed()
        q = _norm(query)
        if not q:
            return None
        # Prefer exact match across both apps and folders
        for item in self.apps:
            if item["norm"] == q:
                return ("app", item)
        for item in self.folders:
            if item["norm"] == q:
                return ("folder", item)
        # Prefer folder if user explicitly mentions folder/directory
        if "folder" in q or "directory" in q:
            stripped = q.replace("folder", "").replace("directory", "").strip()
            f = self._match(stripped, self.folders)
            if f:
                return ("folder", f)
        app = self._match(q, self.apps)
        if app:
            return ("app", app)
        folder = self._match(q, self.folders)
        if folder:
            return ("folder", folder)
        return None

    @staticmethod
    def _match(query: str, items: list[dict]) -> dict | None:
        q = _norm(query)
        if not q:
            return None
        for item in items:
            if item["norm"] == q:
                return item
        for item in items:
            if item["norm"].startswith(q):
                return item
        for item in items:
            if q in item["norm"] or (len(item["norm"]) >= 3 and item["norm"] in q):
                return item
        q_tokens = set(q.split())
        best = None
        best_score = 0.0
        for item in items:
            i_tokens = set(item["norm"].split())
            if not i_tokens:
                continue
            jaccard = len(q_tokens & i_tokens) / len(q_tokens | i_tokens)
            if jaccard > best_score:
                best_score = jaccard
                best = item
        return best if best_score >= 0.45 else None

    @staticmethod
    def launch_app(item: dict) -> bool:
        try:
            if item["kind"] == "shortcut":
                os.startfile(item["target"])
                return True
            if item["kind"] == "uwp":
                subprocess.Popen(
                    ["explorer.exe", f"shell:AppsFolder\\{item['target']}"],
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                return True
        except Exception:
            return False
        return False

    @staticmethod
    def open_folder(item: dict) -> bool:
        try:
            os.startfile(item["path"])
            return True
        except Exception:
            return False
