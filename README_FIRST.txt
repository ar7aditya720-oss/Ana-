ANA — PERSONAL AI ASSISTANT
===========================

This project contains TWO native offline-first applications:
1) Windows laptop companion (Python, system tray, floating orb window, offline Vosk speech + double-clap + voice ID + PC app/folder launcher + adaptive ML command learner + optional LAN bridge)
2) Android phone app (Kotlin, glowing orb, floating overlay service, offline Vosk "Hey Ana" wake-word, double-clap activation, MFCC voice ID + BiometricPrompt, dynamic installed app launcher, adaptive ML command learner, APK build)

CORE PRINCIPLES
---------------
- Local-first and offline-capable (no compulsory API keys or cloud accounts).
- Privacy-focused microphone handling with explicit enable/disable and "Stop Mic" controls.
- Allow-listed local commands and safe app/folder launching (no arbitrary shell execution).

WINDOWS SETUP
-------------
1. Install Python 3.11+ (64-bit) from python.org.
2. Open Ana_Assistant_Project/windows and double-click INSTALL_AND_RUN.bat.
   (Creates .venv, installs requirements, and starts Ana in the system tray.)
3. To launch at Windows sign-in: run ADD_TO_STARTUP.bat or click "Enable Startup" in Settings.
4. Use Ctrl+Shift+A to listen. Press Ctrl+Shift+T to open the centered command text window; type a command and press Enter or Go. Right-click the tray icon for Show, Listen, Stop Listening, Type Command, Settings, or Quit. Ana does not activate or greet automatically at startup or unlock; wake mode requires “Hey Ana” or “Hey Assistant”.
5. In Settings, click "Download Offline Speech Model (~40 MB)" once to enable offline speech & "Hey Ana" wake-word detection.

ANDROID APK BUILD
-----------------
1. Open Android Studio and open the Ana_Assistant_Project/android folder.
2. Let Gradle sync (uses Gradle 9.1.0 + AGP 9.0.1).
3. Connect your phone with USB debugging and click Run, OR go to Build > Build Bundle(s) / APK(s) > Build APK(s).
4. Debug APK output: android/app/build/outputs/apk/debug/app-debug.apk
   (You can also run `.\gradlew.bat assembleDebug` from the android/ folder, or use .github/workflows/build-android-apk.yml.)

FIRST RUN ON ANDROID
--------------------
- Open Ana and grant microphone & notification permissions when prompted.
- Tap "Start listening" to speak, or tap the orb to reveal the typing fallback.
- Open "Settings & Model" to download the ~40 MB offline Vosk model for "Hey Ana" wake-word and offline speech.
- Toggle "Always-listening Hey Ana", "Double-clap activation", and "Floating Ana orb" as desired.
- Open "Voice ID" to enroll 4 voice samples for local speaker verification.
- On Samsung / Android phones, set Battery usage to Unrestricted in App Info for more reliable background listening.

SUPPORTED BUILT-IN COMMANDS
---------------------------
- Time & Date: "what time is it", "what's today's date"
- Search: "search google for <query>", "google <query>", "in youtube search <song>", "search youtube for <query>"
- Apps & Settings: "open youtube", "open whatsapp", "open email", "open chrome", "open camera", "open settings", "open wifi settings", "open bluetooth settings", "open calculator" (Windows), "open vs code" (Windows), "open notes"
- Dynamic Apps & Folders: "open <any installed app>" (Android & Windows) and "open <folder name>" like "open downloads" / "open desktop" (Windows)
- Device & Media: "battery status", "turn on flashlight" / "turn off flashlight" (Android), "play media" / "pause media", "next track", "previous track", "volume up" / "volume down" / "mute volume"
- Productivity: "create a reminder to <text>", "open notes"
- Adaptive ML Learner: Ana learns your phrasing and aliases locally in app-private storage (intent_model.json) to recognize repeated commands faster.
- Optional LAN Bridge: Enable in Settings on both devices (with pairing PIN) to send commands from Android to Windows using "pc <command>".
