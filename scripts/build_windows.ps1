# Build a portable Windows exe. Run this on Windows from the repo root:
#   powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
$ErrorActionPreference = "Stop"
Set-Location (Resolve-Path (Join-Path $PSScriptRoot ".."))

python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
python -m pip install "pywin32>=306"
python -m pytest -q
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

# Entry is run_coach.py via LMUVoiceCoach.spec. Do not point PyInstaller at
# lmu_voice_coach/__main__.py: relative imports crash in a frozen exe.
python -m PyInstaller --noconfirm --clean LMUVoiceCoach.spec

New-Item -ItemType Directory -Force -Path dist | Out-Null
if (Test-Path dist/LMUVoiceCoach-windows.zip) {
  Remove-Item dist/LMUVoiceCoach-windows.zip
}
Compress-Archive -Path dist/LMUVoiceCoach.exe -DestinationPath dist/LMUVoiceCoach-windows.zip
Write-Host "Built dist/LMUVoiceCoach.exe and dist/LMUVoiceCoach-windows.zip"
