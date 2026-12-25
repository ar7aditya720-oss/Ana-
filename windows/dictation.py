"""Independent Notype-inspired dictation controller for ANA.

Strictly separated from WindowsCommandRouter: dictated speech is NEVER routed
to command execution.
"""

import threading
import time
import numpy as np
import sounddevice as sd

from text_inserter import TextInserter, get_foreground_window, get_window_title
from transcript_processor import process_transcript


class DictationController:
    """Manages hold-to-dictate and toggle-to-dictate lifecycle & state."""

    STATES = ("idle", "listening", "transcribing", "inserting", "completed", "error")

    def __init__(
        self,
        get_cfg,
        audio_engine,
        vocabulary=None,
        inserter: TextInserter | None = None,
        on_state_change=None,
        get_fg_hwnd=None,
    ):
        self.get_cfg = get_cfg
        self.audio_engine = audio_engine
        self.vocabulary = vocabulary
        self.inserter = inserter or TextInserter()
        self.on_state_change = on_state_change
        self.get_fg_hwnd = get_fg_hwnd or get_foreground_window

        self._lock = threading.Lock()
        self.state = "idle"
        self.mode = "toggle"
        self.target_hwnd = 0
        self.target_title = ""
        self.started_at = 0.0
        self.last_error = ""
        self.last_text = ""

        # Standalone fallback stream if background audio_engine is not running
        self._standalone_stream = None
        self._standalone_chunks: list[np.ndarray] = []

    def _emit_state(self, state: str, message: str = "", preview: str = ""):
        self.state = state
        if self.on_state_change:
            try:
                self.on_state_change(
                    {
                        "state": state,
                        "mode": self.mode,
                        "message": message,
                        "preview": preview,
                        "target_title": self.target_title,
                        "duration_s": round(max(0.0, time.monotonic() - self.started_at), 1)
                        if self.started_at
                        else 0.0,
                    }
                )
            except Exception:
                pass

    def is_listening(self) -> bool:
        return self.state == "listening"

    def start(self, mode: str = "toggle", target_hwnd: int | None = None) -> bool:
        cfg = self.get_cfg()
        if not cfg.get("dictation_enabled", True):
            self.last_error = "Dictation is disabled in settings."
            self._emit_state("error", self.last_error)
            return False

        with self._lock:
            if self.state in ("listening", "transcribing", "inserting"):
                return False
            self.mode = mode
            self.target_hwnd = target_hwnd if target_hwnd is not None else self.get_fg_hwnd()
            self.target_title = get_window_title(self.target_hwnd)
            self.started_at = time.monotonic()
            self.last_error = ""

            if self.audio_engine and self.audio_engine.is_running():
                self.audio_engine.start_dictation_capture()
            else:
                if not self._start_standalone_capture(cfg):
                    return False

            self._emit_state("listening", f"Dictating ({mode})…")
            return True

    def _start_standalone_capture(self, cfg: dict) -> bool:
        self._standalone_chunks = []
        try:
            def _cb(indata, _frames, _time_info, _status):
                self._standalone_chunks.append(indata[:, 0].copy())

            self._standalone_stream = sd.InputStream(
                samplerate=16000,
                channels=1,
                dtype="int16",
                blocksize=320,
                device=cfg.get("mic_device_index"),
                callback=_cb,
            )
            self._standalone_stream.start()
            return True
        except Exception as exc:
            self._standalone_stream = None
            self.last_error = f"Microphone error: {exc}"
            self._emit_state("error", self.last_error)
            return False

    def stop_and_insert(self, async_worker: bool = True):
        with self._lock:
            if self.state != "listening":
                return None
            self._emit_state("transcribing", "Transcribing…")

            if self.audio_engine and self.audio_engine.is_dictating():
                pcm = self.audio_engine.stop_dictation_capture()
            else:
                pcm = self._stop_standalone_capture()

        if async_worker:
            t = threading.Thread(target=self._process_and_insert, args=(pcm,), daemon=True)
            t.start()
            return t
        return self._process_and_insert(pcm)

    def cancel(self):
        with self._lock:
            if self.audio_engine and self.audio_engine.is_dictating():
                self.audio_engine.stop_dictation_capture()
            self._stop_standalone_capture()
            self.started_at = 0.0
            self._emit_state("idle", "Dictation cancelled.")

    def toggle(self, target_hwnd: int | None = None):
        if self.is_listening():
            self.stop_and_insert()
        elif self.state in ("idle", "completed", "error"):
            self.start(mode="toggle", target_hwnd=target_hwnd)

    def _stop_standalone_capture(self) -> np.ndarray:
        if self._standalone_stream is not None:
            try:
                self._standalone_stream.stop()
                self._standalone_stream.close()
            except Exception:
                pass
            self._standalone_stream = None
        chunks = self._standalone_chunks
        self._standalone_chunks = []
        return np.concatenate(chunks) if chunks else np.array([], dtype=np.int16)

    def _process_and_insert(self, pcm: np.ndarray) -> dict:
        cfg = self.get_cfg()
        if pcm is None or len(pcm) < int(16000 * float(cfg.get("capture_min_seconds", 0.35))):
            self.last_error = "Recording too short."
            self._emit_state("idle", self.last_error)
            return {"ok": False, "error": self.last_error}

        prompt = self.vocabulary.build_whisper_prompt() if self.vocabulary else None
        stt_res = self.audio_engine.transcribe_pcm(pcm, initial_prompt=prompt)
        raw_text = (stt_res.get("text") or "").strip()
        if not raw_text:
            self.last_error = "No speech detected."
            self._emit_state("error", self.last_error)
            return {"ok": False, "error": self.last_error}

        formatted = process_transcript(
            raw_text,
            mode=cfg.get("dictation_cleanup_mode", "clean"),
            spoken_punctuation=cfg.get("dictation_spoken_punctuation", True),
            remove_fillers=cfg.get("dictation_remove_fillers", False),
            vocabulary=self.vocabulary,
        )

        self._emit_state("inserting", "Inserting text…", preview=formatted)
        ins_res = self.inserter.insert_text(
            formatted + " ",
            target_hwnd=self.target_hwnd,
            method=cfg.get("dictation_insert_method", "clipboard"),
            preserve_clipboard=cfg.get("dictation_preserve_clipboard", True),
            abort_on_focus_change=cfg.get("dictation_abort_on_focus_change", True),
        )
        if not ins_res.get("ok"):
            self.last_error = ins_res.get("error", "Insertion failed.")
            self._emit_state("error", self.last_error, preview=formatted)
            return {"ok": False, "error": self.last_error, "text": formatted}

        self.last_text = formatted
        self._emit_state("completed", "Inserted.", preview=formatted)
        return {"ok": True, "text": formatted, "engine": stt_res.get("engine", "")}
