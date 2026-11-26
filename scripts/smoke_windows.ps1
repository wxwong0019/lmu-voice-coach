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

$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = $Exe
$psi.Arguments = "--version"
$psi.UseShellExecute = $false
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $true
$psi.CreateNoWindow = $true
$proc = New-Object System.Diagnostics.Process
$proc.StartInfo = $psi
[void]$proc.Start()
$stdoutTask = $proc.StandardOutput.ReadToEndAsync()
$stderrTask = $proc.StandardError.ReadToEndAsync()
if (-not $proc.WaitForExit(90000)) {
    try { $proc.Kill() } catch { }
    try { $proc.WaitForExit() } catch { }
    Write-Error "LMUVoiceCoach.exe --version did not exit within 90 seconds"
}
# The timed wait can return before redirected readers finish and ExitCode is set.
$proc.WaitForExit() | Out-Null
$stdout = $stdoutTask.GetAwaiter().GetResult()
$stderr = $stderrTask.GetAwaiter().GetResult()
if ($null -eq $stdout) { $stdout = "" }
if ($null -eq $stderr) { $stderr = "" }
$code = $proc.ExitCode

Write-Host "exit=$code"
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
if ($code -ne 0) {
    Write-Error "LMUVoiceCoach.exe --version exited $code"
}

Write-Host "Smoke test passed"
