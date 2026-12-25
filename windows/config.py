import json
import os
import secrets

DATA_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "AnaAssistant",
)
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
MODEL_DIR = os.path.join(DATA_DIR, "models", "vosk-model-small-en-us-0.15")
MODEL_URL = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
INTENT_MODEL_PATH = os.path.join(DATA_DIR, "intent_model.json")
VOICE_PROFILE_PATH = os.path.join(DATA_DIR, "voice_profile.json")
REMINDERS_PATH = os.path.join(DATA_DIR, "reminders.json")

DEFAULT_CONFIG = {
    "hey_ana_enabled": False,
    "double_clap_enabled": False,
    "clap_interval_min_ms": 150,
    "clap_interval_max_ms": 900,
    "clap_sensitivity": 0.55,
    "wake_cooldown_ms": 2500,
    "capture_silence_ms": 1000,
    "capture_min_seconds": 0.35,
    "capture_max_seconds": 15.0,
    "capture_voice_threshold": 250,
    "voice_verify_enabled": False,
    "voice_verify_threshold": 0.72,
    "mic_device_index": None,
    "stt_engine": "whisper",
    "whisper_model": "tiny",
    "whisper_language": "auto",
    "whisper_beam_size": 3,
    "whisper_vad_enabled": True,
    "whisper_device": "cpu",
    "dictation_enabled": True,
    "dictation_mode": "toggle",
    "dictation_hotkey_toggle": "ctrl+shift+d",
    "dictation_hotkey_hold": "ctrl+alt+space",
    "dictation_cleanup_mode": "clean",
    "dictation_spoken_punctuation": True,
    "dictation_remove_fillers": False,
    "dictation_insert_method": "clipboard",
    "dictation_preserve_clipboard": True,
    "dictation_abort_on_focus_change": True,
    "dictation_ai_refine": False,
    "ollama_enabled": False,
    "ollama_model": "llama3.2:latest",
    "piper_enabled": True,
    "lan_sync_enabled": False,
    "lan_sync_port": 48251,
    "lan_pairing_token": "",
}


def ensure_data_dir():
    os.makedirs(DATA_DIR, exist_ok=True)


def load_config() -> dict:
    ensure_data_dir()
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg.update(data)
        except Exception:
            pass
    if not cfg.get("lan_pairing_token"):
        cfg["lan_pairing_token"] = f"{secrets.randbelow(900000) + 100000}"
        save_config(cfg)
    return cfg


def save_config(cfg: dict):
    ensure_data_dir()
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
