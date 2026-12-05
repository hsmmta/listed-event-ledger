@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m app.local
) else (
  python -m app.local
)
if errorlevel 1 pause
