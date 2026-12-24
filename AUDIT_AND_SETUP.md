# ANA audit, fixes, and setup

## Current architecture

- **Windows app:** `windows/ana.pyw` owns the tray/orb UI and session callbacks. `audio_engine.py` shares one 16 kHz mono input stream between the Vosk wake recognizer, command capture, and clap detector. Full command audio is optionally re-transcribed by Faster-Whisper CPU INT8 when that optional package/model is available. `commands_win.py` routes local commands; only unmatched requests go to `local_brain.py` and local Ollama. `lan_sync.py` is a separate optional TCP command bridge.
- **Android app:** `MainActivity.kt` hosts the existing HTML/orb UI and uses Android `SpeechRecognizer` for foreground manual speech. `AnaForegroundService.kt` hosts `WakeWordEngine.kt`, which owns one 16 kHz `AudioRecord` stream for offline Vosk wake detection, command capture, and clap detection. `CommandRouter.kt` handles Android local commands. Android does not call Ollama directly. A user-entered `pc ...` command uses `LanSyncBridge.kt` to reach the Windows Python bridge on its configurable private LAN address and port, authenticated with the shared pairing PIN.
- **State and overlay:** Android uses `AnaStateBus` and a service-owned `FloatingOrbController`; Windows coordinates state in `ana.pyw` and protects process startup with a named mutex. Existing orb assets and UI sources were not redesigned.
- **Storage/config:** Windows settings and model data are in `%LOCALAPPDATA%\AnaAssistant`; Android settings are app-private `SharedPreferences`; Vosk model is downloaded only through the existing settings flow. The repository contains no `.git` directory and has no root `AGENTS.md` at the time of this audit.

## Audit findings and implemented fixes

- **Speech endpointing (partially fixed):** Both Windows and Android previously submitted as soon as Vosk returned one finalized segment, which can happen during a short pause inside a sentence. They now retain finalized segments and continue recording until configurable silence or the maximum capture duration. Defaults are a 1,000 ms silence window, 15 seconds maximum, and an RMS voice threshold of 250. Android values are persisted in app preferences; Windows values are in `config.py` defaults and can be changed in `%LOCALAPPDATA%\AnaAssistant\config.json`. Real microphone accuracy still needs device testing.
- **Whisper model-load fanout (fixed):** Windows previously started a daemon thread to load Faster-Whisper every time the listener loop restarted. The adapter already lazy-loads and protects its model with a lock; the redundant thread creation was removed. The Windows installer does not install Faster-Whisper or its model, so it is optional and Vosk remains the fallback.
- **Repeated side effects from speech alternatives (fixed):** Android previously called the side-effecting command router for multiple speech hypotheses from one utterance. It now routes the top hypothesis once.
- **Empty-capture retry loop (fixed):** Android no longer immediately opens another capture after an empty/noise-only turn. The user can tap Speak again.
- **Overlapping activation sessions (guarded):** Windows and Android now ignore a second wake/clap activation during the current 60-second interaction session, preventing the shared detectors from opening overlapping turns.
- **Ollama latency (partially fixed):** The configured model remains selected and receives `keep_alive: 10m`. One utterance now tries only its selected/preferred model rather than up to three installed models; connection and response timeouts are separated, and concurrent planner calls are rejected while a request is running. The existing call is still synchronous and non-streaming; progressive output and measured cold/warm performance have not been verified.
- **Local command router (working):** Windows and Android already route common time/date, app launch, settings, search, media, and volume commands locally. Windows sends unmatched requests to local Ollama; Android has no Ollama integration and continues local commands offline.
- **Automatic activation (fixed in source):** Windows no longer activates on startup or unlock. Wake matching on both platforms now requires the complete “hey ana” or “hey assistant” phrase; “hey” and “hey hey” alone are rejected. Double-clap remains an explicit optional activation trigger. Validate false activations with the target microphones before enabling persistent wake detection.
- **Text command window (available):** Windows opens its centered command entry with `Ctrl+Shift+T` or tray > Type Command; Enter or Go submits once through the existing router. Android already has a command text bar on its main screen and a text field in the expanded floating orb.
- **Overlay/TTS/service (partially audited):** Android overlay `show()` prevents a second attached root, `hide()` removes it and its state listener, and background mic is hosted by a microphone foreground service. The service and foreground activity each own a TTS engine; physical overlap behavior and OEM lifecycle behavior require device testing. Windows owns one audio engine and one TTS worker queue; physical audio recovery and UI responsiveness need live testing.
- **LAN bridge (existing, not Ollama):** Android settings configure Windows private IP, port, and shared PIN. Windows binds its bridge on all interfaces only when enabled, and the Settings UI offers an optional inbound firewall rule. Do not expose that port or Ollama to the public internet. Android-to-Windows general LLM chat is not implemented: the existing bridge sends allow-listed commands to the Windows command router.
- **Voice identity (limitation):** The project has local MFCC voice profiles, but its own security note correctly says this is a convenience layer and not secure speaker verification. Android sensitive profile deletion uses `BiometricPrompt`/device credentials. Do not rely on MFCC voice matching as authentication for sensitive actions.

## Voice recognition update (feature/notype-inspired-stt)

- The Windows requirements now install Faster-Whisper instead of leaving ANA's configured Whisper path as an optional missing dependency.
- Windows command capture still uses the existing shared microphone stream. Vosk remains responsible for wake-word detection and supplies the fallback transcript; no second microphone stream or Notype application is introduced.
- Faster-Whisper uses CPU INT8, conservative decoding settings, automatic language detection by default, and can be pinned to a language with `whisper_language` in `%LOCALAPPDATA%\\AnaAssistant\\config.json` (for example `en` or `hi`). This is recognition, not a guarantee of perfect Hinglish transcription.
- The audio engine records which transcription path was used in `last_stt_status`; surfacing this status in the Settings UI is still pending.
- This is the first recognition reliability phase, not the full Notype dictation feature. Active-app text insertion, dictation/command mode separation, vocabulary editing, and transcript cleanup are not yet integrated. They should be implemented as a separate opt-in dictation mode so dictated sentences never enter ANA's command router.

## Windows setup

1. Install 64-bit Python 3.11 or newer and install Ollama separately. Pull the configured model only if it is not already installed; the app does not download an LLM model.
2. Run `windows/INSTALL_AND_RUN.bat`. This creates `windows/.venv`, installs `windows/requirements.txt`, and launches `ana.pyw` in the tray.
3. In tray Settings, download the existing Vosk small English model for offline wake detection and Vosk fallback transcription. Enable wake listening only after the model is ready; it now requires “Hey Ana” or “Hey Assistant”. Windows no longer activates on startup or unlock.
4. Ollama is addressed locally at `http://127.0.0.1:11434`; the configured model name defaults to `llama3.2:latest` in `config.py` and can be changed in `%LOCALAPPDATA%\AnaAssistant\config.json`. Requests ask Ollama to keep the selected model warm for ten minutes. No LAN Ollama listener is configured.
5. For Android pairing, enable “LAN Android Phone Bridge” in Windows Settings, then copy the displayed PC IP and pairing PIN into Android Settings. Enable the Windows firewall rule only if the private-network connection is blocked; accept the Windows UAC prompt.
6. `capture_silence_ms`, `capture_max_seconds`, and `capture_voice_threshold` can be adjusted in `%LOCALAPPDATA%\AnaAssistant\config.json` (defaults: 1000 ms, 15 s, 250 RMS).

## Android setup/build

1. Open `android/` in Android Studio, allow the configured Gradle/Android plugin versions to sync, then build `app` > `assembleDebug` or run `.\gradlew.bat assembleDebug` from `android/`.
2. Install `android/app/build/outputs/apk/debug/app-debug.apk` on the phone. Grant microphone permission for speech and notification permission for background listening. Grant “Display over other apps” only when enabling the floating orb.
3. Download the existing Vosk model in Settings for offline wake detection/background Vosk command capture. Manual foreground speech uses the Android platform speech recognizer and may depend on the device's installed recognition service.
4. To pair with Windows, enable the LAN bridge in both apps. Enter the private IP shown by Windows, port `48251` (unless changed in Windows config), and the same PIN. Use `pc <command>` for Windows-routed commands. The PC must be awake and both devices must be on a reachable private network.
5. Background microphone operation is governed by Android and OEM restrictions; keep Ana's foreground notification visible and allow unrestricted battery use if the phone's OS otherwise stops it.

## Verification status

- **Passed before this follow-up:** 6 selected Windows unit tests and Python syntax checks. Re-run the wake matcher tests after changing the accepted phrase set.
- **Passed:** Python syntax compilation for `audio_engine.py`, `config.py`, and `local_brain.py`.
- **Not completed:** Full Windows test suite. It stalled in `test_close_never_opens_app` after the first two tests in this environment; it was interrupted.
- **Not completed:** Android Gradle unit tests and APK rebuild. The Gradle wrapper invocation produced no output and stalled; it was interrupted. The repository's pre-existing debug APK is dated Dec 12, 2026 and does not verify the current edits.
- **Not tested:** Physical microphone capture, wake-word false-positive/false-negative rate, TTS feedback, actual LAN pairing, Wi-Fi loss/recovery, Windows Ollama cold/warm latency, permission-denied handling, overlay auto-hide on a phone, or OEM background service behavior. No actual device or emulator test is claimed.

## Remaining limitations

- Vosk grammar matching still treats the single word “hey” as activation; reliable phrase-only activation needs tuning with actual recorded device conditions or a dedicated wake model.
- Windows and Android capture thresholds are defaults rather than exposed user-facing controls. Windows can edit its config file; Android preference values currently use defaults unless changed internally.
- Windows Ollama planning remains synchronous and uses `stream: false`; end-to-end latency and UI impact have not been measured.
- This checkout does not currently provide verified physical-device access or a successful rebuild after the source changes. Rebuild and test on Android Studio/phone, and rerun the complete Windows suite on the target laptop before treating wake accuracy and lifecycle behavior as complete.
