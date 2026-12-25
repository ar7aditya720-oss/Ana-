@echo off
cd /d "%~dp0"
set "PY_CMD="
py -3.11 --version >nul 2>&1 && set "PY_CMD=py -3.11"
if not defined PY_CMD (py -3 --version >nul 2>&1 && set "PY_CMD=py -3")
if not defined PY_CMD (python --version >nul 2>&1 && set "PY_CMD=python")
if not defined PY_CMD (
    echo Python 3.11+ was not found. Please install Python 3 from python.org.
    pause
    exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
    %PY_CMD% -m venv --system-site-packages .venv
)
call .venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt
echo.
echo Stopping any previous Hey instance...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*ana.pyw*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
echo Hey setup complete. Starting Hey...
start "" .venv\Scripts\pythonw.exe launch_ana.pyw
echo Launch requested. Check the system tray. Press Ctrl+Shift+A to listen.
echo Startup log: %LOCALAPPDATA%\AnaAssistant\startup.log
pause
