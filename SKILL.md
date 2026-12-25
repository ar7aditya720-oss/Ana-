---
name: ana
description: >-
  Local-first Windows voice assistant, app launcher, and Notype-inspired
  speech-to-text dictation engine. Works offline without Ollama or cloud APIs;
  supports Faster-Whisper, Vosk wake-word ("Hey ANA"), double-clap activation,
  active-app dictation with clipboard preservation, and optional Ollama AI.
---

# ANA — Local-First Personal Voice Assistant & Dictation Skill

ANA (`https://github.com/ar7aditya720-oss/Ana-`) gives AI agents and desktop users a local-first Windows automation, voice-command, and dictation runtime that works **without Ollama or cloud API keys**.

## Capabilities

1. **Deterministic Windows Automation (No LLM Required)**
   - Launch installed Windows Start Menu / UWP / per-user apps (`PcResourceIndex`).
   - Open user folders (`Downloads`, `Desktop`, `Documents`, etc.).
   - Search Google, YouTube, or Brave; control media playback and system volume; manage local SQLite memories and reminders.
2. **Offline Speech-to-Text & Activation**
   - **Faster-Whisper** (`tiny`, `base`, `small`, `medium`, CPU `int8` by default) for accurate utterance transcription.
   - **Vosk** (`vosk-model-small-en-us-0.15`) for lightweight offline `"Hey ANA"` / `"Hey Assistant"` wake-word detection and fallback STT.
   - **Double-Clap DSP** activation (`DoubleClapDetector`) on the shared 16 kHz microphone stream.
3. **Notype-Inspired Dictation Mode**
   - Strict separation between **Command Mode** and **Dictation Mode** (dictation never executes spoken commands).
   - **Toggle-to-Dictate** (`Ctrl+Shift+D`) and **Hold-to-Dictate** (`Ctrl+Alt+Space`).
   - Safe active-window text insertion (`TextInserter`) with clipboard preservation/restoration, focus-change abort, and Unicode `SendInput` typewriter mode.
   - Deterministic `clean` and `exact` transcript processing (`transcript_processor.py`) + local custom vocabulary (`vocabulary.py`).
4. **Optional Ollama Local AI & Android LAN Bridge**
   - Optional Ollama integration (`http://127.0.0.1:11434`) for natural-language intent planning; degrades gracefully when unavailable.
   - Opt-in PIN-authenticated TCP LAN bridge (`port 48251`) for Android companion commands and dictation.

## Setup (Windows, Python 3.11 or 3.12 64-bit)

```bat
cd windows
INSTALL_AND_RUN.bat
```

This creates `windows\.venv`, installs dependencies from `windows\requirements.txt`, verifies all modules, and starts ANA in the system tray.

## Agent CLI Usage

Run commands, diagnostics, or transcript cleanup directly from the `windows` directory using `.venv\Scripts\python.exe` (or `python`):

### 1. Run System Diagnostics
```powershell
cd windows
.\.venv\Scripts\python.exe -c "import config, diagnostics, local_brain, stt_whisper; cfg=config.load_config(); print(diagnostics.format_diagnostics_report(diagnostics.run_diagnostics(cfg, whisper_adapter=stt_whisper.FasterWhisperAdapter(), local_brain=local_brain.OllamaLocalBrain())))"
```

### 2. Execute an Allow-Listed Windows Command
```powershell
cd windows
.\.venv\Scripts\python.exe -c "import json, pc_index, intent_learner, commands_win; idx=pc_index.PcResourceIndex(); idx.ensure_indexed(); r=commands_win.WindowsCommandRouter(learner=intent_learner.AdaptiveIntentLearner(), pc_index=idx); print(json.dumps(r.execute('what time is it')))"
```

### 3. Format Dictation Transcript with Custom Vocabulary
```powershell
cd windows
.\.venv\Scripts\python.exe -c "import vocabulary, transcript_processor; v=vocabulary.VocabularyManager(); print(transcript_processor.process_transcript('um testing faster whisper comma period', mode='clean', remove_fillers=True, vocabulary=v))"
```

### 4. Send Command or Dictation over LAN Bridge (when enabled)
```powershell
cd windows
.\.venv\Scripts\python.exe -c "import json, socket; s=socket.create_connection(('127.0.0.1', 48251), 3); s.sendall((json.dumps({'token':'<PIN>','type':'command','text':'what time is it'})+'\n').encode()); print(s.recv(4096).decode()); s.close()"
```

## Verification

```powershell
python -m compileall -q windows
cd windows
python -m unittest -v test_ana
```

## Privacy & Safety Rules
- **Local-first:** No mandatory cloud transcription or paid API keys.
- **No permanent audio storage:** Audio is buffered in memory only during capture.
- **Strict allow-listing:** Voice commands never execute arbitrary shell strings.
- **Clipboard safety:** Original clipboard text is preserved and restored after clipboard-based dictation insertion.
