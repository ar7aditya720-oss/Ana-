import math
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk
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
from intent_learner import AdaptiveIntentLearner
from lan_sync import LanSyncServer, get_all_lan_ips
from local_brain import OllamaLocalBrain
from memory_store import MemoryStore
from pc_index import PcResourceIndex
from tts_piper import PiperTtsAdapter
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
local_brain = OllamaLocalBrain(model=cfg.get("ollama_model", "llama3.2:latest"))
piper_tts = PiperTtsAdapter()
audio_engine: WindowsAudioEngine | None = None
router: WindowsCommandRouter | None = None
lan_server: LanSyncServer | None = None
tray_icon = None

root: tk.Tk | None = None
orb_canvas: tk.Canvas | None = None
caption_label: tk.Label | None = None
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
    if time.monotonic() < active_session_until and is_vosk_model_ready() and audio_engine and audio_engine.is_running():
        set_orb_state("ACTIVE", "Listening...")
        audio_engine.start_command_capture()
    else:
        schedule_auto_hide(60000)


def handle_command(text: str, pcm=None) -> dict:
    global active_session_until
    if pcm is not None and cfg.get("voice_verify_enabled") and voice_profile.is_enrolled():
        set_orb_state("VERIFYING", "Verifying voice...")
        ok, _, _, msg = voice_profile.verify(pcm, cfg.get("voice_verify_threshold", 0.72))
        if not ok:
            set_orb_state("REJECTED", msg)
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

    if time.monotonic() < active_session_until:
        active_session_until = time.monotonic() + 60.0
    set_orb_state("EXECUTING" if res["ok"] else "ACTIVE", reply)
    say(reply, _continue_or_idle)
    return res


def listen_once():
    global single_shot_active
    stop_speaking()
    if single_shot_active:
        return
    capture_foreground_hwnd()
    single_shot_active = True
    show_orb()
    set_orb_state("ACTIVE", "Listening...")

    def worker():
        global single_shot_active
        try:
            if is_vosk_model_ready():
                was_bg = audio_engine.is_running()
                if was_bg:
                    audio_engine.stop()
                phrase, pcm = audio_engine.listen_single_shot_offline(timeout_s=6.0)
                if was_bg:
                    audio_engine.start()
                if phrase:
                    handle_command(phrase, pcm)
                else:
                    set_orb_state("SLEEPING", "Say it again.")
                    schedule_auto_hide(60000)
            else:
                set_orb_state("VERIFYING", "Download speech model in Tray → Settings")
                schedule_auto_hide(60000)
        except Exception as e:
            set_orb_state("REJECTED", f"Mic error: {e}")
            schedule_auto_hide(60000)
        finally:
            single_shot_active = False

    threading.Thread(target=worker, daemon=True).start()


def on_wake_detected():
    global active_session_until
    # Wake and clap detectors share one microphone and can fire close together.
    # Do not create a second session while the current turn is active.
    if time.monotonic() < active_session_until:
        return
    capture_foreground_hwnd()
    active_session_until = time.monotonic() + 60.0
    show_orb(auto_hide_ms=60000)
    set_orb_state("ACTIVE", "Listening...")
    if is_vosk_model_ready():
        audio_engine.start_command_capture()
    else:
        schedule_auto_hide(60000)


def on_bg_command_captured(text: str, pcm):
    if not text:
        if time.monotonic() < active_session_until and is_vosk_model_ready() and audio_engine and audio_engine.is_running():
            set_orb_state("ACTIVE", "Listening...")
            audio_engine.start_command_capture()
        else:
            set_orb_state("SLEEPING", "Say it again.")
            schedule_auto_hide(60000)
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
    lbl("LOCAL AI BRAIN & MEMORY", size=11, bold=True).pack(anchor="w", padx=16, pady=(12, 4))
    ollama_var = tk.BooleanVar(value=cfg.get("ollama_enabled", True))
    tk.Checkbutton(
        body, text="Use Ollama Local Brain for natural/Hinglish understanding", variable=ollama_var,
        bg="#07080B", fg="#E5E7EB", selectcolor="#1A1E29", activebackground="#07080B", activeforeground="#38BDF8"
    ).pack(anchor="w", padx=16)

    ollama_models = local_brain.list_models() or [cfg.get("ollama_model", "llama3.2:latest")]
    ollama_var_m = tk.StringVar(value=cfg.get("ollama_model", ollama_models[0]))
    lbl("Ollama model:", size=9).pack(anchor="w", padx=16)
    om_menu = tk.OptionMenu(body, ollama_var_m, *ollama_models)
    om_menu.config(bg="#13161E", fg="white", relief="flat", highlightthickness=0)
    om_menu.pack(fill="x", padx=16, pady=2)

    whisper_var = tk.StringVar(value=cfg.get("whisper_model", "tiny"))
    lbl("Faster-Whisper STT size:", size=9).pack(anchor="w", padx=16, pady=(4, 0))
    wm_menu = tk.OptionMenu(body, whisper_var, "tiny", "base", "small")
    wm_menu.config(bg="#13161E", fg="white", relief="flat", highlightthickness=0)
    wm_menu.pack(fill="x", padx=16, pady=2)

    stt_var = tk.StringVar(value=cfg.get("stt_engine", "whisper"))
    lbl("Speech Recognition Engine:", size=9).pack(anchor="w", padx=16, pady=(4, 0))
    stt_menu = tk.OptionMenu(body, stt_var, "whisper", "vosk")
    stt_menu.config(bg="#13161E", fg="white", relief="flat", highlightthickness=0)
    stt_menu.pack(fill="x", padx=16, pady=2)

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
        local_brain.model = cfg["ollama_model"]
        sel = mic_var.get()
        cfg["mic_device_index"] = None if sel == "System Default" else int(sel.split(":", 1)[0])
        sync_background_services()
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
                pystray.MenuItem("Listen (Hey)", lambda: root.after(0, listen_once)),
                pystray.MenuItem("Stop Speaking", lambda: stop_speaking()),
                pystray.MenuItem("Type Command", lambda: root.after(0, open_type_dialog)),
                pystray.MenuItem("Settings & Phone Link", lambda: root.after(0, open_settings_dialog)),
                pystray.MenuItem("Hide Orb", lambda: hide_orb()),
                pystray.MenuItem("Quit Hey", lambda icon, item: quit_app()),
            )
            tray_icon = pystray.Icon("Hey", make_icon(), "Hey Assistant", menu)
            tray_icon.run()
            return
        except Exception:
            time.sleep(2.0)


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
    global root, orb_canvas, caption_label, audio_engine, router, lan_server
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
    lan_server = LanSyncServer(get_cfg=lambda: cfg, on_command=lambda txt: handle_command(txt))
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
    try:
        keyboard.add_hotkey("ctrl+shift+a", listen_once)
    except Exception:
        pass

    sync_background_services()
    _animate_orb()
    try:
        keyboard.add_hotkey("ctrl+shift+t", lambda: root.after(0, open_type_dialog))
    except Exception:
        pass
    root.mainloop()


if __name__ == "__main__":
    main()
