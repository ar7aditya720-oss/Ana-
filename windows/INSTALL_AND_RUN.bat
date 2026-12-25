@echo off
setlocal
cd /d "%~dp0"
set "PY_CMD="
py -3.11 -c "import sys; assert sys.maxsize > 2**32" >nul 2>&1 && set "PY_CMD=py -3.11"
if not defined PY_CMD (py -3.12 -c "import sys; assert sys.maxsize > 2**32" >nul 2>&1 && set "PY_CMD=py -3.12")
if not defined PY_CMD (
    echo Install 64-bit Python 3.11 or 3.12 from python.org, then run again.
    pause
    exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
    %PY_CMD% -m venv .venv
    if errorlevel 1 goto :failed
)
".venv\Scripts\python.exe" -c "import sys; assert sys.version_info[:2] in ((3,11),(3,12))" >nul 2>&1
if errorlevel 1 (
    echo Existing .venv uses an unsupported Python version.
    echo Rename .venv to .venv-old and run this installer again.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :failed
".venv\Scripts\python.exe" -c "import requests, numpy, sounddevice, vosk, keyboard, pystray, PIL, psutil"
if errorlevel 1 goto :failed
echo Starting ANA. Look for its icon in the system tray.
start "" ".venv\Scripts\pythonw.exe" "%~dp0launch_ana.pyw"
echo Press Ctrl+Shift+T for typed commands or Ctrl+Shift+A for voice.
echo Startup log: %LOCALAPPDATA%\AnaAssistant\startup.log
pause
exit /b 0
:failed
echo Setup failed. Review the error above before trying again.
pause
exit /b 1
