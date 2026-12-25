"""Local custom vocabulary manager for ANA dictation & transcription."""

import json
import os
import re

from config import DATA_DIR, ensure_data_dir

VOCABULARY_PATH = os.path.join(DATA_DIR, "vocabulary.json")

DEFAULT_VOCABULARY = [
    {"term": "ANA", "spoken_forms": ["ana", "anna"]},
    {"term": "Notype", "spoken_forms": ["no type", "notype"]},
    {"term": "Faster-Whisper", "spoken_forms": ["faster whisper"]},
    {"term": "Ollama", "spoken_forms": ["ollama", "oh lama"]},
]


class VocabularyManager:
    """Manages user-defined terms, abbreviations, and spoken-to-written replacements."""

    def __init__(self, path: str = VOCABULARY_PATH):
        self.path = path
        self.entries: list[dict] = []
        self.load()

    def load(self):
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    self.entries = [self._normalize_entry(e) for e in data if self._normalize_entry(e)]
                    return
            except Exception:
                pass
        self.entries = [dict(e) for e in DEFAULT_VOCABULARY]

    def save(self):
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        else:
            ensure_data_dir()
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.entries, f, indent=2, ensure_ascii=False)

    @staticmethod
    def _normalize_entry(entry) -> dict | None:
        if isinstance(entry, str):
            term = entry.strip()
            return {"term": term, "spoken_forms": []} if term else None
        if isinstance(entry, dict):
            term = str(entry.get("term", "")).strip()
            if not term:
                return None
            spoken = [str(s).strip() for s in entry.get("spoken_forms", []) if str(s).strip()]
            return {"term": term, "spoken_forms": spoken}
        return None

    def list_terms(self) -> list[dict]:
        return list(self.entries)

    def add_term(self, term: str, spoken_forms: list[str] | None = None) -> bool:
        clean = (term or "").strip()
        if not clean:
            return False
        spoken = [s.strip() for s in (spoken_forms or []) if s and s.strip()]
        for existing in self.entries:
            if existing["term"].lower() == clean.lower():
                existing["term"] = clean
                if spoken:
                    existing["spoken_forms"] = list(dict.fromkeys(existing["spoken_forms"] + spoken))
                self.save()
                return True
        self.entries.append({"term": clean, "spoken_forms": spoken})
        self.save()
        return True

    def update_term(self, old_term: str, new_term: str, spoken_forms: list[str] | None = None) -> bool:
        clean_new = (new_term or "").strip()
        if not clean_new:
            return False
        for entry in self.entries:
            if entry["term"].lower() == (old_term or "").strip().lower():
                entry["term"] = clean_new
                if spoken_forms is not None:
                    entry["spoken_forms"] = [s.strip() for s in spoken_forms if s and s.strip()]
                self.save()
                return True
        return False

    def delete_term(self, term: str) -> bool:
        needle = (term or "").strip().lower()
        before = len(self.entries)
        self.entries = [e for e in self.entries if e["term"].lower() != needle]
        if len(self.entries) != before:
            self.save()
            return True
        return False

    def import_file(self, filepath: str) -> int:
        if not os.path.exists(filepath):
            return 0
        added = 0
        with open(filepath, "r", encoding="utf-8") as f:
            raw = f.read()
        if filepath.lower().endswith(".json"):
            data = json.loads(raw)
            if isinstance(data, list):
                for item in data:
                    norm = self._normalize_entry(item)
                    if norm and self.add_term(norm["term"], norm["spoken_forms"]):
                        added += 1
            return added
        for part in re.split(r"[\r\n,;]+", raw):
            t = part.strip()
            if t and self.add_term(t):
                added += 1
        return added

    def export_file(self, filepath: str):
        with open(filepath, "w", encoding="utf-8") as f:
            if filepath.lower().endswith(".json"):
                json.dump(self.entries, f, indent=2, ensure_ascii=False)
            else:
                f.write("\n".join(e["term"] for e in self.entries))

    def build_whisper_prompt(self, max_terms: int = 40) -> str:
        terms = [e["term"] for e in self.entries[:max_terms] if e.get("term")]
        return ", ".join(terms)

    def apply_post_processing(self, text: str) -> str:
        if not text or not self.entries:
            return text
        result = text
        for entry in self.entries:
            term = entry["term"]
            candidates = list(entry.get("spoken_forms", [])) + [term]
            # Sort longest first so multi-word spoken forms match before substrings
            candidates = sorted(set(candidates), key=len, reverse=True)
            for cand in candidates:
                if not cand:
                    continue
                pattern = r"(?<!\w)" + re.escape(cand) + r"(?!\w)"
                result = re.sub(pattern, term, result, flags=re.IGNORECASE)
        return result
