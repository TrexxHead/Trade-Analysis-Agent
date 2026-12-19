@echo off
REM One-click update: stops Kora, downloads the latest version, installs anything
REM new and starts Kora again. Your .env and data\trades.db are never touched.
REM If the updates have been merged into main on GitHub, change BRANCH to main.
set BRANCH=claude/nifty-cerf-oqqv2t
REM runs from a temporary copy, because git replaces this file while updating
if not "%~1"=="--run" (copy /y "%~f0" "%TEMP%\kora_update.bat" >nul & call "%TEMP%\kora_update.bat" --run "%~dp0" & exit /b)
cd /d "%~2"
if exist .venv\Scripts\python.exe (set PY=.venv\Scripts\python.exe) else (set PY=python)
echo Stopping Kora...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'run_kora\.py|run_dashboard\.py|sync_agent\.py' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
echo Downloading the latest Kora...
git fetch origin %BRANCH% || goto fail
git checkout %BRANCH% || goto fail
git pull --ff-only origin %BRANCH% || goto fail
echo Installing anything new...
%PY% -m pip install -r requirements.txt -q
echo Starting Kora...
start "" /min cmd /c run_kora.bat
start "" /min cmd /c run_dashboard.bat
%PY% -c "import os,dotenv; dotenv.load_dotenv(); raise SystemExit(0 if os.environ.get('MT5_DEMO_PATH') else 1)" && start "Kora demo reader" /min run_demo_mirror.bat
echo.
echo Kora is updated and running. Open http://127.0.0.1:5000
git log --oneline -1
pause
exit /b 0
:fail
echo.
echo The update could not be downloaded. If git mentions local changes, send the message to Claude.
pause
exit /b 1
