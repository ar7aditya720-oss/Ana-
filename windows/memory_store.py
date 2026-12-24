from contextlib import closing
import datetime
import os
import re
import sqlite3
import threading
from config import DATA_DIR, ensure_data_dir

DB_PATH = os.path.join(DATA_DIR, "hey_memory.db")


class MemoryStore:
    """
    Local SQLite storage for:
     1. Short-term conversation context
     2. Opt-in personal memory (viewable, editable, deletable)
     3. Filename/metadata-only index (never reads private file contents)
     4. Action execution audit log
    """

    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self):
        ensure_data_dir()
        return closing(sqlite3.connect(self.db_path, check_same_thread=False))

    def _init_db(self):
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS conversation_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    intent TEXT,
                    ts TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS personal_memory (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mem_key TEXT UNIQUE NOT NULL,
                    mem_value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS file_index (
                    path TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    norm_name TEXT NOT NULL,
                    ext TEXT,
                    size_bytes INTEGER,
                    mtime REAL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS execution_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    transcript TEXT NOT NULL,
                    intent TEXT NOT NULL,
                    target TEXT,
                    ok INTEGER NOT NULL,
                    ts TEXT NOT NULL
                )
                """
            )
            conn.commit()

    # --- Short-term conversation context ---
    def add_turn(self, role: str, text: str, intent: str = ""):
        now = datetime.datetime.now().isoformat()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO conversation_history (role, text, intent, ts) VALUES (?, ?, ?, ?)",
                (role, text, intent, now),
            )
            conn.execute(
                "DELETE FROM conversation_history WHERE id NOT IN (SELECT id FROM conversation_history ORDER BY id DESC LIMIT 20)"
            )
            conn.commit()

    def get_recent_turns(self, limit: int = 6) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT role, text, intent, ts FROM conversation_history ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {"role": r[0], "text": r[1], "intent": r[2], "ts": r[3]}
            for r in reversed(rows)
        ]

    # --- Opt-in personal memory ---
    def remember(self, key: str, value: str):
        k = key.strip().lower()
        v = value.strip()
        if not k or not v:
            return
        now = datetime.datetime.now().isoformat()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO personal_memory (mem_key, mem_value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(mem_key) DO UPDATE SET mem_value=excluded.mem_value, updated_at=excluded.updated_at
                """,
                (k, v, now),
            )
            conn.commit()

    def list_memories(self) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, mem_key, mem_value, updated_at FROM personal_memory ORDER BY updated_at DESC"
            ).fetchall()
        return [{"id": r[0], "key": r[1], "value": r[2], "updated_at": r[3]} for r in rows]

    def search_memories(self, query: str) -> list[dict]:
        q = f"%{query.strip().lower()}%"
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, mem_key, mem_value, updated_at FROM personal_memory WHERE lower(mem_key) LIKE ? OR lower(mem_value) LIKE ?",
                (q, q),
            ).fetchall()
        return [{"id": r[0], "key": r[1], "value": r[2], "updated_at": r[3]} for r in rows]

    def delete_memory(self, mem_key: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM personal_memory WHERE lower(mem_key)=?", (mem_key.strip().lower(),))
            conn.commit()
            return cur.rowcount > 0

    # --- Filename & metadata-only index (never reads file contents) ---
    def rebuild_file_index(self, max_files: int = 3000):
        home = os.path.expanduser("~")
        roots = [
            os.path.join(home, "Desktop"),
            os.path.join(home, "Documents"),
            os.path.join(home, "Downloads"),
        ]
        entries = []
        for root_dir in roots:
            if not os.path.isdir(root_dir):
                continue
            for dirpath, dirnames, filenames in os.walk(root_dir):
                dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in ("node_modules", ".venv", "__pycache__", ".git")]
                for fn in filenames:
                    if fn.startswith("."):
                        continue
                    full = os.path.join(dirpath, fn)
                    try:
                        st = os.stat(full)
                        norm = re.sub(r"[^a-z0-9\s]", " ", fn.lower())
                        norm = re.sub(r"\s+", " ", norm).strip()
                        entries.append((full, fn, norm, os.path.splitext(fn)[1].lower(), st.st_size, st.st_mtime))
                    except Exception:
                        continue
                    if len(entries) >= max_files:
                        break
                if len(entries) >= max_files:
                    break

        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM file_index")
            conn.executemany(
                "INSERT OR REPLACE INTO file_index (path, name, norm_name, ext, size_bytes, mtime) VALUES (?, ?, ?, ?, ?, ?)",
                entries,
            )
            conn.commit()
        return len(entries)

    def search_files(self, query: str, limit: int = 5) -> list[dict]:
        q = re.sub(r"[^a-z0-9\s]", " ", query.lower()).strip()
        if not q:
            return []
        tokens = q.split()
        like = f"%{tokens[0]}%"
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT path, name, ext, size_bytes FROM file_index WHERE norm_name LIKE ? ORDER BY mtime DESC LIMIT 30",
                (like,),
            ).fetchall()
        scored = []
        for path, name, ext, size_b in rows:
            nl = name.lower()
            hits = sum(1 for t in tokens if t in nl)
            if hits > 0:
                scored.append((hits, {"path": path, "name": name, "ext": ext, "size_bytes": size_b}))
        scored.sort(key=lambda x: -x[0])
        return [x[1] for x in scored[:limit]]

    # --- Safety execution log ---
    def log_execution(self, transcript: str, intent: str, target: str, ok: bool):
        now = datetime.datetime.now().isoformat()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO execution_log (transcript, intent, target, ok, ts) VALUES (?, ?, ?, ?, ?)",
                (transcript, intent, target, 1 if ok else 0, now),
            )
            conn.execute(
                "DELETE FROM execution_log WHERE id NOT IN (SELECT id FROM execution_log ORDER BY id DESC LIMIT 200)"
            )
            conn.commit()
