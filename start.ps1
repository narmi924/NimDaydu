param([switch]$OpenPairing)
$ErrorActionPreference = 'Stop'
$projectDir = $PSScriptRoot
$serviceDir = Join-Path $projectDir 'local-service'
$pythonPath = Join-Path $serviceDir '.venv\Scripts\python.exe'
$stateDir = Join-Path $projectDir '.nimdaydu'
$env:PYTHONUTF8 = '1'
if (-not (Test-Path -LiteralPath $pythonPath)) { throw 'Run setup.ps1 first.' }
New-Item -ItemType Directory -Force -Path $stateDir | Out-Null
try { $health = Invoke-RestMethod 'http://127.0.0.1:8765/health' -TimeoutSec 2 } catch { $health = $null }
if ($health) {
    if ($health.app -ne 'NimDaydu') { throw 'Port 8765 is occupied by another application.' }
    if (-not $health.ready) { throw 'NimDaydu is running but its model is not ready. Read .nimdaydu/service.err.log, then stop and restart.' }
    Write-Host 'NimDaydu is already running.'
} else {
    # Give the service its own log handles so the desktop launcher's stderr pipe
    # closes when PowerShell exits, even while the service keeps running.
    $servicePid = @'
import subprocess
import sys
from pathlib import Path

service_dir, state_dir = map(Path, sys.argv[1:])
with (state_dir / "service.out.log").open("wb") as out, (state_dir / "service.err.log").open("wb") as err:
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "nimdaydu.app:app", "--host", "127.0.0.1",
         "--port", "8765", "--ws-max-size", "262144", "--no-access-log"],
        cwd=service_dir, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
        close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW,
    )
print(process.pid)
'@ | & $pythonPath - $serviceDir $stateDir
    if ($LASTEXITCODE -ne 0) { throw 'Could not launch the local service.' }
    $process = Get-Process -Id ([int]$servicePid) -ErrorAction SilentlyContinue
    if (-not $process) { throw 'Service exited. Read .nimdaydu/service.err.log.' }
    @{ pid = $process.Id; startTime = $process.StartTime.ToUniversalTime().ToString('o'); executable = $pythonPath } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $stateDir 'process.json') -Encoding utf8
    # Wait for the speech engine. The extension requests the translator separately.
    $deadline = (Get-Date).AddSeconds(90)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 300
        $process.Refresh()
        if ($process.HasExited) { throw 'Service exited. Read .nimdaydu/service.err.log.' }
        try { $health = Invoke-RestMethod 'http://127.0.0.1:8765/health' -TimeoutSec 1 } catch { continue }
        if ($health.app -eq 'NimDaydu' -and $health.ready) { break }
        if ($health.error) { throw $health.error }
    }
    if (-not $health.ready) { throw 'Service startup timed out. Read .nimdaydu/service.err.log.' }
    if ($health.processId) {
        $serverProcess = Get-Process -Id $health.processId
        @{ pid = $serverProcess.Id; startTime = $serverProcess.StartTime.ToUniversalTime().ToString('o'); executable = $serverProcess.Path } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $stateDir 'process.json') -Encoding utf8
    }
    Write-Host "NimDaydu is ready. Speech: $($health.model). Hy-MT2 loads on demand. Audio stays on this computer."
}
Write-Host 'The Chrome extension connects automatically. No pairing code is needed.'
if ($OpenPairing) { Start-Process 'http://127.0.0.1:8765/pairing' }
