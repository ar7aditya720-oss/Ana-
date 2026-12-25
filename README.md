# ANA — Local-first personal assistant

ANA includes a Windows desktop assistant and an Android companion. Built-in automation works without Ollama or an API key. Local AI is optional.

## Windows quick start

1. Install **64-bit Python 3.11 or 3.12** from python.org with the Python launcher.
2. Download the project and extract the entire ZIP (or clone the repository).
3. Open `windows` and run `INSTALL_AND_RUN.bat`. Internet is needed for dependencies and first-time model downloads.
4. Look in the system tray (including hidden icons). ANA starts hidden, not as a normal window.
5. Press **Ctrl+Shift+T** to type a command. Open Settings from the tray and download the offline Vosk speech model for voice input. Press **Ctrl+Shift+A** to listen.
6. To use hands-free activation, enable **Hey Ana** in Settings after downloading the Vosk model. Say “Hey Ana” or “Hey Assistant”, then speak your command. Wake listening is off by default. Double-clap is separately configurable.

## Automation vs AI

| Setup | What works |
| --- | --- |
| No Ollama | Built-in commands: apps, folders, searches, time, date and supported media controls; typed and voice input (voice needs speech model and microphone). |
| Ollama running with a model | Built-in commands plus optional natural-language intent planning and AI chat replies. |
| Ollama missing, stopped or no models | Built-in commands remain available; AI replies require a working local model. |

To enable AI, install Ollama separately, start its service, download a model (for example `ollama pull llama3.2`), and select the installed model in ANA Settings. Check `ollama list` and enable the local AI brain in Settings. Model speed and memory requirements vary by PC. Ollama is not required for basic automation.

Examples: “open downloads”, “what time is it”, “search YouTube for jazz”. Availability of apps depends on the PC.

## Optional Windows sign-in

After setup, run `windows\\ADD_TO_STARTUP.bat` to create a startup shortcut. Remove the Hey Assistant shortcut from the Windows Startup folder to disable it. Sign-in launch does not enable microphone listening by itself.

## Troubleshooting

- No visible window: check hidden tray icons; ANA starts hidden.
- No voice: download the Vosk model in Settings, check Windows microphone permissions and selected input device, then try Ctrl+Shift+A.
- First Whisper transcription may download model weights and take longer. Whisper uses CPU; Vosk is the fallback. Initial downloads require internet.
- Startup failure: inspect `%LOCALAPPDATA%\\AnaAssistant\\startup.log` (paste into File Explorer or open with Notepad). Run the installer in CMD to see dependency errors.
- Existing incompatible environment: rename `windows\\.venv` to `.venv-old` and rerun the installer with supported Python installed.
- AI unavailable: check `ollama list`, the Ollama service, and the selected model. Automation does not require AI.
- Windows hardware, microphones and installed apps vary; compatibility is not guaranteed on every PC. Test on your machine before enabling sign-in or wake listening.

## Android companion

See `README_FIRST.txt` for Android Studio build, permissions, offline model setup and optional LAN pairing. Android is separate from the Windows installer. LAN sync is opt-in and intended for a trusted local network.

## Development

From `windows`, after installation, run `.venv\\Scripts\\python.exe -m unittest test_ana`. Tests do not replace real microphone and Windows sign-in testing. No cloud API key is required for core automation.
