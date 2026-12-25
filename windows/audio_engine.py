import json
import os
import re
import shutil
import threading
import time
import urllib.request
import zipfile
import numpy as np
import sounddevice as sd
from vosk import KaldiRecognizer, Model, SetLogLevel
from config import DATA_DIR, MODEL_DIR, MODEL_URL, ensure_data_dir
from stt_whisper import FasterWhisperAdapter

SetLogLevel(-1)

WAKE_GRAMMAR_JSON = json.dumps(
    [
        "hey",
        "hey hey",
        "hey ana",
        "hey anna",
        "hey hana",
        "hey hannah",
        "hey assistant",
        "hi ana",
        "ok ana",
        "okay ana",
        "ok",
        "okay",
        "oh",
        "ah",
        "uh",
        "um",
        "hi",
        "hello",
        "yes",
        "no",
        "yeah",
        "[unk]",
    ]
)


def is_wake_phrase(text: str) -> bool:
    norm = re.sub(r"[^a-z0-9\s]", " ", text.lower())
    norm = re.sub(r"\s+", " ", norm).strip()
    return norm in (
        "hey ana",
        "hey anna",
        "hey hana",
        "hey hannah",
        "hey assistant",
        "hi ana",
        "ok ana",
        "okay ana",
    )


class DoubleClapDetector:
    """Real-time DSP double-clap detector for 16 kHz mono int16 audio frames."""

    def __init__(self, min_ms=150, max_ms=900, sensitivity=0.55, cooldown_ms=2200, on_double_clap=None):
        self.min_ms = min_ms
        self.max_ms = max_ms
        self.sensitivity = sensitivity
        self.cooldown_ms = cooldown_ms
        self.on_double_clap = on_double_clap
        self.noise_floor = 180.0
        self.awaiting_second = False
        self.first_clap_ms = 0
        self.cooldown_until_ms = 0
        self.refractory_until_ms = 0
        self.active_frames = 0

    def update_settings(self, min_ms: int, max_ms: int, sensitivity: float):
        self.min_ms = max(80, min(500, int(min_ms)))
        self.max_ms = max(self.min_ms + 150, min(1800, int(max_ms)))
        self.sensitivity = max(0.1, min(1.0, float(sensitivity)))

    def reset(self):
        self.awaiting_second = False
        self.active_frames = 0

    def process_frame(self, samples: np.ndarray, now_ms: int | None = None) -> bool:
        if len(samples) < 64:
            return False
        if now_ms is None:
            now_ms = int(time.monotonic() * 1000)
        if now_ms < self.cooldown_until_ms:
            self.awaiting_second = False
            return False

        arr = samples.astype(np.float64)
        rms = float(np.sqrt(np.mean(arr * arr)))
        peak = float(np.max(np.abs(arr)))
        diff = np.diff(arr)
        hf_rms = float(np.sqrt(np.mean(diff * diff))) if len(diff) else 0.0
        high_ratio = hf_rms / rms if rms > 1e-6 else 0.0
        crest = peak / rms if rms > 1e-6 else 0.0

        min_peak = 3600.0 - (self.sensitivity * 1400.0)
        peak_snr_mult = 6.2 - (self.sensitivity * 2.2)
        req_peak = max(self.noise_floor * peak_snr_mult, min_peak)

        sharp = peak >= req_peak and high_ratio >= 0.38 and crest >= 1.85
        if not sharp:
            alpha = 0.04 if rms < self.noise_floor * 2.0 else 0.005
            self.noise_floor = (1.0 - alpha) * self.noise_floor + alpha * max(rms, 60.0)
            self.active_frames = 0
            if self.awaiting_second and (now_ms - self.first_clap_ms) > self.max_ms:
                self.awaiting_second = False
            return False

        self.active_frames += 1
        if self.active_frames > 9:
            self.awaiting_second = False
            return False

        if now_ms < self.refractory_until_ms:
            return False
        self.refractory_until_ms = now_ms + 110

        if not self.awaiting_second:
            self.awaiting_second = True
            self.first_clap_ms = now_ms
            return False

        delta = now_ms - self.first_clap_ms
        if self.min_ms <= delta <= self.max_ms:
            self.awaiting_second = False
            self.cooldown_until_ms = now_ms + self.cooldown_ms
            if self.on_double_clap:
                self.on_double_clap()
            return True
        if delta > self.max_ms:
            self.first_clap_ms = now_ms
        return False


def is_vosk_model_ready() -> bool:
    return (
        os.path.isdir(MODEL_DIR)
        and os.path.exists(os.path.join(MODEL_DIR, "conf", "model.conf"))
        and os.path.exists(os.path.join(MODEL_DIR, "am", "final.mdl"))
    )


def download_vosk_model(on_progress=None, on_done=None):
    def worker():
        ensure_data_dir()
        models_root = os.path.dirname(MODEL_DIR)
        os.makedirs(models_root, exist_ok=True)
        zip_path = os.path.join(DATA_DIR, "vosk-model-small-en-us-0.15.zip")
        try:
            def hook(block_num, block_size, total_size):
                if total_size > 0 and on_progress:
                    pct = min(80, int(block_num * block_size * 80 / total_size))
                    on_progress(pct, f"Downloading offline model ({pct}%)…")

            urllib.request.urlretrieve(MODEL_URL, zip_path, reporthook=hook)
            if on_progress:
                on_progress(85, "Extracting offline speech model…")
            if os.path.isdir(MODEL_DIR):
                shutil.rmtree(MODEL_DIR, ignore_errors=True)
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(models_root)
            os.remove(zip_path)
            ok = is_vosk_model_ready()
            if on_done:
                on_done(ok, "Offline Vosk model ready." if ok else "Model extraction incomplete.")
        except Exception as e:
            if os.path.exists(zip_path):
                os.remove(zip_path)
            if on_done:
                on_done(False, f"Model download failed: {e}")

    threading.Thread(target=worker, daemon=True).start()


def list_input_devices() -> list[tuple[int, str]]:
    try:
        devs = sd.query_devices()
        return [
            (idx, d["name"])
            for idx, d in enumerate(devs)
            if d.get("max_input_channels", 0) > 0
        ]
    except Exception:
        return []


def record_pcm(seconds: float = 3.0, device=None) -> np.ndarray:
    frames = int(16000 * seconds)
    audio = sd.rec(frames, samplerate=16000, channels=1, dtype="int16", device=device)
    sd.wait()
    return audio.reshape(-1)


class WindowsAudioEngine:
    """
    Shared 16 kHz sounddevice listener handling continuous offline 'Hey Ana' wake-word,
    Double-Clap activation, and single-shot offline command transcription via Vosk.
    """

    def __init__(
        self,
        cfg: dict,
        on_wake=None,
        on_double_clap=None,
        on_command_captured=None,
        on_partial=None,
        on_error=None,
        on_rms=None,
    ):
        self.cfg = cfg
        self.on_wake = on_wake
        self.on_double_clap = on_double_clap
        self.on_command_captured = on_command_captured
        self.on_partial = on_partial
        self.on_error = on_error
        self.on_rms = on_rms

        self._running = False
        self._capture_command = False
        self._capture_dictation = False
        self._dictation_chunks: list[np.ndarray] = []
        self._dictation_lock = threading.Lock()
        self._capture_finalized_text = ""
        self._muted = False
        self._mute_until = 0.0
        self._thread: threading.Thread | None = None
        self._model: Model | None = None
        self._last_wake_time = 0.0
        self._last_matched_partial = ""
        self.on_stt_status = None
        self.whisper = FasterWhisperAdapter(
            cfg.get("whisper_model", "tiny"),
            cfg.get("whisper_language", "auto"),
            beam_size=cfg.get("whisper_beam_size", 3),
            vad_filter=cfg.get("whisper_vad_enabled", True),
            device=cfg.get("whisper_device", "cpu"),
        )
        self.last_stt_status = "Vosk ready; Whisper loads on first use."

        self.clap_detector = DoubleClapDetector(
            min_ms=cfg.get("clap_interval_min_ms", 150),
            max_ms=cfg.get("clap_interval_max_ms", 900),
            sensitivity=cfg.get("clap_sensitivity", 0.55),
            on_double_clap=self._handle_double_clap,
        )

    def _handle_double_clap(self):
        if not self._is_muted() and not self._capture_dictation and self.on_double_clap:
            self.on_double_clap()

    def set_muted(self, muted: bool):
        self._muted = muted
        if not muted:
            self._mute_until = time.monotonic() + 0.4

    def _is_muted(self) -> bool:
        return self._muted or time.monotonic() < self._mute_until

    def start_command_capture(self):
        if self._capture_dictation:
            return
        self._capture_command = True

    def start_dictation_capture(self):
        """Enter dictation capture on the shared stream; suppresses wake-word & double-clap."""
        with self._dictation_lock:
            self._capture_command = False
            self._dictation_chunks = []
            self._capture_dictation = True

    def stop_dictation_capture(self) -> np.ndarray:
        """Exit dictation capture and return captured 16 kHz mono int16 PCM."""
        with self._dictation_lock:
            self._capture_dictation = False
            chunks = self._dictation_chunks
            self._dictation_chunks = []
        return np.concatenate(chunks) if chunks else np.array([], dtype=np.int16)

    def is_dictating(self) -> bool:
        return self._capture_dictation

    def refresh_config(self, cfg: dict):
        self.cfg = cfg
        self.whisper.configure(
            model_size=cfg.get("whisper_model", "tiny"),
            language=cfg.get("whisper_language", "auto"),
            beam_size=cfg.get("whisper_beam_size", 3),
            vad_filter=cfg.get("whisper_vad_enabled", True),
            device=cfg.get("whisper_device", "cpu"),
        )
        self.clap_detector.update_settings(
            cfg.get("clap_interval_min_ms", 150),
            cfg.get("clap_interval_max_ms", 900),
            cfg.get("clap_sensitivity", 0.55),
        )

    def is_running(self) -> bool:
        return self._running

    def start(self):
        if self._running:
            return
        if not self.cfg.get("hey_ana_enabled") and not self.cfg.get("double_clap_enabled"):
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        self._capture_command = False

    def _loop(self):
        wake_rec = None
        cmd_rec = None
        retries = 0
        while self._running:
            try:
                if is_vosk_model_ready():
                    if self._model is None:
                        self._model = Model(MODEL_DIR)
                    if wake_rec is None and self.cfg.get("hey_ana_enabled"):
                        wake_rec = KaldiRecognizer(self._model, 16000.0, WAKE_GRAMMAR_JSON)
                    if cmd_rec is None:
                        cmd_rec = KaldiRecognizer(self._model, 16000.0)

                capture_start = 0.0
                last_speech_change = 0.0
                speech_started = False
                last_partial = ""
                pcm_chunks = []

                with sd.InputStream(
                    samplerate=16000,
                    channels=1,
                    dtype="int16",
                    blocksize=320,
                    device=self.cfg.get("mic_device_index"),
                ) as stream:
                    retries = 0
                    while self._running:
                        data, _ = stream.read(320)
                        samples = data.reshape(-1)
                        if self.on_rms:
                            rms_val = float(np.sqrt(np.mean(samples.astype(np.float64) ** 2))) / 5500.0
                            self.on_rms(min(1.0, rms_val))
                        if self._is_muted():
                            self.clap_detector.reset()
                            continue

                        if self._capture_dictation:
                            with self._dictation_lock:
                                if self._capture_dictation:
                                    self._dictation_chunks.append(samples.copy())
                            continue

                        if self.cfg.get("double_clap_enabled") and not self._capture_command:
                            self.clap_detector.process_frame(samples)

                        # Soft AGC boost for quiet laptop microphones before Vosk decoding
                        rms_raw = float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))
                        if 100.0 <= rms_raw <= 1800.0:
                            gain = min(5.0, 2400.0 / rms_raw)
                            boosted = np.clip(samples.astype(np.float64) * gain, -32767, 32767).astype(np.int16)
                            raw_bytes = boosted.tobytes()
                        else:
                            raw_bytes = samples.tobytes()
                        now = time.monotonic()

                        if self._capture_command:
                            if capture_start == 0.0:
                                capture_start = now
                                last_speech_change = now
                                speech_started = False
                                last_partial = ""
                                pcm_chunks = []
                                if cmd_rec is not None:
                                    cmd_rec.Reset()
                                self._capture_finalized_text = ""
                            pcm_chunks.append(samples.copy())

                            if cmd_rec is not None:
                                if cmd_rec.AcceptWaveform(raw_bytes):
                                    segment = json.loads(cmd_rec.Result()).get("text", "").strip()
                                    if segment:
                                        previous = getattr(self, "_capture_finalized_text", "")
                                        self._capture_finalized_text = " ".join(filter(None, (previous, segment)))
                                        speech_started = True
                                        last_speech_change = now
                                    last_partial = ""
                                else:
                                    partial = json.loads(cmd_rec.PartialResult()).get("partial", "").strip()
                                    if partial and partial != last_partial:
                                        last_partial = partial
                                        speech_started = True
                                        last_speech_change = now
                                        if self.on_partial:
                                            self.on_partial(partial)

                            if rms_raw >= self.cfg.get("capture_voice_threshold", 250):
                                speech_started = True
                                last_speech_change = now
                            silence_ms = self.cfg.get("capture_silence_ms", 1000)
                            max_seconds = self.cfg.get("capture_max_seconds", 15.0)
                            has_text = bool(last_partial or getattr(self, "_capture_finalized_text", ""))
                            if (now - capture_start) > max_seconds or (
                                (has_text or (cmd_rec is None and speech_started))
                                and (now - last_speech_change) * 1000 >= silence_ms
                            ):
                                final_text = ""
                                if cmd_rec is not None:
                                    final_text = json.loads(cmd_rec.FinalResult()).get("text", "").strip() or last_partial
                                    final_text = " ".join(filter(None, (getattr(self, "_capture_finalized_text", ""), final_text)))
                                self._capture_finalized_text = ""
                                self._finish_capture(final_text, pcm_chunks)
                                capture_start = 0.0
                        elif self.cfg.get("hey_ana_enabled") and wake_rec is not None:
                            is_final = wake_rec.AcceptWaveform(raw_bytes)
                            if is_final:
                                self._last_matched_partial = ""
                                cand = json.loads(wake_rec.Result()).get("text", "").strip()
                                partial_hits = 2 if (cand and is_wake_phrase(cand)) else 0
                            else:
                                cand = json.loads(wake_rec.PartialResult()).get("partial", "").strip()
                                if cand and is_wake_phrase(cand) and rms_raw >= 180.0:
                                    partial_hits = getattr(self, "_partial_wake_hits", 0) + 1
                                else:
                                    partial_hits = 0
                            self._partial_wake_hits = partial_hits

                            if partial_hits >= 2:
                                cooldown_s = self.cfg.get("wake_cooldown_ms", 2500) / 1000.0
                                not_dup = is_final or cand != self._last_matched_partial
                                if (now - self._last_wake_time) >= cooldown_s and not_dup:
                                    self._last_wake_time = now
                                    self._last_matched_partial = cand
                                    self._partial_wake_hits = 0
                                    wake_rec.Reset()
                                    if self.on_wake:
                                        self.on_wake()
                break
            except Exception as e:
                retries += 1
                if retries <= 8 and self._running:
                    time.sleep(2.5)
                    continue
                if self.on_error:
                    self.on_error(f"Audio listener error: {e}")
                break
        self._running = False

    def preload_whisper_async(self):
        """Warm up cached Faster-Whisper model in background so first command has no lag."""
        engine = (self.cfg.get("stt_engine", "whisper") or "whisper").lower()
        if engine in ("whisper", "auto") and self.whisper.is_model_cached():
            threading.Thread(target=self.whisper._ensure_loaded, daemon=True).start()

    @staticmethod
    def _normalize_for_stt(pcm: np.ndarray) -> np.ndarray:
        if pcm is None or len(pcm) == 0:
            return pcm
        arr = pcm.astype(np.float64)
        rms = float(np.sqrt(np.mean(arr * arr)))
        if 80.0 <= rms < 1600.0:
            gain = min(5.0, 2200.0 / rms)
            return np.clip(arr * gain, -32767, 32767).astype(np.int16)
        return pcm

    def transcribe_pcm(
        self,
        pcm: np.ndarray,
        fallback_text: str = "",
        initial_prompt: str | None = None,
        on_status=None,
    ) -> dict:
        """Transcribe 16 kHz mono int16 PCM using Faster-Whisper with Vosk fallback."""
        engine = (self.cfg.get("stt_engine", "whisper") or "whisper").lower()
        min_s = float(self.cfg.get("capture_min_seconds", 0.35))
        min_samples = int(16000 * max(0.1, min_s))
        pcm_norm = self._normalize_for_stt(pcm)

        if pcm_norm is not None and len(pcm_norm) >= min_samples and engine in ("whisper", "auto"):
            res = self.whisper.speech_to_text(
                pcm_norm,
                16000,
                min_duration_s=min_s,
                initial_prompt=initial_prompt,
                on_status=on_status or self.on_stt_status,
            )
            if res.get("ok") and res.get("text"):
                lang = res.get("language") or "auto"
                conf = res.get("confidence", 0.0)
                status = f"Faster-Whisper ({lang}, {conf:.0%} confidence)"
                self.last_stt_status = status
                return {
                    "ok": True,
                    "text": res["text"],
                    "engine": "whisper",
                    "language": lang,
                    "confidence": conf,
                    "status": status,
                }
            reason = res.get("error") or "No speech recognized"
            vosk_text = fallback_text or self._transcribe_with_vosk(pcm)
            status = f"Vosk fallback used (Whisper: {reason})"
            self.last_stt_status = status
            return {
                "ok": bool(vosk_text),
                "text": vosk_text,
                "engine": "vosk",
                "language": "en",
                "confidence": 0.0,
                "status": status,
            }

        vosk_text = fallback_text or self._transcribe_with_vosk(pcm)
        status = "Vosk (configured engine or audio too short)"
        self.last_stt_status = status
        return {
            "ok": bool(vosk_text),
            "text": vosk_text,
            "engine": "vosk",
            "language": "en",
            "confidence": 0.0,
            "status": status,
        }

    def _transcribe_with_vosk(self, pcm: np.ndarray) -> str:
        if pcm is None or len(pcm) == 0 or not is_vosk_model_ready():
            return ""
        try:
            if self._model is None:
                self._model = Model(MODEL_DIR)
            rec = KaldiRecognizer(self._model, 16000.0)
            rec.AcceptWaveform(pcm.tobytes())
            return json.loads(rec.FinalResult()).get("text", "").strip()
        except Exception:
            return ""

    def _finish_capture(self, text: str, chunks: list[np.ndarray]):
        self._capture_command = False
        pcm = np.concatenate(chunks) if chunks else np.array([], dtype=np.int16)
        result = self.transcribe_pcm(pcm, fallback_text=text)
        if self.on_command_captured:
            self.on_command_captured(result["text"], pcm)

    def listen_single_shot_offline(self, timeout_s: float = 6.0) -> tuple[str, np.ndarray]:
        engine = (self.cfg.get("stt_engine", "whisper") or "whisper").lower()
        vosk_ready = is_vosk_model_ready()
        if not vosk_ready and engine == "vosk":
            raise RuntimeError("Offline Vosk model is not installed.")

        rec = None
        if vosk_ready:
            if self._model is None:
                self._model = Model(MODEL_DIR)
            rec = KaldiRecognizer(self._model, 16000.0)

        chunks = []
        start = time.monotonic()
        last_partial = ""
        last_change = start
        speech_started = False
        silence_s = max(0.4, float(self.cfg.get("capture_silence_ms", 1000)) / 1000.0)
        voice_thresh = float(self.cfg.get("capture_voice_threshold", 250))

        finalized_parts = []
        with sd.InputStream(
            samplerate=16000,
            channels=1,
            dtype="int16",
            blocksize=400,
            device=self.cfg.get("mic_device_index"),
        ) as stream:
            while (time.monotonic() - start) < timeout_s:
                data, _ = stream.read(400)
                samples = data.reshape(-1)
                rms_raw = float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))
                if self.on_rms:
                    self.on_rms(min(1.0, rms_raw / 5500.0))
                chunks.append(samples.copy())
                if rms_raw >= voice_thresh:
                    speech_started = True
                    last_change = time.monotonic()

                if rec is not None:
                    if 100.0 <= rms_raw <= 1800.0:
                        gain = min(5.0, 2400.0 / rms_raw)
                        raw_bytes = np.clip(samples.astype(np.float64) * gain, -32767, 32767).astype(np.int16).tobytes()
                    else:
                        raw_bytes = samples.tobytes()
                    if rec.AcceptWaveform(raw_bytes):
                        text = json.loads(rec.Result()).get("text", "").strip()
                        if text:
                            finalized_parts.append(text)
                            speech_started = True
                            last_change = time.monotonic()
                        last_partial = ""
                    else:
                        p = json.loads(rec.PartialResult()).get("partial", "").strip()
                        if p and p != last_partial:
                            last_partial = p
                            speech_started = True
                            last_change = time.monotonic()
                            if self.on_partial:
                                self.on_partial(" ".join(finalized_parts + [p]))
                    if (finalized_parts or last_partial) and (time.monotonic() - last_change) > silence_s:
                        break
                elif speech_started and (time.monotonic() - last_change) > silence_s:
                    break

        vosk_text = ""
        if rec is not None:
            tail = json.loads(rec.FinalResult()).get("text", "").strip() or last_partial
            vosk_text = " ".join(filter(None, (*finalized_parts, tail)))
        pcm = np.concatenate(chunks) if chunks else np.array([], dtype=np.int16)
        res = self.transcribe_pcm(pcm, fallback_text=vosk_text)
        return res["text"], pcm
