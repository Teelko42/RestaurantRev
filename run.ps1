# Bella Vista Reservation Agent — one-command launcher (Windows PowerShell).
# Usage:  .\run.ps1
# Creates the .venv and installs dependencies on first run, then starts the app.
# Honors BV_HOST / BV_PORT / RESTAURANT_TIMEZONE / BV_DB_PATH env vars if set.

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$venvPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $venvPy)) {
    Write-Host "Creating virtual environment (.venv)..." -ForegroundColor Cyan
    if (Get-Command py -ErrorAction SilentlyContinue) {
        py -3 -m venv .venv
    }
    elseif (Get-Command python -ErrorAction SilentlyContinue) {
        python -m venv .venv
    }
    elseif (Get-Command python3 -ErrorAction SilentlyContinue) {
        python3 -m venv .venv
    }
    else {
        throw "No Python interpreter found. Install Python 3.10+ (the 'py' launcher or 'python')."
    }
    & $venvPy -m pip install --upgrade pip
    & $venvPy -m pip install -r requirements.txt
}
else {
    # Make sure runtime deps are present (cheap import check).
    & $venvPy -c "import fastapi, uvicorn, pydantic, zoneinfo" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Installing dependencies..." -ForegroundColor Cyan
        & $venvPy -m pip install -r requirements.txt
    }
}

# --- Pre-flight: make sure the listen port is free --------------------------
# Resolve the same host/port the app will use (see app/config.py from_env).
$bvHost = if ($env:BV_HOST) { $env:BV_HOST } else { "127.0.0.1" }
$bvPort = if ($env:BV_PORT) { [int]$env:BV_PORT } else { 8000 }

$listener = Get-NetTCPConnection -LocalPort $bvPort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($listener) {
    $ownerPid = $listener.OwningProcess
    $proc = Get-Process -Id $ownerPid -ErrorAction SilentlyContinue
    $cmdLine = (Get-CimInstance Win32_Process -Filter "ProcessId = $ownerPid" -ErrorAction SilentlyContinue).CommandLine

    # A stale instance of *this* app = a python process whose command line runs app.py.
    $isOurApp = $proc -and $proc.ProcessName -eq "python" -and $cmdLine -match "app\.py"

    if ($isOurApp) {
        Write-Host "Port $bvPort is held by a stale Bella Vista instance (PID $ownerPid). Stopping it..." -ForegroundColor Yellow
        Stop-Process -Id $ownerPid -Force
        # Wait (up to ~4s) for the OS to release the socket before we rebind.
        for ($i = 0; $i -lt 20 -and (Get-NetTCPConnection -LocalPort $bvPort -State Listen -ErrorAction SilentlyContinue); $i++) {
            Start-Sleep -Milliseconds 200
        }
        if (Get-NetTCPConnection -LocalPort $bvPort -State Listen -ErrorAction SilentlyContinue) {
            throw "Port $bvPort is still in use after stopping PID $ownerPid. Free it manually and retry."
        }
        Write-Host "Port $bvPort is free." -ForegroundColor Green
    }
    else {
        Write-Host "Port $bvPort is already in use by PID $ownerPid ($($proc.ProcessName)): $cmdLine" -ForegroundColor Red
        throw "Port $bvPort is busy and not a Bella Vista instance. Stop that process or set BV_PORT to a free port, then retry."
    }
}

Write-Host "Starting Bella Vista at http://${bvHost}:${bvPort}  (press Ctrl+C to stop)" -ForegroundColor Green
& $venvPy app.py
