@echo off
REM Mirrors your MT5 account to the Kora cloud server. Leave this window open
REM (or install it to start at logon: see docs\cloud_setup.md, step 7).
cd /d "%~dp0"
if exist .venv\Scripts\python.exe (set PY=.venv\Scripts\python.exe) else (set PY=python)
:loop
%PY% scripts\sync_agent.py %*
echo Sync agent stopped - restarting in 30 seconds (close this window to stop)...
timeout /t 30 /nobreak >nul
goto loop
