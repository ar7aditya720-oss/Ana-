import json
import math
import os
import re
import threading
from config import INTENT_MODEL_PATH, ensure_data_dir


def normalize_text(text: str) -> str:
    s = text.lower()
    s = (
        s.replace("whats app", "whatsapp")
        .replace("what's up", "whatsapp")
        .replace("what app", "whatsapp")
        .replace("you tube", "youtube")
        .replace("u tube", "youtube")
        .replace("open tube", "open youtube")
        .replace("g mail", "gmail")
        .replace("e mail", "email")
        .replace("visual code", "visual studio code")
        .replace("kholo", "open")
        .replace("chalu karo", "open")
        .replace("band karo", "close")
    )
    cleaned = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", cleaned).strip()


class AdaptiveIntentLearner:
    """
    Lightweight offline ML intent classifier + alias learner.
    Uses O(1) learned alias lookup and char-trigram + word n-gram cosine similarity
    with online centroid updates so Ana learns from every command.
    """

    def __init__(self, model_path: str = INTENT_MODEL_PATH):
        self.model_path = model_path
        self._lock = threading.Lock()
        self.prototypes: dict[str, dict[str, float]] = {}
        self.counts: dict[str, int] = {}
        self.aliases: dict[str, str] = {}
        self._load_or_seed()

    def _load_or_seed(self):
        if os.path.exists(self.model_path):
            try:
                with open(self.model_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                self.prototypes = data.get("prototypes", {})
                self.counts = data.get("counts", {})
                self.aliases = data.get("aliases", {})
                if self.prototypes:
                    return
            except Exception:
                self.prototypes, self.counts, self.aliases = {}, {}, {}
        self._seed_defaults()
        self._save()

    def _seed_defaults(self):
        seeds = {
            "greeting": ["hello", "hi", "hey", "hello ana", "good morning"],
            "time": ["what time is it", "current time", "tell me the time", "time now"],
            "date": ["whats todays date", "what is today date", "today date", "what day is it"],
            "battery": ["battery status", "show battery status", "battery percentage"],
            "open_youtube": ["open youtube", "launch youtube", "start youtube"],
            "open_google": ["open google", "launch google"],
            "open_chrome": ["open chrome", "launch chrome", "open browser"],
            "open_whatsapp": ["open whatsapp", "launch whatsapp", "start whatsapp"],
            "open_email": ["open email", "open mail", "check email", "open outlook", "open gmail"],
            "open_vscode": ["open vs code", "open visual studio code", "launch vscode"],
            "open_settings": ["open settings", "windows settings", "open system settings"],
            "open_wifi": ["open wifi settings", "wifi settings", "wi fi settings"],
            "open_bluetooth": ["open bluetooth settings", "bluetooth settings"],
            "open_calculator": ["open calculator", "launch calc", "calculator"],
            "open_notes": ["open notes", "open notepad", "my notes"],
            "create_reminder": ["create a reminder", "set a reminder", "remind me"],
            "media_play_pause": ["play media", "pause media", "play pause", "resume music", "pause music"],
            "media_next": ["next song", "next track", "skip track"],
            "media_prev": ["previous song", "previous track"],
            "volume_up": ["volume up", "increase volume", "louder"],
            "volume_down": ["volume down", "decrease volume", "quieter"],
            "volume_mute": ["mute volume", "silence volume"],
            "hide_ana": ["hide ana", "hide", "close ana", "close it", "close", "dismiss", "minimize ana"],
        }
        for intent, phrases in seeds.items():
            self.counts[intent] = 1
            for p in phrases:
                self._update_prototype(p, intent, weight=1.0)

    @staticmethod
    def _extract_features(norm: str) -> dict[str, float]:
        feats: dict[str, float] = {}
        tokens = [t for t in norm.split(" ") if t]
        for t in tokens:
            feats[f"w:{t}"] = feats.get(f"w:{t}", 0.0) + 1.4
            padded = f"^{t}$"
            for i in range(len(padded) - 2):
                tri = padded[i : i + 3]
                feats[f"c:{tri}"] = feats.get(f"c:{tri}", 0.0) + 0.7
        for i in range(len(tokens) - 1):
            bi = f"{tokens[i]}_{tokens[i + 1]}"
            feats[f"b:{bi}"] = feats.get(f"b:{bi}", 0.0) + 1.8
        AdaptiveIntentLearner._normalize_vec(feats)
        return feats

    @staticmethod
    def _normalize_vec(vec: dict[str, float]):
        norm_sq = sum(v * v for v in vec.values())
        if norm_sq <= 1e-12:
            return
        inv = 1.0 / math.sqrt(norm_sq)
        for k in list(vec.keys()):
            vec[k] *= inv

    @staticmethod
    def _cosine(a: dict[str, float], b: dict[str, float]) -> float:
        if not a or not b:
            return 0.0
        small, large = (a, b) if len(a) <= len(b) else (b, a)
        return sum(v * large[k] for k, v in small.items() if k in large)

    def _update_prototype(self, norm: str, intent_id: str, weight: float):
        vec = self._extract_features(norm)
        if not vec:
            return
        proto = self.prototypes.setdefault(intent_id, {})
        for k, v in vec.items():
            proto[k] = proto.get(k, 0.0) + v * weight
        self._normalize_vec(proto)

    def predict(self, raw_text: str):
        norm = normalize_text(raw_text)
        if not norm:
            return None
        with self._lock:
            if norm in self.aliases:
                packed = self.aliases[norm]
                parts = packed.split("|", 1)
                return {
                    "intent_id": parts[0],
                    "confidence": 1.0,
                    "argument": parts[1] if len(parts) > 1 and parts[1] else None,
                    "from_alias": True,
                }

            q_vec = self._extract_features(norm)
            if not q_vec:
                return None

            best_intent = None
            best_score = 0.0
            for intent, proto in self.prototypes.items():
                sim = self._cosine(q_vec, proto)
                count = self.counts.get(intent, 1)
                score = min(1.0, sim * (1.0 + 0.04 * math.log1p(count)))
                if score > best_score:
                    best_score = score
                    best_intent = intent

            if best_intent and best_score >= 0.42:
                return {
                    "intent_id": best_intent,
                    "confidence": best_score,
                    "argument": None,
                    "from_alias": False,
                }
            return None

    def learn(self, raw_text: str, intent_id: str, argument: str | None = None, save_alias: bool = False):
        norm = normalize_text(raw_text)
        if not norm:
            return
        with self._lock:
            self.counts[intent_id] = self.counts.get(intent_id, 0) + 1
            self._update_prototype(norm, intent_id, weight=0.35)
            if save_alias:
                self.aliases[norm] = f"{intent_id}|{argument}" if argument else intent_id
            self._save()

    def learned_count(self) -> int:
        with self._lock:
            return sum(self.counts.values())

    def reset(self):
        with self._lock:
            self.prototypes, self.counts, self.aliases = {}, {}, {}
            self._seed_defaults()
            self._save()

    def _save(self):
        try:
            ensure_data_dir()
            with open(self.model_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "prototypes": self.prototypes,
                        "counts": self.counts,
                        "aliases": self.aliases,
                    },
                    f,
                )
        except Exception:
            pass
