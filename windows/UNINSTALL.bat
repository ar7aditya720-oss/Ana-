@echo off
setlocal
set "STARTUP_LNK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Hey Assistant.lnk"
if exist "%STARTUP_LNK%" (
    del /f /q "%STARTUP_LNK%"
    echo Removed Windows Startup shortcut: %STARTUP_LNK%
) else (
    echo No Windows Startup shortcut found.
)
echo.
echo To completely remove ANA:
echo   1. Close ANA from the system tray (Quit Hey).
echo   2. Delete this project folder (including windows\.venv).
echo   3. Optionally delete user data and cached models at: %LOCALAPPDATA%\AnaAssistant
pause
