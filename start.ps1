param([switch]$OpenPairing)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'scripts\WindowsText.ps1')
$projectDir = $PSScriptRoot
$serviceDir = Join-Path $projectDir 'local-service'
$pythonPath = Join-Path $serviceDir '.venv\Scripts\python.exe'
$stateDir = Join-Path $projectDir '.nimdaydu'
$env:PYTHONUTF8 = '1'
if (-not (Test-Path -LiteralPath $pythonPath)) { throw (Get-WindowsText 'Run setup.ps1 first.' '请先运行 setup.ps1。') }
New-Item -ItemType Directory -Force -Path $stateDir | Out-Null
try { $health = Invoke-RestMethod 'http://127.0.0.1:8765/health' -TimeoutSec 2 } catch { $health = $null }
if ($health) {
    if ($health.app -ne 'NimDaydu') { throw (Get-WindowsText 'Port 8765 is occupied by another application.' '端口 8765 已被其他程序占用。') }
    if (-not $health.ready) { throw (Get-WindowsText 'The model is not ready. Check .nimdaydu/service.err.log, then stop and restart NimDaydu.' '模型尚未就绪。请查看 .nimdaydu/service.err.log，然后关闭并重新启动 NimDaydu。') }
    Write-Host (Get-WindowsText 'NimDaydu is already running.' 'NimDaydu 已在运行。')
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
    if ($LASTEXITCODE -ne 0) { throw (Get-WindowsText 'Could not launch the local service.' '无法启动本机字幕服务。') }
    $exited = Get-WindowsText 'Service exited. Read .nimdaydu/service.err.log.' '服务已退出。请查看 .nimdaydu/service.err.log。'
    $process = Get-Process -Id ([int]$servicePid) -ErrorAction SilentlyContinue
    if (-not $process) { throw $exited }
    @{ pid = $process.Id; startTime = $process.StartTime.ToUniversalTime().ToString('o'); executable = $pythonPath } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $stateDir 'process.json') -Encoding utf8
    # Wait for the speech engine. The extension requests the translator separately.
    $deadline = (Get-Date).AddSeconds(90)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 300
        $process.Refresh()
        if ($process.HasExited) { throw $exited }
        try { $health = Invoke-RestMethod 'http://127.0.0.1:8765/health' -TimeoutSec 1 } catch { continue }
        if ($health.app -eq 'NimDaydu' -and $health.ready) { break }
        if ($health.error) { throw ((Get-WindowsText 'Could not load the model.' '无法加载模型。') + " " + $health.error) }
    }
    if (-not $health.ready) { throw (Get-WindowsText 'Service startup timed out. Read .nimdaydu/service.err.log.' '服务启动超时。请查看 .nimdaydu/service.err.log。') }
    if ($health.processId) {
        $serverProcess = Get-Process -Id $health.processId
        @{ pid = $serverProcess.Id; startTime = $serverProcess.StartTime.ToUniversalTime().ToString('o'); executable = $serverProcess.Path } | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $stateDir 'process.json') -Encoding utf8
    }
    Write-Host (Get-WindowsText "NimDaydu is ready. Speech: $($health.model). Hy-MT2 loads on demand. Audio stays on this computer." "NimDaydu 已就绪。语音模型：$($health.model)。Hy-MT2 按需加载，音频保留在本机。")
}
Write-Host (Get-WindowsText 'The Chrome extension connects automatically. No pairing code is needed.' 'Chrome 扩展会自动连接，无需配对码。')
if ($OpenPairing) { Start-Process 'http://127.0.0.1:8765/pairing' }
