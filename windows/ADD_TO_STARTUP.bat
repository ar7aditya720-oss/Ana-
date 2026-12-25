@echo off
set "TARGET=%~dp0.venv\Scripts\pythonw.exe"
set "SCRIPT=%~dp0launch_ana.pyw"
set "STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%STARTUP%\Hey Assistant.lnk'); $s.TargetPath='%TARGET%'; $s.Arguments='\"%SCRIPT%\"'; $s.WorkingDirectory='%~dp0'; if (Test-Path '%~dp0hey_logo.ico') { $s.IconLocation='%~dp0hey_logo.ico' }; $s.Save()"
echo Ana will launch when you sign in to Windows.
pause
