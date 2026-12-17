@echo off
setlocal
cd /d "%~dp0backend" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
  echo Missing backend virtual environment. See backend\README.md.
  pause
  exit /b 1
)
echo Local player: http://127.0.0.1:8012/
echo Keep this window open while watching. Press Ctrl+C to stop.
set "MAINTENANCE_ENABLED=false"
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8012 --no-access-log
if errorlevel 1 pause
