@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
cd /d "F:\science yjs\work\ZFJB\backend"
if not exist "logs" mkdir "logs"
"D:\software\anaconda3\python.exe" "db\daily_update.py" >> "logs\daily_update.log" 2>&1
exit /b %ERRORLEVEL%