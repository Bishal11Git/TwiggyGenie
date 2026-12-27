@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -m venv .venv
  if errorlevel 1 goto error
  .venv\Scripts\python.exe -m pip install -r requirements.txt
  if errorlevel 1 goto error
)
echo Open http://localhost:8000 in your browser.
.venv\Scripts\python.exe -m uvicorn twiggy.app:app --host 127.0.0.1 --port 8000
exit /b
:error
echo Setup failed. Install Python 3.11+ and run this file again.
pause
