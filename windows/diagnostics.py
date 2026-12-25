"""System & capability diagnostics for ANA.

Distinguishes required components from optional components without logging
private transcripts or exposing sensitive configuration values.
"""

import importlib
import os
import sys

from audio_engine import is_vosk_model_ready, list_input_devices
from config import CONFIG_PATH, DATA_DIR
from lan_sync import get_all_lan_ips


REQUIRED_PACKAGES = (
    ("numpy", "numpy"),
    ("sounddevice", "sounddevice"),
    ("vosk", "vosk"),
    ("keyboard", "keyboard"),
    ("pystray", "pystray"),
    ("PIL", "Pillow"),
    ("psutil", "psutil"),
    ("requests", "requests"),
)

OPTIONAL_PACKAGES = (
    ("faster_whisper", "faster-whisper (local Whisper STT)"),
    ("pyttsx3", "pyttsx3 (fallback TTS)"),
)


def _check_import(module_name: str) -> tuple[bool, str]:
    try:
        importlib.import_module(module_name)
        return True, "installed"
    except Exception as exc:
        return False, str(exc)


def run_diagnostics(cfg: dict, whisper_adapter=None, local_brain=None, piper_tts=None) -> dict:
    """Return structured diagnostics separating required vs optional capabilities."""
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_supported = sys.version_info[:2] in ((3, 11), (3, 12))

    req_deps = {}
    for mod, label in REQUIRED_PACKAGES:
        ok, detail = _check_import(mod)
        req_deps[label] = {"ok": ok, "detail": detail}

    opt_deps = {}
    for mod, label in OPTIONAL_PACKAGES:
        ok, detail = _check_import(mod)
        opt_deps[label] = {"ok": ok, "detail": detail}

    mics = list_input_devices()
    vosk_ready = is_vosk_model_ready()
    whisper_status = whisper_adapter.get_status() if whisper_adapter else {"cached": False, "loaded": False}

    if local_brain and cfg.get("ollama_enabled", False):
        ollama_status = local_brain.test_connection()
    elif local_brain:
        ollama_status = {"reachable": False, "available": False, "error": "Disabled in settings"}
    else:
        ollama_status = {"reachable": False, "available": False, "error": "Not configured"}

    piper_ready = piper_tts.is_available() if piper_tts else False

    available_features = ["Core offline command routing", "Typed commands (Ctrl+Shift+T)"]
    unavailable_features = []

    if mics:
        available_features.append(f"Microphone input ({len(mics)} device(s))")
    else:
        unavailable_features.append("Microphone input (no input device detected)")

    if whisper_status.get("loaded") or opt_deps["faster-whisper (local Whisper STT)"]["ok"]:
        available_features.append("Faster-Whisper local STT")
    else:
        unavailable_features.append("Faster-Whisper local STT (package missing)")

    if vosk_ready:
        available_features.append("Vosk offline wake-word & fallback STT")
    else:
        unavailable_features.append("Vosk offline model (download in Settings)")

    if ollama_status.get("available"):
        available_features.append(f"Optional Ollama AI ({ollama_status.get('selected_model')})")
    else:
        unavailable_features.append(f"Optional Ollama AI ({ollama_status.get('error', 'unavailable')})")

    return {
        "python": {
            "version": py_ver,
            "supported_target": py_supported,
            "executable": sys.executable,
        },
        "required": {
            "dependencies": req_deps,
            "data_dir_exists": os.path.isdir(DATA_DIR),
            "config_exists": os.path.exists(CONFIG_PATH),
            "microphones": [{"index": idx, "name": name} for idx, name in mics],
            "selected_mic_index": cfg.get("mic_device_index"),
        },
        "optional": {
            "dependencies": opt_deps,
            "vosk_model_ready": vosk_ready,
            "whisper": whisper_status,
            "ollama": ollama_status,
            "piper_tts_ready": piper_ready,
            "lan_sync": {
                "enabled": bool(cfg.get("lan_sync_enabled", False)),
                "port": int(cfg.get("lan_sync_port", 48251)),
                "ips": get_all_lan_ips(),
            },
        },
        "available_features": available_features,
        "unavailable_features": unavailable_features,
    }


def format_diagnostics_report(diag: dict) -> str:
    """Format diagnostics dict into a human-readable summary."""
    lines = [
        f"Python: {diag['python']['version']} (Target 3.11/3.12: {'Yes' if diag['python']['supported_target'] else 'No'})",
        f"Data dir: {'OK' if diag['required']['data_dir_exists'] else 'Missing'} | Config: {'OK' if diag['required']['config_exists'] else 'Default'}",
        f"Microphones: {len(diag['required']['microphones'])} detected",
        f"Vosk offline model: {'Ready' if diag['optional']['vosk_model_ready'] else 'Not downloaded'}",
        f"Whisper ({diag['optional']['whisper'].get('model_size', 'tiny')}): "
        f"{'Loaded' if diag['optional']['whisper'].get('loaded') else ('Cached' if diag['optional']['whisper'].get('cached') else 'Downloads on first use')}",
        f"Ollama (optional): {diag['optional']['ollama'].get('error') or 'Connected'}",
        f"Piper TTS (optional): {'Ready' if diag['optional']['piper_tts_ready'] else 'Fallback to Windows SAPI'}",
        "",
        "Available:",
        *[f"  + {item}" for item in diag["available_features"]],
        "Unavailable / Optional:",
        *[f"  - {item}" for item in diag["unavailable_features"]],
    ]
    return "\n".join(lines)
