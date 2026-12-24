import math
import threading
import numpy as np


class FasterWhisperAdapter:
    """
    Faster-Whisper STT adapter (CPU int8, VAD-filtered) supporting English, Hindi,
    and Hinglish speech without paid API keys. Lazy-loads on first use.
    """

    def __init__(self, model_size: str = "base"):
        self.model_size = model_size
        self._model = None
        self._lock = threading.Lock()
        self._unavailable_reason: str | None = None

    def set_model_size(self, model_size: str):
        with self._lock:
            if model_size != self.model_size:
                self.model_size = model_size
                self._model = None
                self._unavailable_reason = None

    def _ensure_loaded(self):
        with self._lock:
            if self._model is not None:
                return self._model
            if self._unavailable_reason is not None:
                return None
            try:
                from faster_whisper import WhisperModel
                self._model = WhisperModel(self.model_size, device="cpu", compute_type="int8")
                return self._model
            except Exception as e:
                self._unavailable_reason = str(e)
                return None

    def speech_to_text(self, pcm_int16: np.ndarray, sample_rate: int = 16000) -> dict:
        if pcm_int16 is None or len(pcm_int16) < int(sample_rate * 0.25):
            return {"ok": False, "text": "", "language": "", "confidence": 0.0}

        model = self._ensure_loaded()
        if model is None:
            return {
                "ok": False,
                "text": "",
                "language": "",
                "confidence": 0.0,
                "error": self._unavailable_reason or "Faster-Whisper unavailable",
            }

        try:
            audio_f32 = pcm_int16.astype(np.float32) / 32768.0
            segments, info = model.transcribe(
                audio_f32,
                beam_size=5,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 400},
            )
            seg_list = list(segments)
            text = " ".join(s.text.strip() for s in seg_list if s.text).strip()
            if seg_list:
                avg_logprob = sum(getattr(s, "avg_logprob", -0.4) for s in seg_list) / len(seg_list)
                conf = max(0.0, min(1.0, math.exp(avg_logprob)))
            else:
                conf = 0.0
            return {
                "ok": bool(text),
                "text": text,
                "language": getattr(info, "language", "en"),
                "confidence": conf,
            }
        except Exception as e:
            return {"ok": False, "text": "", "language": "", "confidence": 0.0, "error": str(e)}
