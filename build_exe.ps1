# Build LtcMtcBridge.exe via PyInstaller. Run from the project root.
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Definition
$py = Join-Path $here ".venv\Scripts\python.exe"

if (-not (Test-Path $py)) {
    Write-Error "Virtual env not found at $py. Run: python -m venv .venv ; .\.venv\Scripts\pip install -r requirements.txt pyinstaller"
}

$iconPath = Join-Path $here "icon.ico"
$iconArgs = @()
if (Test-Path $iconPath) {
    $iconArgs = @("--icon", $iconPath, "--add-data", "$iconPath;.")
}

& $py -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name "LtcMtcBridge" `
    --collect-binaries sounddevice `
    --collect-data sounddevice `
    @iconArgs `
    (Join-Path $here "app.py")

Write-Host ""
Write-Host "Built: $(Join-Path $here 'dist\LtcMtcBridge.exe')"
