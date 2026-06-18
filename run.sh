#!/usr/bin/env bash
# Bella Vista Reservation Agent — one-command launcher (macOS / Linux).
# Usage:  ./run.sh
# Creates the .venv and installs dependencies on first run, then starts the app.
set -euo pipefail
cd "$(dirname "$0")"

VENV_PY=".venv/bin/python"

if [ ! -x "$VENV_PY" ]; then
    echo "Creating virtual environment (.venv)..."
    if command -v python3 >/dev/null 2>&1; then
        python3 -m venv .venv
    elif command -v python >/dev/null 2>&1; then
        python -m venv .venv
    else
        echo "ERROR: no Python interpreter found. Install Python 3.10+." >&2
        exit 1
    fi
    "$VENV_PY" -m pip install --upgrade pip
    "$VENV_PY" -m pip install -r requirements.txt
fi

echo "Starting Bella Vista at http://127.0.0.1:8000 (press Ctrl+C to stop)"
exec "$VENV_PY" app.py
