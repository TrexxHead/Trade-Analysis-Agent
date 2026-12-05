@echo off
REM Started at logon by the "Kora Sync Agent" task - runs the agent hidden.
cd /d "%~dp0"
if exist .venv\Scripts\pythonw.exe (set PYW=.venv\Scripts\pythonw.exe) else (set PYW=pythonw)
start "" /b %PYW% scripts\sync_agent.py >> sync_agent.log 2>&1
