"""Local Faster-Whisper adapter for ANA's Windows command & dictation transcription.

The adapter is intentionally independent of Notype's cloud/UI stack. It accepts
ANA's existing in-memory PCM capture and returns structured transcription results;
Vosk remains the wake-word engine and the offline fallback when Whisper is unavailable.
"""

import math
import os
import threading

import numpy as np

from config import DATA_DIR

SUPPORTED_WHISPER_MODELS = ("tiny", "base", "small", "medium")
WHISPER_CACHE_DIR = os.path.join(DATA_DIR, "models", "whisper")


class FasterWhisperAdapter:
    """Lazy-loaded local speech recognition with CPU INT8 default and optional GPU auto-detect."""

    def __init__(
        self,
        model_size: str = "tiny",
        language: str = "auto",
        beam_size: int = 1,
        vad_filter: bool = True,
        device: str = "cpu",
        min_silence_ms: int = 500,
        download_root: str = WHISPER_CACHE_DIR,
    ):
        self.model_size = self._validate_model_size(model_size)
        self.language = self._normalize_language(language)
        self.beam_size = max(1, min(8, int(beam_size)))
        self.vad_filter = bool(vad_filter)
        self.device = (device or "cpu").strip().lower()
        self.min_silence_ms = max(150, min(2000, int(min_silence_ms)))
        self.download_root = download_root

        self._model = None
        self._active_device = "cpu"
        self._loading = False
        self._lock = threading.Lock()
        self._unavailable_reason: str | None = None
        self.last_error: str | None = None

    @staticmethod
    def _validate_model_size(model_size: str) -> str:
        val = (model_size or "tiny").strip().lower()
        return val if val in SUPPORTED_WHISPER_MODELS else "tiny"

    @staticmethod
    def _normalize_language(language: str) -> str:
        value = (language or "auto").strip().lower()
        return "auto" if value in ("", "auto", "detect") else value

    def set_model_size(self, model_size: str):
        validated = self._validate_model_size(model_size)
        with self._lock:
            if validated != self.model_size:
                self.model_size = validated
                self._model = None
                self._unavailable_reason = None

    def set_language(self, language: str = "auto"):
        self.language = self._normalize_language(language)

    def configure(
        self,
        model_size: str | None = None,
        language: str | None = None,
        beam_size: int | None = None,
        vad_filter: bool | None = None,
        device: str | None = None,
        min_silence_ms: int | None = None,
    ):
        if model_size is not None:
            self.set_model_size(model_size)
        if language is not None:
            self.set_language(language)
        if beam_size is not None:
            self.beam_size = max(1, min(8, int(beam_size)))
        if vad_filter is not None:
            self.vad_filter = bool(vad_filter)
        if min_silence_ms is not None:
            self.min_silence_ms = max(150, min(2000, int(min_silence_ms)))
        if device is not None:
            new_dev = (device or "cpu").strip().lower()
            with self._lock:
                if new_dev != self.device:
                    self.device = new_dev
                    self._model = None
                    self._unavailable_reason = None

    def is_model_cached(self) -> bool:
        if not os.path.isdir(self.download_root):
            return False
        needle = f"faster-whisper-{self.model_size}"
        try:
            for entry in os.listdir(self.download_root):
                if needle in entry.lower():
                    return True
        except Exception:
            pass
        return False

    def get_status(self) -> dict:
        return {
            "model_size": self.model_size,
            "language": self.language,
            "loaded": self._model is not None,
            "loading": self._loading,
            "cached": self.is_model_cached(),
            "device": self._active_device if self._model is not None else self.device,
            "unavailable_reason": self._unavailable_reason,
            "last_error": self.last_error,
        }

    def _ensure_loaded(self, on_status=None):
        with self._lock:
            if self._model is not None:
                return self._model
            if self._unavailable_reason is not None:
                return None
            self._loading = True
            try:
                os.makedirs(self.download_root, exist_ok=True)
                if on_status:
                    msg = (
                        f"Loading cached Whisper ({self.model_size})..."
                        if self.is_model_cached()
                        else f"Downloading Whisper ({self.model_size}) on first use..."
                    )
                    on_status(msg)
                from faster_whisper import WhisperModel

                # Try requested device (e.g. auto/cuda) if not cpu, then fall back to cpu int8.
                attempts = [("cpu", "int8")]
                if self.device in ("auto", "cuda"):
                    attempts.insert(0, ("cuda", "float16"))

                last_exc = None
                for dev, compute in attempts:
                    try:
                        self._model = WhisperModel(
                            self.model_size,
                            device=dev,
                            compute_type=compute,
                            cpu_threads=4,
                            num_workers=1,
                            download_root=self.download_root,
                        )
                        self._active_device = dev
                        self.last_error = None
                        return self._model
                    except Exception as exc:
                        last_exc = exc
                        continue

                self._unavailable_reason = str(last_exc or "Faster-Whisper initialization failed")
                self.last_error = self._unavailable_reason
                return None
            except Exception as error:
                self._unavailable_reason = str(error)
                self.last_error = self._unavailable_reason
                return None
            finally:
                self._loading = False

    def speech_to_text(
        self,
        pcm_int16: np.ndarray,
        sample_rate: int = 16000,
        min_duration_s: float = 0.35,
        initial_prompt: str | None = None,
        on_status=None,
    ) -> dict:
        min_samples = int(sample_rate * max(0.1, float(min_duration_s)))
        if pcm_int16 is None or len(pcm_int16) < min_samples:
            return {"ok": False, "text": "", "language": "", "confidence": 0.0}

        model = self._ensure_loaded(on_status=on_status)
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
            kwargs = {
                "language": language,
                "beam_size": self.beam_size,
                "best_of": max(1, self.beam_size),
                "temperature": 0.0,
                "vad_filter": self.vad_filter,
                "vad_parameters": {"min_silence_duration_ms": self.min_silence_ms, "speech_pad_ms": 250},
                "condition_on_previous_text": False,
                "no_speech_threshold": 0.75,
                "log_prob_threshold": -1.2,
                "compression_ratio_threshold": 2.4,
            }
            if initial_prompt:
                kwargs["initial_prompt"] = initial_prompt

            segments, info = model.transcribe(audio_f32, **kwargs)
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
