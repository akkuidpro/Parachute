# Builds dist\Parachute\Parachute.exe. Run from C:\Parachute in PowerShell:
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1
# Add -RunTests to run the test suite first (developers only; off by default).
param([switch]$RunTests)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
function Step($what, [scriptblock]$cmd) {
    & $cmd
    if ($LASTEXITCODE -ne 0) {
        Write-Host ""
        Write-Host "BUILD FAILED at: $what. The old Parachute.exe was NOT replaced." -ForegroundColor Red
        Write-Host "Please send a photo of the red text above." -ForegroundColor Red
        exit 1
    }
}
Get-Process Parachute -ErrorAction SilentlyContinue | Stop-Process -Force
Step "installing packages" { .venv\Scripts\python -m pip install -q -r requirements-dev.txt }
if ($RunTests) { Step "tests" { .venv\Scripts\python -m pytest -q } }
Step "making the app" { .venv\Scripts\python -m PyInstaller --noconfirm --clean packaging\Parachute.spec }
Write-Host ""
Write-Host ("Done, built " + (Get-Date -Format "HH:mm") + ". Start Parachute with: dist\Parachute\Parachute.exe") -ForegroundColor Green
Write-Host "Tip: right-click Parachute.exe > Show more options > Send to > Desktop (create shortcut)."
