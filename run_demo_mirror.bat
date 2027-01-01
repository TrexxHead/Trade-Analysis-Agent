@echo off
REM Reads your DEMO MT5 terminal (MT5_DEMO_PATH in .env) next to your live one, so
REM Kora analyses and journals both (trades are badged LIVE / DEMO). Leave running.
cd /d "%~dp0"
if exist .venv\Scripts\python.exe (set PY=.venv\Scripts\python.exe) else (set PY=python)
:loop
%PY% scripts\sync_agent.py --demo %*
echo Demo reader stopped - restarting in 30 seconds (close this window to stop)...
timeout /t 30 /nobreak >nul
goto loop
