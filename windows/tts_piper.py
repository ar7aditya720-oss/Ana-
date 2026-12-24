import io
import os
import shutil
import subprocess
import wave
import numpy as np
import sounddevice as sd
from config import DATA_DIR

VOICES_DIR = os.path.join(DATA_DIR, "voices")


class PiperTtsAdapter:
    """
    Local neural TTS via Piper (when piper binary + .onnx voice model are present),
    with instant interruption support and automatic fallback to Windows SAPI.
    """

    def __init__(self, voices_dir: str = VOICES_DIR):
        self.voices_dir = voices_dir
        self._active_proc = None

    def find_piper_and_model(self) -> tuple[str | None, str | None]:
        piper_exe = shutil.which("piper") or shutil.which("piper.exe")
        if not piper_exe:
            cand = os.path.join(DATA_DIR, "piper", "piper.exe")
            if os.path.exists(cand):
                piper_exe = cand
        if not piper_exe or not os.path.isdir(self.voices_dir):
            return None, None
        for fname in os.listdir(self.voices_dir):
            if fname.endswith(".onnx"):
                return piper_exe, os.path.join(self.voices_dir, fname)
        return None, None

    def is_available(self) -> bool:
        exe, model = self.find_piper_and_model()
        return bool(exe and model)

    def speak(self, text: str) -> bool:
        exe, model = self.find_piper_and_model()
        if not exe or not model:
            return False
        try:
            proc = subprocess.Popen(
                [exe, "--model", model, "--output_raw"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self._active_proc = proc
            raw_pcm, _ = proc.communicate(input=text.encode("utf-8"), timeout=15)
            self._active_proc = None
            if not raw_pcm:
                return False
            arr = np.frombuffer(raw_pcm, dtype=np.int16)
            sd.play(arr, samplerate=22050, blocking=True)
            return True
        except Exception:
            self._active_proc = None
            return False

    def stop(self):
        try:
            sd.stop()
        except Exception:
            pass
        if self._active_proc:
            try:
                self._active_proc.terminate()
            except Exception:
                pass
            self._active_proc = None
