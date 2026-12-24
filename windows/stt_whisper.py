"""Local Faster-Whisper adapter for ANA's Windows command transcription.

The adapter is intentionally independent of Notype's UI/provider stack. It accepts
ANA's existing in-memory PCM capture and returns plain text; Vosk remains the
wake-word engine and the fallback when Whisper is unavailable.
"""

import math
import threading

import numpy as np


class FasterWhisperAdapter:
    """Lazy-loaded CPU INT8 speech recognition with automatic language detection."""

    def __init__(self, model_size: str = "tiny", language: str = "auto"):
        self.model_size = model_size
        self.language = language
        self._model = None
        self._lock = threading.Lock()
        self._unavailable_reason: str | None = None
        self.last_error: str | None = None

    def set_model_size(self, model_size: str):
        with self._lock:
            if model_size != self.model_size:
                self.model_size = model_size
                self._model = None
                self._unavailable_reason = None

    def set_language(self, language: str = "auto"):
        value = (language or "auto").strip().lower()
        self.language = "auto" if value in ("", "auto", "detect") else value

    def _ensure_loaded(self):
        with self._lock:
            if self._model is not None:
                return self._model
            if self._unavailable_reason is not None:
                return None
            try:
                from faster_whisper import WhisperModel

                self._model = WhisperModel(
                    self.model_size,
                    device="cpu",
                    compute_type="int8",
                    cpu_threads=4,
                    num_workers=1,
                )
                return self._model
            except Exception as error:
                self._unavailable_reason = str(error)
                self.last_error = self._unavailable_reason
                return None

    def speech_to_text(self, pcm_int16: np.ndarray, sample_rate: int = 16000) -> dict:
        if pcm_int16 is None or len(pcm_int16) < int(sample_rate * 0.35):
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
            language = None if self.language == "auto" else self.language
            segments, info = model.transcribe(
                audio_f32,
                language=language,
                beam_size=3,
                best_of=3,
                temperature=0.0,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 400},
                condition_on_previous_text=False,
                no_speech_threshold=0.6,
                log_prob_threshold=-1.0,
                compression_ratio_threshold=2.4,
            )
            segment_list = list(segments)
            text = " ".join(segment.text.strip() for segment in segment_list if segment.text).strip()
            if segment_list:
                average_log_probability = sum(
                    getattr(segment, "avg_logprob", -0.4) for segment in segment_list
                ) / len(segment_list)
                confidence = max(0.0, min(1.0, math.exp(average_log_probability)))
            else:
                confidence = 0.0

            self.last_error = None
            return {
                "ok": bool(text),
                "text": text,
                "language": getattr(info, "language", "") or "",
                "confidence": confidence,
            }
        except Exception as error:
            self.last_error = str(error)
            return {
                "ok": False,
                "text": "",
                "language": "",
                "confidence": 0.0,
                "error": self.last_error,
            }
