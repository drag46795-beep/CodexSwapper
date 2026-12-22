param(
    [string]$Name = "CodexSwapper"
)

$ErrorActionPreference = "Stop"

Write-Host "Building $Name.exe..." -ForegroundColor Cyan
python -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name $Name `
    --icon "app_icon.ico" `
    --add-data "ui;ui" `
    --add-data "app_icon.ico;." `
    --add-data "app_icon.png;." `
    --collect-all webview `
    --collect-all pythonnet `
    --collect-all clr_loader `
    "main.py"

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE"
}

Write-Host "Done: dist\$Name.exe" -ForegroundColor Green
