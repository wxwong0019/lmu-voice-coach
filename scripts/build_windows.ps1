# Build a portable Windows exe. Run this on Windows from the repo root:
#   powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
$ErrorActionPreference = "Stop"
Set-Location (Resolve-Path (Join-Path $PSScriptRoot ".."))

python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
python -m pytest -q
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

python -m PyInstaller --noconfirm --clean --onefile --windowed --name LMUVoiceCoach `
  --hidden-import pyttsx3.drivers `
  --hidden-import pyttsx3.drivers.sapi5 `
  --collect-submodules pyttsx3 `
  --collect-submodules comtypes `
  lmu_voice_coach/__main__.py

New-Item -ItemType Directory -Force -Path dist | Out-Null
if (Test-Path dist/LMUVoiceCoach-windows.zip) {
  Remove-Item dist/LMUVoiceCoach-windows.zip
}
Compress-Archive -Path dist/LMUVoiceCoach.exe -DestinationPath dist/LMUVoiceCoach-windows.zip
Write-Host "Built dist/LMUVoiceCoach.exe and dist/LMUVoiceCoach-windows.zip"
