# ANA — Local-First Personal Voice Assistant & Dictation

ANA is a local-first personal voice assistant for **Windows** with an **Android** companion app. It combines deterministic offline voice commands and Windows automation with a **Notype-inspired speech-to-text dictation mode** that types what you speak into any active Windows application.

**Ollama is completely optional.** All core voice commands, wake-word detection, local speech-to-text, and active-app dictation work offline without Ollama, without cloud APIs, and without API keys.

---

## 1. Main Features

- **Layer A — ANA Core (Works Without Ollama):**
  - Offline wake-word detection (`"Hey ANA"`, `"Hey Assistant"`) and double-clap activation via Vosk/DSP.
  - Local speech-to-text via **Faster-Whisper** (CPU INT8, lazy-loaded) with **Vosk** as offline fallback.
  - Deterministic Windows command routing: launch apps, open folders, search Google/YouTube/Brave, control media/volume, reminders, and local SQLite memory.
  - **Notype-style Dictation Mode:** Hold-to-dictate (`Ctrl+Alt+Space`) and Toggle-to-dictate (`Ctrl+Shift+D`) into Notepad, VS Code, Chrome, Word, Discord, Telegram, and other desktop apps.
  - **Strict Command vs. Dictation Separation:** Dictation never executes spoken commands (e.g., dictating *"open Chrome"* types those exact words).
  - **Clipboard Preservation:** Clipboard-based insertion saves your existing clipboard and restores it after pasting; a Unicode `SendInput` typewriter mode is also available.
  - **Transcript Cleanup & Custom Vocabulary:** Deterministic `clean` and `exact` modes, spoken punctuation, filler removal, and user-managed custom vocabulary.
  - **LAN Android Bridge:** Opt-in local-network bridge for sending commands (`pc ...`) or dictation (`dictate on pc ...`) from Android to Windows.
- **Layer B — Optional Local AI (Ollama):**
  - Disabled by default (`ollama_enabled: false`). When enabled and running locally, provides natural-language intent planning and conversational replies.
  - If Ollama is missing, stopped, or has no models, ANA Core continues working normally.

---

## 2. Windows Installation (For Any PC)

1. Install **64-bit Python 3.11 or 3.12** from [python.org](https://www.python.org/downloads/). Check **"Add Python to PATH"** during setup.
2. Download or clone this repository.
3. Open the `windows` folder and double-click **`INSTALL_AND_RUN.bat`**.
   - First-time setup creates `windows\.venv`, installs dependencies, verifies imports, and launches ANA in the **system tray** (check hidden tray icons `^`).
   - Installation logs are saved to `%LOCALAPPDATA%\AnaAssistant\install.log`.
   - Startup logs are saved to `%LOCALAPPDATA%\AnaAssistant\startup.log`.
4. *(Optional)* Run **`windows\ADD_TO_STARTUP.bat`** to start ANA automatically when signing in to Windows.

---

## 3. First-Run Setup & Speech Models

- **Vosk Offline Model (~40 MB):** Open **Tray → Settings & Phone Link** and click **Download Offline Speech Model**. Required for `"Hey ANA"` wake-word detection and offline Vosk fallback.
- **Faster-Whisper Models (`tiny`, `base`, `small`, `medium`):** Downloaded automatically on first use and cached locally in `%LOCALAPPDATA%\AnaAssistant\models\whisper`. They are **not** re-downloaded on every launch.
  - `tiny` / `base`: Fast on ordinary CPU laptops.
  - `small`: Better accuracy, moderate CPU/RAM.
  - `medium`: High RAM/CPU usage; recommended only on capable hardware.
- **Language Selection:** Choose `auto`, `en` (English), `hi` (Hindi), `es`, `fr`, `de` in Settings. *(Note: Mixed Hinglish accuracy varies by Whisper model size and speaker accent.)*

---

## 4. Shortcuts & Usage

| Shortcut | Action |
|---|---|
| `Ctrl+Shift+A` | Listen for one **Voice Command** |
| `Ctrl+Shift+T` | **Type** a command |
| `Ctrl+Shift+D` | **Toggle Dictation** (start / stop & insert) |
| `Ctrl+Alt+Space` | **Hold-to-Dictate** (speak while holding, release to insert) |

### Dictation Modes & Cleanup
- **Clean Mode:** Applies sentence capitalization, conservative punctuation, whitespace cleanup, and optional filler-word removal (`um`, `uh`) locally without Ollama.
- **Exact Mode:** Preserves your spoken words as closely as possible.
- **Spoken Punctuation:** Say `"comma"`, `"period"` / `"full stop"`, `"question mark"`, `"exclamation mark"`, `"new line"`, or `"new paragraph"`.
- **Custom Vocabulary:** Open **Tray → Custom Vocabulary** to add, delete, import (`.txt`/`.json`), or export terms (e.g., `ANA`, `Notype`, `Faster-Whisper`, `Ollama`, project names).
- **Focus Safety:** By default, if the active window changes before insertion finishes, ANA aborts insertion safely instead of typing into the wrong app.

---

## 5. Optional Ollama Setup

1. Install Ollama from [ollama.com](https://ollama.com) and start it.
2. Pull a model, for example: `ollama pull llama3.2`
3. In ANA **Tray → Settings & Phone Link**, enable **Optional Ollama Local Brain**, select your model, and click **Test Ollama Connection**.

---

## 6. Android Companion & LAN Connection

- See `README_FIRST.txt` for Android Studio setup, permissions (`RECORD_AUDIO`, `POST_NOTIFICATIONS`, optional `SYSTEM_ALERT_WINDOW`), and offline Vosk model download.
- **LAN Pairing:** Enable **LAN Android Phone Bridge** in Windows Settings, note your PC IP, Port (`48251`), and 6-digit Pairing PIN, and enter them in Android Settings.
- **Voice Forwarding:** Say `"pc open youtube"` to run a command on Windows, or `"dictate on pc hello world"` to insert text into the active Windows app.
- **Android Limitation:** Standard Android apps cannot type directly into arbitrary third-party Android apps without an Android Input Method (IME) keyboard service; Android dictation forwarding targets your paired Windows PC.

---

## 7. Privacy & Security

- **Local-First:** Audio capture, wake-word detection, Vosk, and Faster-Whisper run locally on your PC. No cloud API key is required.
- **No Permanent Audio Storage:** Microphone audio is buffered in memory for transcription and not saved permanently by default.
- **Log Hygiene:** Diagnostic reports and startup logs do not record private dictated transcripts.
- **LAN Bridge:** Disabled by default, restricted to your local network, and protected by a 6-digit pairing PIN.

---

## 8. Diagnostics & Troubleshooting

- **System Diagnostics:** Open **Tray → System Diagnostics** to check Python version, dependencies, detected microphones, Vosk/Whisper model status, optional Ollama status, and LAN IPs.
- **No visible window:** ANA starts in the system tray (check hidden icons).
- **Text didn't insert into an elevated/admin app:** Windows UIPI blocks `SendInput` from non-admin apps into Administrator windows. Run target apps normally or run ANA with matching privileges.
- **Hotkey conflict:** Change dictation hotkeys in Settings; any registration error is shown in Settings.

---

## 9. Uninstallation

Run **`windows\UNINSTALL.bat`** to remove the Windows Startup shortcut, then close ANA from the tray, delete the repository folder, and optionally delete `%LOCALAPPDATA%\AnaAssistant`.

---

## 10. Automated Tests

From `windows/` (using Python 3.11 or 3.12):
```bat
python -m compileall -q .
python -m unittest -v test_ana
```
*(Note: Automated unit tests use mocked audio/Win32 backends and do not replace testing with a real microphone or physical Android device.)*
