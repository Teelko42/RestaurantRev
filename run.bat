@echo off
REM Bella Vista Reservation Agent - one-command launcher (Windows, double-click or `run.bat`).
REM Creates the .venv and installs dependencies on first run, then starts the app.
setlocal
cd /d "%~dp0"

set "VENV_PY=.venv\Scripts\python.exe"

if not exist "%VENV_PY%" (
    echo Creating virtual environment .venv ...
    py -3 -m venv .venv 2>nul || python -m venv .venv
    if not exist "%VENV_PY%" (
        echo ERROR: could not create a virtual environment. Install Python 3.10+ ^(the "py" launcher or "python"^).
        exit /b 1
    )
    "%VENV_PY%" -m pip install --upgrade pip
    "%VENV_PY%" -m pip install -r requirements.txt
)

echo Starting Bella Vista at http://127.0.0.1:8000  (press Ctrl+C to stop)
"%VENV_PY%" app.py

endlocal
