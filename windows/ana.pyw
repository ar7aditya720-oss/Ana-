import math
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, simpledialog, ttk
import keyboard
import pystray
from PIL import Image, ImageDraw

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from audio_engine import (
    WindowsAudioEngine,
    download_vosk_model,
    is_vosk_model_ready,
    list_input_devices,
    record_pcm,
)
from commands_win import WindowsCommandRouter, get_active_window_hwnd
from config import DATA_DIR, ensure_data_dir, load_config, save_config
from diagnostics import format_diagnostics_report, run_diagnostics
from dictation import DictationController
from intent_learner import AdaptiveIntentLearner
from lan_sync import LanSyncServer, get_all_lan_ips
from local_brain import OllamaLocalBrain
from memory_store import MemoryStore
from pc_index import PcResourceIndex
from tts_piper import PiperTtsAdapter
from vocabulary import VocabularyManager
from voice_profile import VoiceProfileManager

TRANSPARENT_KEY = "#010101"

STATE_THEME = {
    "SLEEPING": ("#38BDF8", "#6366F1"),
    "CUE_DETECTED": ("#818CF8", "#38BDF8"),
    "VERIFYING": ("#FBBF24", "#38BDF8"),
    "REJECTED": ("#F43F5E", "#E11D48"),
    "ACTIVE": ("#22D3EE", "#3B82F6"),
    "EXECUTING": ("#34D399", "#10B981"),
}

cfg = load_config()
learner = AdaptiveIntentLearner()
pc_index = PcResourceIndex()
voice_profile = VoiceProfileManager()
memory_store = MemoryStore()
vocabulary = VocabularyManager()
local_brain = OllamaLocalBrain(model=cfg.get("ollama_model", "llama3.2:latest"))
piper_tts = PiperTtsAdapter()
audio_engine: WindowsAudioEngine | None = None
dictation_ctrl: DictationController | None = None
router: WindowsCommandRouter | None = None
lan_server: LanSyncServer | None = None
tray_icon = None
hotkey_status_msg = ""

root: tk.Tk | None = None
orb_canvas: tk.Canvas | None = None
caption_label: tk.Label | None = None
dictation_win: tk.Toplevel | None = None
dictation_state_lbl: tk.Label | None = None
dictation_meta_lbl: tk.Label | None = None
dictation_preview_lbl: tk.Label | None = None
dictation_btn: tk.Button | None = None
orb_visible = False
current_state = "SLEEPING"
live_rms = 0.0
phase = 0.0
last_foreground_hwnd = 0
active_session_until = 0.0
auto_hide_after_id = None
single_shot_active = False
tts_enabled = True

_tts_queue: queue.Queue = queue.Queue()
_tts_started = False
_instance_mutex = None
_active_sp_voice = None
command_dialog = None


def stop_speaking():
    try:
        while not _tts_queue.empty():
            _tts_queue.get_nowait()
    except Exception:
        pass
    piper_tts.stop()
    if _active_sp_voice is not None:
        try:
            _active_sp_voice.Speak("", 2)  # SVSFPurgeBeforeSpeak
        except Exception:
            pass


def _tts_worker():
    global _active_sp_voice
    sp_voice = None
    try:
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        sp_voice = win32com.client.Dispatch("SAPI.SpVoice")
        sp_voice.Rate = 1
        _active_sp_voice = sp_voice
    except Exception:
        sp_voice = None

    while True:
        item = _tts_queue.get()
        if item is None:
            break
        text, on_done = item
        if not tts_enabled:
            if on_done:
                try:
                    on_done()
                except Exception:
                    pass
            continue
        if audio_engine:
            audio_engine.set_muted(True)
        try:
            spoke_piper = False
            if cfg.get("piper_enabled", True) and piper_tts.is_available():
                spoke_piper = piper_tts.speak(text)
            if not spoke_piper:
                if sp_voice is not None:
                    sp_voice.Speak(text)
                else:
                    safe = text.replace("'", "''")
                    ps = (
                        "Add-Type -AssemblyName System.Speech; "
                        "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
                        f"$s.Speak('{safe}')"
                    )
                    subprocess.run(
                        ["powershell", "-NoProfile", "-Command", ps],
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
        except Exception:
            pass
        finally:
            if audio_engine:
                audio_engine.set_muted(False)
            if on_done:
                try:
                    on_done()
                except Exception:
                    pass


def ensure_tts_worker():
    global _tts_started
    if not _tts_started:
        _tts_started = True
        threading.Thread(target=_tts_worker, daemon=True).start()


def say(text: str, on_done=None):
    ensure_tts_worker()
    _tts_queue.put((text, on_done))


def set_orb_state(state: str, caption: str | None = None):
    global current_state
    current_state = state
    if root and caption_label and caption is not None:
        root.after(0, lambda: caption_label.config(text=caption))


def capture_foreground_hwnd():
    global last_foreground_hwnd
    hwnd = get_active_window_hwnd()
    if root:
        try:
            my_hwnd = int(root.winfo_id())
            parent_hwnd = int(root.wm_frame(), 16) if root.wm_frame() else 0
            if hwnd and hwnd not in (my_hwnd, parent_hwnd):
                last_foreground_hwnd = hwnd
        except Exception:
            if hwnd:
                last_foreground_hwnd = hwnd
    elif hwnd:
        last_foreground_hwnd = hwnd


def show_orb(auto_hide_ms: int = 0):
    def _show():
        global orb_visible, auto_hide_after_id
        if not root:
            return
        if auto_hide_after_id:
            try:
                root.after_cancel(auto_hide_after_id)
            except Exception:
                pass
            auto_hide_after_id = None
        root.deiconify()
        root.lift()
        root.attributes("-topmost", True)
        orb_visible = True
        if auto_hide_ms > 0:
            auto_hide_after_id = root.after(auto_hide_ms, hide_orb)

    if root:
        root.after(0, _show)


def get_live_target_hwnd() -> int:
    hwnd = get_active_window_hwnd()
    if root and hwnd:
        try:
            my_hwnd = int(root.winfo_id())
            parent_hwnd = int(root.wm_frame(), 16) if root.wm_frame() else 0
            if hwnd not in (my_hwnd, parent_hwnd):
                return hwnd
        except Exception:
            return hwnd
    return last_foreground_hwnd


def hide_orb():
    def _hide():
        global orb_visible, auto_hide_after_id, active_session_until
        active_session_until = 0.0
        if auto_hide_after_id and root:
            try:
                root.after_cancel(auto_hide_after_id)
            except Exception:
                pass
            auto_hide_after_id = None
        if root:
            root.withdraw()
        orb_visible = False

    if root:
        root.after(0, _hide)


def schedule_auto_hide(ms: int = 2400):
    def _sched():
        global auto_hide_after_id
        if not root:
            return
        if auto_hide_after_id:
            try:
                root.after_cancel(auto_hide_after_id)
            except Exception:
                pass
        auto_hide_after_id = root.after(ms, hide_orb)

    if root:
        root.after(0, _sched)


def _continue_or_idle():
    global active_session_until
    if router and router.pending_confirmation is not None and audio_engine and audio_engine.is_running():
        active_session_until = time.monotonic() + 20.0
        set_orb_state("ACTIVE", "Confirm (yes/no)...")
        audio_engine.start_command_capture()
    else:
        active_session_until = 0.0
        schedule_auto_hide(4000)


def handle_command(text: str, pcm=None) -> dict:
    global active_session_until
    if pcm is not None and cfg.get("voice_verify_enabled") and voice_profile.is_enrolled():
        set_orb_state("VERIFYING", "Verifying voice...")
        ok, _, _, msg = voice_profile.verify(pcm, cfg.get("voice_verify_threshold", 0.72))
        if not ok:
            set_orb_state("REJECTED", msg)
            active_session_until = 0.0
            say(msg, _continue_or_idle)
            return {"ok": False, "reply": msg}

    set_orb_state("EXECUTING", text)
    res = router.execute(text)
    reply = res["reply"]
    if res.get("quit_self"):
        return res
    if res.get("hide"):
        hide_orb()
        return res

    set_orb_state("EXECUTING" if res["ok"] else "ACTIVE", reply)
    say(reply, _continue_or_idle)
    return res


def listen_once():
    global single_shot_active, active_session_until
    stop_speaking()
    if single_shot_active:
        return
    if dictation_ctrl and dictation_ctrl.is_listening():
        return
    capture_foreground_hwnd()

    # Fast path: reuse already-open shared microphone stream (zero startup delay)
    if audio_engine and audio_engine.is_running():
        active_session_until = time.monotonic() + 20.0
        show_orb(auto_hide_ms=20000)
        set_orb_state("ACTIVE", "Listening...")
        audio_engine.start_command_capture()
        return

    single_shot_active = True
    show_orb()
    set_orb_state("ACTIVE", "Listening...")

    def worker():
        global single_shot_active
        try:
            engine = (cfg.get("stt_engine", "whisper") or "whisper").lower()
            if is_vosk_model_ready() or engine in ("whisper", "auto"):
                phrase, pcm = audio_engine.listen_single_shot_offline(timeout_s=7.0)
                if phrase:
                    handle_command(phrase, pcm)
                else:
                    set_orb_state("SLEEPING", "Say it again.")
                    schedule_auto_hide(4000)
            else:
                set_orb_state("VERIFYING", "Download speech model in Tray → Settings")
                schedule_auto_hide(5000)
        except Exception as e:
            set_orb_state("REJECTED", f"Mic error: {e}")
            schedule_auto_hide(5000)
        finally:
            single_shot_active = False

    threading.Thread(target=worker, daemon=True).start()


def on_wake_detected():
    global active_session_until
    # Guard against overlapping wake/clap triggers only during an active turn
    if time.monotonic() < active_session_until:
        return
    if dictation_ctrl and dictation_ctrl.is_listening():
        return
    stop_speaking()
    capture_foreground_hwnd()
    active_session_until = time.monotonic() + 20.0
    show_orb(auto_hide_ms=20000)
    set_orb_state("ACTIVE", "Listening...")
    if audio_engine and audio_engine.is_running():
        audio_engine.start_command_capture()
    else:
        schedule_auto_hide(4000)


def on_bg_command_captured(text: str, pcm):
    global active_session_until
    if not text:
        active_session_until = 0.0
        set_orb_state("SLEEPING", "Say it again.")
        schedule_auto_hide(3500)
        return
    handle_command(text, pcm)


def sync_background_services():
    save_config(cfg)
    if audio_engine:
        audio_engine.refresh_config(cfg)
        audio_engine.stop()
        if cfg.get("hey_ana_enabled") or cfg.get("double_clap_enabled"):
            if cfg.get("hey_ana_enabled") and not is_vosk_model_ready():
                cfg["hey_ana_enabled"] = False
                save_config(cfg)
            else:
                audio_engine.start()
        audio_engine.preload_whisper_async()
    if lan_server:
        lan_server.stop()
        if cfg.get("lan_sync_enabled"):
            lan_server.start()


def open_type_dialog():
    global command_dialog
    if command_dialog is not None:
        try:
            if command_dialog.winfo_exists():
                command_dialog.deiconify()
                command_dialog.lift()
                command_dialog.focus_force()
                return
        except Exception:
            command_dialog = None
    capture_foreground_hwnd()
    win = tk.Toplevel(root)
    command_dialog = win
    win.title("Hey — Command")
    win.geometry("380x110")
    win.configure(bg="#07080B")
    win.attributes("-topmost", True)
    win.transient(root)
    win.update_idletasks()
    x = max(0, (win.winfo_screenwidth() - win.winfo_width()) // 2)
    y = max(0, (win.winfo_screenheight() - win.winfo_height()) // 2)
    win.geometry(f"+{x}+{y}")

    tk.Label(win, text="Type a command for Hey:", bg="#07080B", fg="#9CA3AF", font=("Segoe UI", 9)).pack(pady=(12, 4))
    row = tk.Frame(win, bg="#07080B")
    row.pack(fill="x", padx=14)
    entry = tk.Entry(row, bg="#13161E", fg="white", insertbackground="white", relief="flat", font=("Segoe UI", 11))
    entry.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))
    entry.focus_set()

    def submit(_e=None):
        txt = entry.get().strip()
        if txt:
            win.destroy()
            show_orb()
            threading.Thread(target=lambda: handle_command(txt), daemon=True).start()

    def close_dialog(_e=None):
        nonlocal win
        global command_dialog
        command_dialog = None
        win.destroy()

    win.protocol("WM_DELETE_WINDOW", close_dialog)
    win.bind("<Escape>", close_dialog)

    entry.bind("<Return>", submit)
    tk.Button(row, text="Go", command=submit, bg="#0284C7", fg="white", relief="flat", padx=14, pady=5).pack(side="left")


def open_settings_dialog():
    win = tk.Toplevel(root)
    win.title("Hey — Settings & Phone Link")
    win.geometry("430x620")
    win.configure(bg="#07080B")
    win.attributes("-topmost", True)

    canvas = tk.Canvas(win, bg="#07080B", highlightthickness=0)
    scroll = ttk.Scrollbar(win, orient="vertical", command=canvas.yview)
    body = tk.Frame(canvas, bg="#07080B")
    body.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
    canvas.create_window((0, 0), window=body, anchor="nw", width=405)
    canvas.configure(yscrollcommand=scroll.set)
    canvas.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")

    def lbl(txt, fg="#F3F4F6", size=10, bold=False):
        font = ("Segoe UI", size, "bold" if bold else "normal")
        return tk.Label(body, text=txt, bg="#07080B", fg=fg, font=font, wraplength=375, justify="left")

    lbl("HEY — SETTINGS & PHONE LINK", size=13, bold=True).pack(pady=(14, 6), padx=16, anchor="w")

    model_lbl = lbl(
        "Offline Vosk Model: Installed" if is_vosk_model_ready() else "Offline Vosk Model: Not installed (~40 MB)",
        fg="#38BDF8",
    )
    model_lbl.pack(padx=16, anchor="w")

    def do_download():
        dl_btn.config(state="disabled")
        download_vosk_model(
            on_progress=lambda p, m: win.after(0, lambda: model_lbl.config(text=m)),
            on_done=lambda ok, m: win.after(0, lambda: (
                dl_btn.config(state="normal"),
                model_lbl.config(text=m),
                sync_background_services(),
            )),
        )

    dl_btn = tk.Button(
        body,
        text="Download Offline Speech Model (~40 MB)" if not is_vosk_model_ready() else "Re-download Offline Speech Model",
        command=do_download,
        bg="#13161E",
        fg="white",
        relief="flat",
        pady=6,
    )
    dl_btn.pack(fill="x", padx=16, pady=(4, 10))

    hey_var = tk.BooleanVar(value=cfg.get("hey_ana_enabled", False))
    clap_var = tk.BooleanVar(value=cfg.get("double_clap_enabled", False))
    vv_var = tk.BooleanVar(value=cfg.get("voice_verify_enabled", False))
    lan_var = tk.BooleanVar(value=cfg.get("lan_sync_enabled", False))

    for text, var in [
        ("Always-listening 'Hey' wake-word (Offline)", hey_var),
        ("Double-clap activation", clap_var),
        ("Require Voice ID on spoken commands", vv_var),
        ("Enable LAN Android Phone Bridge", lan_var),
    ]:
        tk.Checkbutton(
            body, text=text, variable=var, bg="#07080B", fg="#E5E7EB",
            selectcolor="#1A1E29", activebackground="#07080B", activeforeground="#38BDF8",
        ).pack(anchor="w", padx=16, pady=2)

    all_ips = get_all_lan_ips()
    port_val = cfg.get("lan_sync_port", 48251)
    pin_val = cfg.get("lan_pairing_token", "")

    lan_box = tk.Frame(body, bg="#10131C", padx=10, pady=8)
    lan_box.pack(fill="x", padx=16, pady=(4, 8))
    tk.Label(lan_box, text="PHONE CONNECTION (ENTER THIS IN ANDROID SETTINGS)", bg="#10131C", fg="#38BDF8", font=("Segoe UI", 8, "bold")).pack(anchor="w")

    ip_row = tk.Frame(lan_box, bg="#10131C")
    ip_row.pack(fill="x", pady=(4, 2))
    tk.Label(ip_row, text="PC IP:", bg="#10131C", fg="#9CA3AF", font=("Segoe UI", 9)).pack(side="left")
    ip_entry = tk.Entry(ip_row, bg="#1A1E29", fg="#F3F4F6", relief="flat", font=("Consolas", 10, "bold"), width=20)
    ip_entry.insert(0, all_ips[0])
    ip_entry.config(state="readonly", readonlybackground="#1A1E29")
    ip_entry.pack(side="left", padx=6)

    def copy_ip():
        win.clipboard_clear()
        win.clipboard_append(all_ips[0])
        fw_lbl.config(text=f"Copied {all_ips[0]}")

    tk.Button(ip_row, text="Copy IP", command=copy_ip, bg="#0284C7", fg="white", relief="flat", font=("Segoe UI", 8), padx=8).pack(side="left")

    if len(all_ips) > 1:
        tk.Label(lan_box, text=f"All IPs: {', '.join(all_ips)}", bg="#10131C", fg="#9CA3AF", font=("Consolas", 8)).pack(anchor="w")

    pin_row = tk.Frame(lan_box, bg="#10131C")
    pin_row.pack(fill="x", pady=2)
    tk.Label(pin_row, text=f"Port: {port_val}   |   Pairing PIN:", bg="#10131C", fg="#9CA3AF", font=("Segoe UI", 9)).pack(side="left")
    pin_entry = tk.Entry(pin_row, bg="#1A1E29", fg="#6EE7B7", relief="flat", font=("Consolas", 10, "bold"), width=8)
    pin_entry.insert(0, pin_val)
    pin_entry.config(state="readonly", readonlybackground="#1A1E29")
    pin_entry.pack(side="left", padx=6)

    fw_lbl = tk.Label(lan_box, text="If phone cannot connect, click Allow Firewall below.", bg="#10131C", fg="#9CA3AF", font=("Segoe UI", 8))
    fw_lbl.pack(anchor="w", pady=(2, 2))

    def allow_firewall():
        try:
            cmd = f'Start-Process netsh -ArgumentList "advfirewall firewall add rule name=\\"Hey Assistant LAN\\" dir=in action=allow protocol=TCP localport={port_val}" -Verb RunAs'
            subprocess.Popen(["powershell", "-NoProfile", "-Command", cmd], creationflags=subprocess.CREATE_NO_WINDOW)
            fw_lbl.config(text="Firewall prompt opened — accept UAC to allow port 48251.")
        except Exception as e:
            fw_lbl.config(text=f"Firewall setup error: {e}")

    tk.Button(lan_box, text=f"Allow Port {port_val} in Windows Firewall", command=allow_firewall, bg="#1F2937", fg="#E5E7EB", relief="flat", font=("Segoe UI", 8), pady=3).pack(anchor="w", pady=(2, 0))

    lbl("Double-clap sensitivity (0.1 - 1.0):", size=9).pack(anchor="w", padx=16)
    sens_scale = tk.Scale(
        body, from_=0.1, to=1.0, resolution=0.05, orient="horizontal",
        bg="#07080B", fg="white", troughcolor="#1A1E29", highlightthickness=0
    )
    sens_scale.set(cfg.get("clap_sensitivity", 0.55))
    sens_scale.pack(fill="x", padx=16)

    lbl("Max double-clap gap (ms):", size=9).pack(anchor="w", padx=16, pady=(6, 0))
    gap_scale = tk.Scale(
        body, from_=400, to=1600, resolution=50, orient="horizontal",
        bg="#07080B", fg="white", troughcolor="#1A1E29", highlightthickness=0
    )
    gap_scale.set(cfg.get("clap_interval_max_ms", 900))
    gap_scale.pack(fill="x", padx=16)

    mics = list_input_devices()
    mic_names = ["System Default"] + [f"{idx}: {name}" for idx, name in mics]
    mic_var = tk.StringVar(value="System Default")
    cur_mic = cfg.get("mic_device_index")
    for idx, name in mics:
        if idx == cur_mic:
            mic_var.set(f"{idx}: {name}")
            break
    lbl("Microphone input device:", size=9).pack(anchor="w", padx=16, pady=(8, 0))
    mic_menu = tk.OptionMenu(body, mic_var, *mic_names)
    mic_menu.config(bg="#13161E", fg="white", relief="flat", highlightthickness=0)
    mic_menu.pack(fill="x", padx=16, pady=4)

    lbl("VOICE IDENTITY ENROLLMENT", size=11, bold=True).pack(anchor="w", padx=16, pady=(12, 4))
    vp_lbl = lbl(f"Enrolled voice samples: {voice_profile.sample_count()} (recommended: 4)", fg="#38BDF8", size=9)
    vp_lbl.pack(anchor="w", padx=16)

    def enroll_one():
        vp_lbl.config(text="Speak a phrase for 3 seconds...")

        def _rec():
            try:
                pcm = record_pcm(3.0, device=cfg.get("mic_device_index"))
                ok, frames = voice_profile.add_sample(pcm)
                msg = f"Sample saved ({frames} frames). Total: {voice_profile.sample_count()}" if ok else f"Not enough speech ({frames} frames)."
            except Exception as e:
                msg = f"Mic error: {e}"
            win.after(0, lambda: vp_lbl.config(text=msg))

        threading.Thread(target=_rec, daemon=True).start()

    def test_voice():
        vp_lbl.config(text="Speak a test phrase for 3 seconds...")

        def _rec():
            try:
                pcm = record_pcm(3.0, device=cfg.get("mic_device_index"))
                _, _, _, msg = voice_profile.verify(pcm, cfg.get("voice_verify_threshold", 0.72))
            except Exception as e:
                msg = f"Mic error: {e}"
            win.after(0, lambda: vp_lbl.config(text=msg))

        threading.Thread(target=_rec, daemon=True).start()

    def clear_voice():
        voice_profile.clear()
        vv_var.set(False)
        vp_lbl.config(text="Enrolled voice samples deleted.")

    vp_row = tk.Frame(body, bg="#07080B")
    vp_row.pack(fill="x", padx=16, pady=6)
    tk.Button(vp_row, text="Record Sample", command=enroll_one, bg="#13161E", fg="white", relief="flat").pack(side="left", padx=(0, 6))
    tk.Button(vp_row, text="Test Voice", command=test_voice, bg="#13161E", fg="white", relief="flat").pack(side="left", padx=(0, 6))
    tk.Button(vp_row, text="Delete Profile", command=clear_voice, bg="#4a1d2c", fg="white", relief="flat").pack(side="left")

    def add_startup():
        bat = os.path.join(BASE, "ADD_TO_STARTUP.bat")
        if os.path.exists(bat):
            subprocess.Popen(["cmd", "/c", bat], creationflags=subprocess.CREATE_NO_WINDOW)
            vp_lbl.config(text="Added Hey to Windows Startup.")

    # Local AI Brain (Ollama), Faster-Whisper & SQLite Memory
    lbl("SPEECH & DICTATION (NOTYPE-INSPIRED)", size=11, bold=True).pack(anchor="w", padx=16, pady=(12, 4))

    whisper_var = tk.StringVar(value=cfg.get("whisper_model", "tiny"))
    lbl("Faster-Whisper STT size (CPU INT8; medium needs more RAM):", size=9).pack(anchor="w", padx=16, pady=(4, 0))
    wm_menu = tk.OptionMenu(body, whisper_var, "tiny", "base", "small", "medium")
    wm_menu.config(bg="#13161E", fg="white", relief="flat", highlightthickness=0)
    wm_menu.pack(fill="x", padx=16, pady=2)

    stt_var = tk.StringVar(value=cfg.get("stt_engine", "whisper"))
    lbl("Speech Recognition Engine:", size=9).pack(anchor="w", padx=16, pady=(4, 0))
    stt_menu = tk.OptionMenu(body, stt_var, "whisper", "vosk")
    stt_menu.config(bg="#13161E", fg="white", relief="flat", highlightthickness=0)
    stt_menu.pack(fill="x", padx=16, pady=2)

    lang_var = tk.StringVar(value=cfg.get("whisper_language", "auto"))
    lbl("Recognition Language (auto, en, hi, es, fr, de):", size=9).pack(anchor="w", padx=16, pady=(4, 0))
    lang_menu = tk.OptionMenu(body, lang_var, "auto", "en", "hi", "es", "fr", "de")
    lang_menu.config(bg="#13161E", fg="white", relief="flat", highlightthickness=0)
    lang_menu.pack(fill="x", padx=16, pady=2)

    vad_var = tk.BooleanVar(value=cfg.get("whisper_vad_enabled", True))
    dict_en_var = tk.BooleanVar(value=cfg.get("dictation_enabled", True))
    punct_var = tk.BooleanVar(value=cfg.get("dictation_spoken_punctuation", True))
    filler_var = tk.BooleanVar(value=cfg.get("dictation_remove_fillers", False))
    clip_pres_var = tk.BooleanVar(value=cfg.get("dictation_preserve_clipboard", True))
    focus_abort_var = tk.BooleanVar(value=cfg.get("dictation_abort_on_focus_change", True))

    for text, var in [
        ("Enable Whisper Voice Activity Detection (VAD)", vad_var),
        ("Enable Dictation Mode (active-app typing)", dict_en_var),
        ("Spoken punctuation ('comma', 'period', 'new line')", punct_var),
        ("Remove filler words ('um', 'uh') in Clean mode", filler_var),
        ("Preserve & restore user clipboard", clip_pres_var),
        ("Abort insertion if active window changes", focus_abort_var),
    ]:
        tk.Checkbutton(
            body, text=text, variable=var, bg="#07080B", fg="#E5E7EB",
            selectcolor="#1A1E29", activebackground="#07080B", activeforeground="#38BDF8",
        ).pack(anchor="w", padx=16, pady=1)

    cleanup_var = tk.StringVar(value=cfg.get("dictation_cleanup_mode", "clean"))
    lbl("Transcript Cleanup Mode (clean / exact):", size=9).pack(anchor="w", padx=16, pady=(4, 0))
    tk.OptionMenu(body, cleanup_var, "clean", "exact").pack(fill="x", padx=16, pady=2)

    insert_var = tk.StringVar(value=cfg.get("dictation_insert_method", "clipboard"))
    lbl("Text Insertion Method (clipboard / typewriter):", size=9).pack(anchor="w", padx=16, pady=(4, 0))
    tk.OptionMenu(body, insert_var, "clipboard", "typewriter").pack(fill="x", padx=16, pady=2)

    hk_row = tk.Frame(body, bg="#07080B")
    hk_row.pack(fill="x", padx=16, pady=4)
    tk.Label(hk_row, text="Toggle Hotkey:", bg="#07080B", fg="#9CA3AF", font=("Segoe UI", 8)).pack(side="left")
    hk_toggle_entry = tk.Entry(hk_row, bg="#13161E", fg="white", relief="flat", width=15)
    hk_toggle_entry.insert(0, cfg.get("dictation_hotkey_toggle", "ctrl+shift+d"))
    hk_toggle_entry.pack(side="left", padx=(4, 10))
    tk.Label(hk_row, text="Hold Hotkey:", bg="#07080B", fg="#9CA3AF", font=("Segoe UI", 8)).pack(side="left")
    hk_hold_entry = tk.Entry(hk_row, bg="#13161E", fg="white", relief="flat", width=15)
    hk_hold_entry.insert(0, cfg.get("dictation_hotkey_hold", "ctrl+alt+space"))
    hk_hold_entry.pack(side="left", padx=4)

    if audio_engine:
        lbl(f"Last STT: {audio_engine.last_stt_status}", fg="#9CA3AF", size=8).pack(anchor="w", padx=16, pady=2)
    if hotkey_status_msg:
        lbl(f"Hotkeys: {hotkey_status_msg}", fg="#FBBF24", size=8).pack(anchor="w", padx=16, pady=2)

    util_row = tk.Frame(body, bg="#07080B")
    util_row.pack(fill="x", padx=16, pady=4)
    tk.Button(util_row, text="Custom Vocabulary", command=open_vocabulary_dialog, bg="#13161E", fg="#38BDF8", relief="flat", pady=4).pack(side="left", padx=(0, 6))
    tk.Button(util_row, text="System Diagnostics", command=open_diagnostics_dialog, bg="#13161E", fg="#38BDF8", relief="flat", pady=4).pack(side="left")

    lbl("OPTIONAL LOCAL AI BRAIN (OLLAMA) & MEMORY", size=11, bold=True).pack(anchor="w", padx=16, pady=(12, 4))
    ollama_var = tk.BooleanVar(value=cfg.get("ollama_enabled", False))
    tk.Checkbutton(
        body, text="Enable optional Ollama Local Brain (ANA Core works without it)", variable=ollama_var,
        bg="#07080B", fg="#E5E7EB", selectcolor="#1A1E29", activebackground="#07080B", activeforeground="#38BDF8"
    ).pack(anchor="w", padx=16)

    ollama_models = local_brain.list_models() or [cfg.get("ollama_model", "llama3.2:latest")]
    ollama_var_m = tk.StringVar(value=cfg.get("ollama_model", ollama_models[0]))
    lbl("Ollama model:", size=9).pack(anchor="w", padx=16)
    om_menu = tk.OptionMenu(body, ollama_var_m, *ollama_models)
    om_menu.config(bg="#13161E", fg="white", relief="flat", highlightthickness=0)
    om_menu.pack(fill="x", padx=16, pady=2)

    ollama_status_lbl = lbl("Ollama status: Not tested", fg="#9CA3AF", size=8)
    ollama_status_lbl.pack(anchor="w", padx=16)

    def test_ollama_btn():
        ollama_status_lbl.config(text="Testing Ollama connection…", fg="#38BDF8")

        def _check():
            local_brain.model = ollama_var_m.get()
            st = local_brain.test_connection()
            if st["available"]:
                msg = f"Connected ({len(st['models'])} model(s); selected: {'found' if st['selected_model_installed'] else 'not pulled'})"
                col = "#34D399"
            else:
                msg = st.get("error") or "Ollama unavailable (ANA Core still works)"
                col = "#FBBF24"
            win.after(0, lambda: ollama_status_lbl.config(text=msg, fg=col))

        threading.Thread(target=_check, daemon=True).start()

    tk.Button(body, text="Test Ollama Connection", command=test_ollama_btn, bg="#13161E", fg="white", relief="flat", pady=4).pack(anchor="w", padx=16, pady=3)

    piper_status = "Piper Neural TTS: Ready" if piper_tts.is_available() else "Piper Neural TTS: Not installed (using Windows SAPI)"
    lbl(piper_status, fg="#9CA3AF", size=8).pack(anchor="w", padx=16, pady=(2, 4))

    def open_memory_manager():
        mw = tk.Toplevel(win)
        mw.title("Hey — Saved Memories (SQLite)")
        mw.geometry("400x360")
        mw.configure(bg="#07080B")
        mw.attributes("-topmost", True)
        lb = tk.Listbox(mw, bg="#13161E", fg="#F3F4F6", selectbackground="#0284C7", font=("Segoe UI", 9))
        lb.pack(fill="both", expand=True, padx=12, pady=10)

        def refresh_lb():
            lb.delete(0, "end")
            for item in memory_store.list_memories():
                lb.insert("end", f"{item['key']} = {item['value']}")

        def del_selected():
            sel = lb.curselection()
            if not sel:
                return
            line = lb.get(sel[0])
            key = line.split(" = ", 1)[0]
            memory_store.delete_memory(key)
            refresh_lb()

        refresh_lb()
        tk.Button(mw, text="Delete Selected Memory", command=del_selected, bg="#4a1d2c", fg="white", relief="flat", pady=5).pack(pady=(0, 10))

    tk.Button(body, text="Manage Saved Memories (SQLite)", command=open_memory_manager, bg="#13161E", fg="#38BDF8", relief="flat", pady=5).pack(fill="x", padx=16, pady=4)

    def save_and_close():
        cfg["hey_ana_enabled"] = bool(hey_var.get())
        cfg["double_clap_enabled"] = bool(clap_var.get())
        cfg["voice_verify_enabled"] = bool(vv_var.get() and voice_profile.is_enrolled())
        cfg["lan_sync_enabled"] = bool(lan_var.get())
        cfg["clap_sensitivity"] = float(sens_scale.get())
        cfg["clap_interval_max_ms"] = int(gap_scale.get())
        cfg["ollama_enabled"] = bool(ollama_var.get())
        cfg["ollama_model"] = ollama_var_m.get()
        cfg["whisper_model"] = whisper_var.get()
        cfg["stt_engine"] = stt_var.get()
        cfg["whisper_language"] = lang_var.get()
        cfg["whisper_vad_enabled"] = bool(vad_var.get())
        cfg["dictation_enabled"] = bool(dict_en_var.get())
        cfg["dictation_spoken_punctuation"] = bool(punct_var.get())
        cfg["dictation_remove_fillers"] = bool(filler_var.get())
        cfg["dictation_preserve_clipboard"] = bool(clip_pres_var.get())
        cfg["dictation_abort_on_focus_change"] = bool(focus_abort_var.get())
        cfg["dictation_cleanup_mode"] = cleanup_var.get()
        cfg["dictation_insert_method"] = insert_var.get()
        cfg["dictation_hotkey_toggle"] = hk_toggle_entry.get().strip().lower() or "ctrl+shift+d"
        cfg["dictation_hotkey_hold"] = hk_hold_entry.get().strip().lower() or "ctrl+alt+space"
        local_brain.model = cfg["ollama_model"]
        sel = mic_var.get()
        cfg["mic_device_index"] = None if sel == "System Default" else int(sel.split(":", 1)[0])
        sync_background_services()
        register_hotkeys()
        win.destroy()

    btn_row = tk.Frame(body, bg="#07080B")
    btn_row.pack(fill="x", padx=16, pady=14)
    tk.Button(btn_row, text="Enable Startup", command=add_startup, bg="#13161E", fg="white", relief="flat", pady=6).pack(side="left")
    tk.Button(btn_row, text="Refresh PC Apps", command=lambda: threading.Thread(target=pc_index.refresh, daemon=True).start(), bg="#13161E", fg="white", relief="flat", pady=6).pack(side="left", padx=6)
    tk.Button(btn_row, text="Save & Apply", command=save_and_close, bg="#0284C7", fg="white", relief="flat", pady=6).pack(side="right")


def _animate_orb():
    global phase
    if orb_canvas and orb_visible:
        orb_canvas.delete("all")
        cx, cy = 95, 95
        c1, c2 = STATE_THEME.get(current_state, STATE_THEME["SLEEPING"])
        base_r = 42.0 + (live_rms * 14.0 if current_state == "ACTIVE" else math.sin(phase) * 2.0)
        amp = (5.0 + live_rms * 16.0) if current_state == "ACTIVE" else 3.2
        phase += 0.09 if current_state in ("ACTIVE", "EXECUTING") else 0.04

        for layer in range(3):
            pts = []
            lr = base_r - layer * 5.0
            offset = layer * 2.1
            for i in range(48):
                ang = (i / 48.0) * math.pi * 2.0
                w1 = math.sin(ang * 3.0 + phase * 2.0 + offset) * amp
                w2 = math.cos(ang * 5.0 - phase * 1.5 + offset) * (amp * 0.5)
                r = lr + w1 + w2
                pts.extend((cx + math.cos(ang) * r, cy + math.sin(ang) * r))
            if layer == 0:
                orb_canvas.create_polygon(pts, smooth=True, fill="#0D2235", outline=c1, width=2.2)
            else:
                orb_canvas.create_polygon(pts, smooth=True, fill="", outline=c2 if layer == 1 else c1, width=1.4)

        orb_canvas.create_oval(cx - 14, cy - 14, cx + 14, cy + 14, fill="#38BDF8", outline="#E0F2FE", width=1.5)
        orb_canvas.create_oval(cx - 6, cy - 6, cx + 6, cy + 6, fill="#FFFFFF", outline="")

    if root:
        root.after(28, _animate_orb)


def make_icon():
    logo_path = os.path.join(BASE, "hey_logo.png")
    if os.path.exists(logo_path):
        try:
            return Image.open(logo_path).convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
        except Exception:
            pass
    im = Image.new("RGBA", (64, 64), (7, 8, 11, 255))
    d = ImageDraw.Draw(im)
    d.ellipse((7, 7, 57, 57), fill=(15, 25, 45, 255), outline=(56, 189, 248, 255), width=3)
    d.ellipse((18, 18, 46, 46), fill=(34, 211, 238, 220))
    return im


def quit_app():
    try:
        if audio_engine:
            audio_engine.stop()
        if lan_server:
            lan_server.stop()
        keyboard.unhook_all_hotkeys()
    except Exception:
        pass
    if tray_icon:
        try:
            tray_icon.stop()
        except Exception:
            pass
    if root:
        root.after(0, root.destroy)


def tray():
    global tray_icon
    for _ in range(5):
        try:
            menu = pystray.Menu(
                pystray.MenuItem("Listen (Command — Ctrl+Shift+A)", lambda: root.after(0, listen_once)),
                pystray.MenuItem("Start / Stop Dictation", lambda: root.after(0, toggle_dictation)),
                pystray.MenuItem("Show Dictation Bar", lambda: root.after(0, show_dictation_window)),
                pystray.MenuItem("Stop Speaking", lambda: stop_speaking()),
                pystray.MenuItem("Type Command", lambda: root.after(0, open_type_dialog)),
                pystray.MenuItem("Custom Vocabulary", lambda: root.after(0, open_vocabulary_dialog)),
                pystray.MenuItem("System Diagnostics", lambda: root.after(0, open_diagnostics_dialog)),
                pystray.MenuItem("Settings & Phone Link", lambda: root.after(0, open_settings_dialog)),
                pystray.MenuItem("Hide Orb", lambda: hide_orb()),
                pystray.MenuItem("Quit Hey", lambda icon, item: quit_app()),
            )
            tray_icon = pystray.Icon("Hey", make_icon(), "Hey Assistant", menu)
            tray_icon.run()
            return
        except Exception:
            time.sleep(2.0)


DICTATION_COLORS = {
    "idle": ("#9CA3AF", "#13161E"),
    "listening": ("#EF4444", "#2B1218"),
    "transcribing": ("#FBBF24", "#271F10"),
    "inserting": ("#38BDF8", "#0F2434"),
    "completed": ("#34D399", "#0E2921"),
    "error": ("#F43F5E", "#2E1019"),
}


def show_dictation_window():
    global dictation_win, dictation_state_lbl, dictation_meta_lbl, dictation_preview_lbl, dictation_btn
    if not root:
        return
    if dictation_win is not None:
        try:
            if dictation_win.winfo_exists():
                dictation_win.deiconify()
                dictation_win.lift()
                return
        except Exception:
            dictation_win = None

    win = tk.Toplevel(root)
    dictation_win = win
    win.title("ANA — Dictation")
    win.geometry("360x140")
    win.configure(bg="#0B0F19")
    win.attributes("-topmost", True)
    win.resizable(False, False)

    top = tk.Frame(win, bg="#0B0F19")
    top.pack(fill="x", padx=12, pady=(10, 4))
    dictation_state_lbl = tk.Label(
        top,
        text="DICTATION: IDLE",
        bg="#13161E",
        fg="#9CA3AF",
        font=("Segoe UI", 9, "bold"),
        padx=8,
        pady=3,
    )
    dictation_state_lbl.pack(side="left")
    dictation_btn = tk.Button(
        top,
        text="Start",
        command=toggle_dictation,
        bg="#0284C7",
        fg="white",
        relief="flat",
        font=("Segoe UI", 8, "bold"),
        padx=10,
        pady=2,
    )
    dictation_btn.pack(side="right")
    tk.Button(
        top,
        text="Cancel",
        command=lambda: dictation_ctrl.cancel() if dictation_ctrl else None,
        bg="#374151",
        fg="white",
        relief="flat",
        font=("Segoe UI", 8),
        padx=8,
        pady=2,
    ).pack(side="right", padx=(0, 6))

    engine_name = cfg.get("stt_engine", "whisper")
    lang_name = cfg.get("whisper_language", "auto")
    dictation_meta_lbl = tk.Label(
        win,
        text=f"Engine: {engine_name} | Lang: {lang_name} | Mode: {cfg.get('dictation_cleanup_mode', 'clean')}",
        bg="#0B0F19",
        fg="#9CA3AF",
        font=("Segoe UI", 8),
        anchor="w",
    )
    dictation_meta_lbl.pack(fill="x", padx=12)

    dictation_preview_lbl = tk.Label(
        win,
        text="Hold or press toggle hotkey to dictate into any active app.",
        bg="#0B0F19",
        fg="#E5E7EB",
        font=("Segoe UI", 9),
        wraplength=336,
        justify="left",
        anchor="w",
    )
    dictation_preview_lbl.pack(fill="x", padx=12, pady=(4, 8))

    def _on_close():
        global dictation_win
        if dictation_ctrl and dictation_ctrl.is_listening():
            dictation_ctrl.cancel()
        dictation_win = None
        win.destroy()

    win.protocol("WM_DELETE_WINDOW", _on_close)


def on_dictation_state_change(info: dict):
    if not root:
        return

    def _apply():
        state = info.get("state", "idle")
        fg, bg = DICTATION_COLORS.get(state, DICTATION_COLORS["idle"])
        if state in ("listening", "transcribing", "inserting", "error"):
            show_dictation_window()
        if dictation_state_lbl and dictation_state_lbl.winfo_exists():
            dur = info.get("duration_s", 0.0)
            suffix = f" ({dur:.1f}s)" if state == "listening" else ""
            dictation_state_lbl.config(text=f"DICTATION: {state.upper()}{suffix}", fg=fg, bg=bg)
        if dictation_meta_lbl and dictation_meta_lbl.winfo_exists():
            target = info.get("target_title") or "Active Window"
            dictation_meta_lbl.config(
                text=f"Engine: {cfg.get('stt_engine', 'whisper')} | Lang: {cfg.get('whisper_language', 'auto')} | Target: {target[:28]}"
            )
        if dictation_preview_lbl and dictation_preview_lbl.winfo_exists():
            txt = info.get("preview") or info.get("message") or ""
            dictation_preview_lbl.config(text=txt)
        if dictation_btn and dictation_btn.winfo_exists():
            dictation_btn.config(text="Stop & Insert" if state == "listening" else "Start")

    root.after(0, _apply)


def toggle_dictation():
    if dictation_ctrl:
        dictation_ctrl.toggle(target_hwnd=get_live_target_hwnd())


def open_vocabulary_dialog():
    if not root:
        return
    vw = tk.Toplevel(root)
    vw.title("ANA — Custom Vocabulary")
    vw.geometry("420x400")
    vw.configure(bg="#07080B")
    vw.attributes("-topmost", True)

    lb = tk.Listbox(vw, bg="#13161E", fg="#F3F4F6", selectbackground="#0284C7", font=("Segoe UI", 9))
    lb.pack(fill="both", expand=True, padx=12, pady=(12, 8))

    def refresh():
        lb.delete(0, "end")
        for e in vocabulary.list_terms():
            spoken = f"  ({', '.join(e['spoken_forms'])})" if e.get("spoken_forms") else ""
            lb.insert("end", f"{e['term']}{spoken}")

    def add_item():
        term = simpledialog.askstring("Add Term", "Exact term / spelling:", parent=vw)
        if term:
            spoken = simpledialog.askstring("Spoken Forms (Optional)", "Comma-separated spoken variants (optional):", parent=vw)
            forms = [s.strip() for s in (spoken or "").split(",") if s.strip()]
            vocabulary.add_term(term, forms)
            refresh()

    def del_item():
        sel = lb.curselection()
        if not sel:
            return
        line = lb.get(sel[0])
        term = line.split("  (", 1)[0].strip()
        vocabulary.delete_term(term)
        refresh()

    def imp_items():
        path = filedialog.askopenfilename(parent=vw, filetypes=[("Text or JSON", "*.txt *.json")])
        if path:
            vocabulary.import_file(path)
            refresh()

    def exp_items():
        path = filedialog.asksaveasfilename(parent=vw, defaultextension=".txt", filetypes=[("Text", "*.txt"), ("JSON", "*.json")])
        if path:
            vocabulary.export_file(path)

    row = tk.Frame(vw, bg="#07080B")
    row.pack(fill="x", padx=12, pady=(0, 12))
    for label, cmd, col in [
        ("Add", add_item, "#0284C7"),
        ("Delete", del_item, "#4a1d2c"),
        ("Import", imp_items, "#13161E"),
        ("Export", exp_items, "#13161E"),
    ]:
        tk.Button(row, text=label, command=cmd, bg=col, fg="white", relief="flat", padx=10, pady=4).pack(side="left", padx=(0, 6))
    refresh()


def open_diagnostics_dialog():
    if not root:
        return
    dw = tk.Toplevel(root)
    dw.title("ANA — System Diagnostics")
    dw.geometry("500x440")
    dw.configure(bg="#07080B")
    dw.attributes("-topmost", True)

    txt = tk.Text(dw, bg="#13161E", fg="#E5E7EB", font=("Consolas", 9), relief="flat", wrap="word")
    txt.pack(fill="both", expand=True, padx=12, pady=(12, 8))
    diag = run_diagnostics(
        cfg,
        whisper_adapter=audio_engine.whisper if audio_engine else None,
        local_brain=local_brain,
        piper_tts=piper_tts,
    )
    report = format_diagnostics_report(diag)
    txt.insert("1.0", report)
    txt.config(state="disabled")

    def copy_rep():
        dw.clipboard_clear()
        dw.clipboard_append(report)

    tk.Button(dw, text="Copy Report", command=copy_rep, bg="#0284C7", fg="white", relief="flat", pady=5).pack(pady=(0, 10))


def register_hotkeys():
    global hotkey_status_msg
    errors = []
    try:
        keyboard.unhook_all()
    except Exception:
        pass
    try:
        keyboard.add_hotkey("ctrl+shift+a", listen_once)
    except Exception as exc:
        errors.append(f"ctrl+shift+a: {exc}")
    try:
        keyboard.add_hotkey("ctrl+shift+t", lambda: root.after(0, open_type_dialog))
    except Exception as exc:
        errors.append(f"ctrl+shift+t: {exc}")

    toggle_hk = (cfg.get("dictation_hotkey_toggle") or "ctrl+shift+d").strip().lower()
    hold_hk = (cfg.get("dictation_hotkey_hold") or "ctrl+alt+space").strip().lower()
    if toggle_hk in ("ctrl+shift+a", "ctrl+shift+t"):
        errors.append(f"Toggle hotkey '{toggle_hk}' conflicts with ANA command shortcut.")
    else:
        try:
            keyboard.add_hotkey(toggle_hk, toggle_dictation)
        except Exception as exc:
            errors.append(f"{toggle_hk}: {exc}")

    if hold_hk in ("ctrl+shift+a", "ctrl+shift+t", toggle_hk):
        errors.append(f"Hold hotkey '{hold_hk}' conflicts with another shortcut.")
    else:
        try:
            hold_parts = [p.strip() for p in hold_hk.split("+") if p.strip()]
            trigger_key = hold_parts[-1] if hold_parts else "space"

            def _on_hold_start():
                if dictation_ctrl and not dictation_ctrl.is_listening():
                    dictation_ctrl.start(mode="hold", target_hwnd=get_live_target_hwnd())

            def _on_hold_release(_ev):
                if dictation_ctrl and dictation_ctrl.is_listening() and dictation_ctrl.mode == "hold":
                    dictation_ctrl.stop_and_insert()

            keyboard.add_hotkey(hold_hk, _on_hold_start)
            keyboard.on_release_key(trigger_key, _on_hold_release)
        except Exception as exc:
            errors.append(f"{hold_hk}: {exc}")

    hotkey_status_msg = "; ".join(errors) if errors else f"OK (Toggle: {toggle_hk}, Hold: {hold_hk})"


def _set_rms(val: float):
    global live_rms
    live_rms = max(0.0, min(1.0, float(val)))


def _replace_previous_instance():
    global _instance_mutex
    ensure_data_dir()
    my_pid = os.getpid()
    parent_pid = os.getppid()
    try:
        import psutil
        for proc in psutil.process_iter(["pid", "cmdline"]):
            pid = proc.info.get("pid")
            if not pid or pid in (my_pid, parent_pid):
                continue
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            if "ana.pyw" in cmd or "launch_ana.pyw" in cmd:
                try:
                    proc.kill()
                except Exception:
                    pass
    except Exception:
        pass

    try:
        import ctypes
        _instance_mutex = ctypes.windll.kernel32.CreateMutexW(None, True, "HeyAssistantSingleInstanceMutex")
        if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            sys.exit(0)
    except Exception:
        pass

    pid_file = os.path.join(DATA_DIR, "hey.pid")
    try:
        with open(pid_file, "w", encoding="utf-8") as f:
            f.write(str(my_pid))
    except Exception:
        pass


def main():
    global root, orb_canvas, caption_label, audio_engine, dictation_ctrl, router, lan_server
    _replace_previous_instance()

    router = WindowsCommandRouter(
        learner=learner,
        pc_index=pc_index,
        on_hide_window=hide_orb,
        on_quit_self=quit_app,
        on_open_self=lambda: root.after(0, open_settings_dialog) if root else None,
        get_target_hwnd=get_live_target_hwnd,
        memory=memory_store,
        brain=local_brain,
        get_cfg=lambda: cfg,
    )
    audio_engine = WindowsAudioEngine(
        cfg=cfg,
        on_wake=on_wake_detected,
        on_double_clap=on_wake_detected,
        on_command_captured=on_bg_command_captured,
        on_partial=lambda p: set_orb_state("ACTIVE", p),
        on_error=lambda err: set_orb_state("REJECTED", err),
        on_rms=_set_rms,
    )
    dictation_ctrl = DictationController(
        get_cfg=lambda: cfg,
        audio_engine=audio_engine,
        vocabulary=vocabulary,
        on_state_change=on_dictation_state_change,
        get_fg_hwnd=get_live_target_hwnd,
    )
    def _handle_lan_dictate(text: str) -> dict:
        if not cfg.get("dictation_enabled", True):
            return {"ok": False, "reply": "Dictation is disabled on Windows."}
        from transcript_processor import process_transcript
        formatted = process_transcript(
            text,
            mode=cfg.get("dictation_cleanup_mode", "clean"),
            spoken_punctuation=cfg.get("dictation_spoken_punctuation", True),
            remove_fillers=cfg.get("dictation_remove_fillers", False),
            vocabulary=vocabulary,
        )
        ins = dictation_ctrl.inserter.insert_text(
            formatted + " ",
            target_hwnd=get_live_target_hwnd(),
            method=cfg.get("dictation_insert_method", "clipboard"),
            preserve_clipboard=cfg.get("dictation_preserve_clipboard", True),
            abort_on_focus_change=False,
        )
        if ins.get("ok"):
            return {"ok": True, "reply": "Inserted on PC."}
        return {"ok": False, "reply": ins.get("error", "Insertion failed.")}

    lan_server = LanSyncServer(
        get_cfg=lambda: cfg,
        on_command=lambda txt: handle_command(txt),
        on_dictate=_handle_lan_dictate,
    )
    threading.Thread(target=pc_index.ensure_indexed, daemon=True).start()
    threading.Thread(target=memory_store.rebuild_file_index, daemon=True).start()

    root = tk.Tk()
    root.title("Hey")
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.configure(bg=TRANSPARENT_KEY)
    root.attributes("-transparentcolor", TRANSPARENT_KEY)

    win_w, win_h = 260, 235
    scr_w = root.winfo_screenwidth()
    scr_h = root.winfo_screenheight()
    pos_x = max(0, (scr_w - win_w) // 2)
    pos_y = max(0, scr_h - win_h - 68)
    root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")

    orb_canvas = tk.Canvas(root, width=190, height=190, bg=TRANSPARENT_KEY, highlightthickness=0)
    orb_canvas.pack()
    caption_label = tk.Label(
        root,
        text="Listening...",
        bg="#0B0F19",
        fg="#E0F2FE",
        font=("Segoe UI", 10, "bold"),
        padx=14,
        pady=4,
    )
    caption_label.pack()

    # Drag orb to reposition; click to listen; right-click to open Settings
    drag_state = {"x": 0, "y": 0, "moved": False}

    def on_press(e):
        drag_state["x"] = e.x
        drag_state["y"] = e.y
        drag_state["moved"] = False

    def on_drag(e):
        if abs(e.x - drag_state["x"]) > 4 or abs(e.y - drag_state["y"]) > 4:
            drag_state["moved"] = True
            nx = root.winfo_x() + (e.x - drag_state["x"])
            ny = root.winfo_y() + (e.y - drag_state["y"])
            root.geometry(f"+{nx}+{ny}")

    def on_release(_e):
        if not drag_state["moved"]:
            listen_once()

    orb_canvas.bind("<ButtonPress-1>", on_press)
    orb_canvas.bind("<B1-Motion>", on_drag)
    orb_canvas.bind("<ButtonRelease-1>", on_release)
    orb_canvas.bind("<Button-3>", lambda _e: open_settings_dialog())

    # Start hidden in the system tray; appear ONLY on Hey / Double-Clap / Ctrl+Shift+A / Tray
    root.withdraw()

    threading.Thread(target=tray, daemon=True).start()
    register_hotkeys()
    sync_background_services()
    _animate_orb()
    root.mainloop()


if __name__ == "__main__":
    main()
