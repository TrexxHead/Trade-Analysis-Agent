@echo off
REM Makes MT5, Kora and the dashboard start by themselves when you log in to Windows.
cd /d "%~dp0"
if exist .venv\Scripts\python.exe (set PY=.venv\Scripts\python.exe) else (set PY=python)
%PY% scripts\install_autostart.py %*
pause
