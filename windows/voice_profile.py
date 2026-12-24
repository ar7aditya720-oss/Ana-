import json
import math
import os
import threading
import numpy as np
from config import VOICE_PROFILE_PATH, ensure_data_dir


class VoiceProfileManager:
    """
    Local 52-D MFCC+Delta speaker embedding verification using NumPy.
    Stores only mathematical embeddings in app-private storage (never raw audio).
    """

    def __init__(self, profile_path: str = VOICE_PROFILE_PATH):
        self.profile_path = profile_path
        self._lock = threading.Lock()
        self.samples: list[np.ndarray] = []
        self.centroid: np.ndarray | None = None
        self._mel_bank = self._build_mel_filterbank(512, 16000, 26)
        self._load()

    def is_enrolled(self) -> bool:
        with self._lock:
            return self.centroid is not None and len(self.samples) > 0

    def sample_count(self) -> int:
        with self._lock:
            return len(self.samples)

    def clear(self):
        with self._lock:
            self.samples.clear()
            self.centroid = None
            if os.path.exists(self.profile_path):
                os.remove(self.profile_path)

    def add_sample(self, pcm_int16: np.ndarray) -> tuple[bool, int]:
        emb, voiced = self.extract_embedding(pcm_int16)
        if emb is None:
            return False, voiced
        with self._lock:
            self.samples.append(emb)
            self._recompute_centroid()
            self._save()
        return True, voiced

    def verify(self, pcm_int16: np.ndarray, threshold: float = 0.72) -> tuple[bool, float, int, str]:
        with self._lock:
            if self.centroid is None or not self.samples:
                return False, 0.0, 0, "No enrolled voice profile."
            centroid = self.centroid
            samples = list(self.samples)

        emb, voiced = self.extract_embedding(pcm_int16)
        if emb is None:
            return False, 0.0, voiced, f"Speech sample too short ({voiced} frames)."

        c_sim = float(np.dot(emb, centroid))
        best_sim = max(float(np.dot(emb, s)) for s in samples)
        score = 0.65 * c_sim + 0.35 * best_sim
        accepted = score >= threshold
        pct = int(score * 100)
        msg = (
            f"Voice verified ({pct}%)"
            if accepted
            else f"Voice confidence too low ({pct}%). Please retry."
        )
        return accepted, score, voiced, msg

    def extract_embedding(self, pcm_int16: np.ndarray) -> tuple[np.ndarray | None, int]:
        if pcm_int16 is None or len(pcm_int16) < 1600:
            return None, 0

        arr = pcm_int16.astype(np.float64)
        max_abs = float(np.max(np.abs(arr)))
        scale = 1.0 / max_abs if max_abs > 500.0 else 1.0 / 32768.0
        arr = arr * scale
        pre = np.empty_like(arr)
        pre[0] = arr[0]
        pre[1:] = arr[1:] - 0.97 * arr[:-1]

        frame_len = 400
        hop = 160
        fft_size = 512
        num_cep = 13
        hamming = np.hamming(frame_len)

        energies = []
        mfccs = []
        dct_idx = np.arange(1, num_cep + 1)[:, None]
        mel_idx = (np.arange(26)[None, :] + 0.5) * (math.pi / 26.0)
        dct_mat = np.cos(dct_idx * mel_idx)

        for start in range(0, len(pre) - frame_len + 1, hop):
            frame = pre[start : start + frame_len] * hamming
            energies.append(float(np.mean(frame * frame)))
            spec = np.fft.rfft(frame, n=fft_size)
            power = (np.abs(spec) ** 2) / fft_size
            mel_e = np.log(np.maximum(self._mel_bank @ power, 1e-10))
            mfccs.append(dct_mat @ mel_e)

        if not energies or max_abs < 350.0:
            return None, 0

        e_arr = np.array(energies)
        noise_floor = float(np.percentile(e_arr, 15))
        peak_e = float(np.max(e_arr))
        if noise_floor > peak_e * 0.40:
            vad_thresh = peak_e * 0.08
        else:
            vad_thresh = max(noise_floor * 2.8, peak_e * 0.03)
        voiced_idx = np.where(e_arr >= vad_thresh)[0]
        if len(voiced_idx) < 28:
            return None, int(len(voiced_idx))

        voiced = np.array([mfccs[i] for i in voiced_idx])

        deltas = np.zeros_like(voiced)
        deltas[1:-1] = np.abs(0.5 * (voiced[2:] - voiced[:-2]))
        deltas[0] = np.abs(0.5 * (voiced[1] - voiced[0]))
        deltas[-1] = np.abs(0.5 * (voiced[-1] - voiced[-2]))

        feats = np.hstack([voiced, deltas])
        emb = np.concatenate([np.mean(feats, axis=0), np.std(feats, axis=0)])
        norm = float(np.linalg.norm(emb))
        if norm > 1e-12:
            emb /= norm
        return emb, int(len(voiced_idx))

    @staticmethod
    def _build_mel_filterbank(fft_size: int, sr: int, n_filters: int) -> np.ndarray:
        def hz_to_mel(hz):
            return 2595.0 * math.log10(1.0 + hz / 700.0)

        def mel_to_hz(mel):
            return 700.0 * (10.0 ** (mel / 2595.0) - 1.0)

        low_m = hz_to_mel(80.0)
        high_m = hz_to_mel(sr / 2.0 - 400.0)
        mels = np.linspace(low_m, high_m, n_filters + 2)
        bins = np.floor((fft_size + 1) * np.array([mel_to_hz(m) for m in mels]) / sr).astype(int)
        bins = np.clip(bins, 0, fft_size // 2)
        bank = np.zeros((n_filters, fft_size // 2 + 1), dtype=np.float64)
        for m in range(n_filters):
            l, c, r = bins[m], bins[m + 1], bins[m + 2]
            if c > l:
                bank[m, l:c] = (np.arange(l, c) - l) / (c - l)
            if r > c:
                bank[m, c : r + 1] = (r - np.arange(c, r + 1)) / (r - c)
        return bank

    def _recompute_centroid(self):
        c = np.sum(self.samples, axis=0)
        n = float(np.linalg.norm(c))
        if n > 1e-12:
            c /= n
        self.centroid = c

    def _save(self):
        try:
            ensure_data_dir()
            with open(self.profile_path, "w", encoding="utf-8") as f:
                json.dump({"samples": [s.tolist() for s in self.samples]}, f)
        except Exception:
            pass

    def _load(self):
        if not os.path.exists(self.profile_path):
            return
        try:
            with open(self.profile_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.samples = [np.array(s, dtype=np.float64) for s in data.get("samples", [])]
            if self.samples:
                self._recompute_centroid()
        except Exception:
            self.samples = []
            self.centroid = None
