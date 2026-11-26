# Run the built exe with --version. Fail if it hangs, exits non-zero, or
# prints a traceback. Used by the windows-latest job.
param(
    [Parameter(Mandatory = $true)]
    [string]$Exe
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path -LiteralPath $Exe)) {
    Write-Error "Executable not found: $Exe"
}

$out = Join-Path $env:TEMP "lmu-voice-coach-smoke-out.txt"
$err = Join-Path $env:TEMP "lmu-voice-coach-smoke-err.txt"
Remove-Item -LiteralPath $out, $err -ErrorAction SilentlyContinue

$proc = Start-Process -FilePath $Exe -ArgumentList "--version" -PassThru -WindowStyle Hidden -RedirectStandardOutput $out -RedirectStandardError $err
if (-not $proc.WaitForExit(90000)) {
    try { $proc.Kill() } catch { }
    Write-Error "LMUVoiceCoach.exe --version did not exit within 90 seconds"
}
$proc.Refresh()
if ($null -eq $proc.ExitCode) {
    Write-Error "LMUVoiceCoach.exe --version did not report an exit code"
}

$stdout = ""
$stderr = ""
if (Test-Path -LiteralPath $out) {
    $stdout = Get-Content -Raw -LiteralPath $out -ErrorAction SilentlyContinue
}
if (Test-Path -LiteralPath $err) {
    $stderr = Get-Content -Raw -LiteralPath $err -ErrorAction SilentlyContinue
}
if ($null -eq $stdout) { $stdout = "" }
if ($null -eq $stderr) { $stderr = "" }

Write-Host "exit=$($proc.ExitCode)"
if ($stdout) {
    Write-Host "stdout:"
    Write-Host $stdout
}
if ($stderr) {
    Write-Host "stderr:"
    Write-Host $stderr
}

$combined = "$stdout`n$stderr"
if ($combined -match "Traceback \(most recent call last\)") {
    Write-Error "LMUVoiceCoach.exe --version printed a traceback"
}
if ($proc.ExitCode -ne 0) {
    Write-Error "LMUVoiceCoach.exe --version exited $($proc.ExitCode)"
}

Write-Host "Smoke test passed"
