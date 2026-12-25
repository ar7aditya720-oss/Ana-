@echo off
setlocal
cd /d "%~dp0"

set "LOG_DIR=%LOCALAPPDATA%\AnaAssistant"
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%"
set "INSTALL_LOG=%LOG_DIR%\install.log"
echo --- ANA Install %DATE% %TIME% --- > "%INSTALL_LOG%"

set "PY_CMD="
py -3.11 -c "import sys; assert sys.maxsize > 2**32" >nul 2>&1 && set "PY_CMD=py -3.11"
if not defined PY_CMD (py -3.12 -c "import sys; assert sys.maxsize > 2**32" >nul 2>&1 && set "PY_CMD=py -3.12")
if not defined PY_CMD (
    python -c "import sys; assert sys.maxsize > 2**32 and sys.version_info[:2] in ((3,11),(3,12))" >nul 2>&1 && set "PY_CMD=python"
)
if not defined PY_CMD (
    echo [ERROR] 64-bit Python 3.11 or 3.12 is required.
    echo Please install 64-bit Python 3.11 or 3.12 from https://www.python.org/downloads/ and check "Add Python to PATH".
    echo [ERROR] Supported Python 3.11/3.12 64-bit not found. >> "%INSTALL_LOG%"
    echo Log saved to: %INSTALL_LOG%
    pause
    exit /b 1
)

echo Using Python: %PY_CMD%
if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment in .venv ...
    %PY_CMD% -m venv .venv >> "%INSTALL_LOG%" 2>&1
    if errorlevel 1 goto :failed
)

".venv\Scripts\python.exe" -c "import sys; assert sys.version_info[:2] in ((3,11),(3,12))" >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Existing .venv uses an unsupported Python version.
    echo Rename .venv to .venv-old and run this installer again.
    echo [ERROR] Existing .venv has unsupported Python version. >> "%INSTALL_LOG%"
    pause
    exit /b 1
)

echo Installing/updating ANA dependencies (this may take a few minutes on first run)...
".venv\Scripts\python.exe" -m pip install --upgrade pip >> "%INSTALL_LOG%" 2>&1
".venv\Scripts\python.exe" -m pip install -r requirements.txt >> "%INSTALL_LOG%" 2>&1
if errorlevel 1 goto :failed

echo Verifying ANA modules...
".venv\Scripts\python.exe" -c "import requests, numpy, sounddevice, vosk, keyboard, pystray, PIL, psutil, faster_whisper; import config, audio_engine, stt_whisper, dictation, text_inserter, transcript_processor, vocabulary, diagnostics, commands_win, local_brain" >> "%INSTALL_LOG%" 2>&1
if errorlevel 1 goto :failed

echo.
echo [OK] ANA is installed and verified!
echo Starting ANA in the system tray...
start "" ".venv\Scripts\pythonw.exe" "%~dp0launch_ana.pyw"
echo.
echo Shortcuts:
echo   Ctrl+Shift+A : Voice Command
echo   Ctrl+Shift+T : Type Command
echo   Ctrl+Shift+D : Toggle Dictation
echo   Ctrl+Alt+Space : Hold-to-Dictate
echo.
echo Startup log : %LOG_DIR%\startup.log
echo Install log : %INSTALL_LOG%
pause
exit /b 0

:failed
echo.
echo [FAILED] ANA installation encountered an error.
echo Check the install log for exact details: %INSTALL_LOG%
pause
exit /b 1
