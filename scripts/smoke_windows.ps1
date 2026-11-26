# Run the built exe with --version. Fail if it hangs, exits non-zero, or
# prints a traceback. Used by the windows-latest job.
param(
    [Parameter(Mandatory = $true)]
    [string]$Exe,
    [string]$Arguments = "--version",
    [string]$Require = ""
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path -LiteralPath $Exe)) {
    Write-Error "Executable not found: $Exe"
}

$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = $Exe
$psi.Arguments = $Arguments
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
    Write-Error "LMUVoiceCoach.exe $Arguments did not exit within 90 seconds"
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
    Write-Error "LMUVoiceCoach.exe $Arguments printed a traceback"
}
if ($code -ne 0) {
    Write-Error "LMUVoiceCoach.exe $Arguments exited $code"
}
if ($Require -and ($combined -notmatch $Require)) {
    Write-Error "LMUVoiceCoach.exe $Arguments did not report: $Require"
}
if ($Arguments -match "test-voice") {
    if ($combined -notmatch "spoke (\d+) chars in (\d+) ms") {
        Write-Error "LMUVoiceCoach.exe --test-voice did not report a Speak duration"
    }
    $spokenMs = [int]$Matches[2]
    if ($spokenMs -le 300) {
        Write-Error "LMUVoiceCoach.exe --test-voice Speak took $spokenMs ms; real audio must take more than 300 ms"
    }
    if ($combined -notmatch "Speak returned") {
        Write-Error "LMUVoiceCoach.exe --test-voice did not report Speak's return value"
    }
}

Write-Host "Smoke test passed"
