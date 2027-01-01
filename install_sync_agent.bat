@echo off
REM Makes the Kora sync agent start by itself every time you log in to Windows
REM (hidden, no window). Logs go to sync_agent.log in this folder.
REM Run once. To remove:  schtasks /delete /tn "Kora Sync Agent" /f
cd /d "%~dp0"
where pythonw >nul 2>&1 || if not exist .venv\Scripts\pythonw.exe (echo Could not find pythonw.exe - is Python installed? & pause & exit /b 1)
schtasks /create /tn "Kora Sync Agent" /sc onlogon /rl limited /f /tr "\"%~dp0sync_agent_start.bat\""
if errorlevel 1 (echo Failed to create the task. & pause & exit /b 1)
schtasks /run /tn "Kora Sync Agent" >nul
echo.
echo Done. The sync agent is running now and will start at every logon.
echo Check it: open sync_agent.log in this folder, or the hub sidebar shows "synced just now".
pause
