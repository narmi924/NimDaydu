$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'scripts\WindowsText.ps1')
$recordPath = Join-Path $PSScriptRoot '.nimdaydu\process.json'
if (-not (Test-Path -LiteralPath $recordPath)) { Write-Host (Get-WindowsText 'No NimDaydu process record.' '没有 NimDaydu 进程记录。'); return }
$record = Get-Content -LiteralPath $recordPath -Raw | ConvertFrom-Json
$process = Get-Process -Id $record.pid -ErrorAction SilentlyContinue
if (-not $process) { Write-Host (Get-WindowsText 'NimDaydu is already stopped.' 'NimDaydu 已经关闭。'); return }
$recordedStart = if ($record.startTime -is [DateTime]) { $record.startTime.ToUniversalTime() } else { [DateTime]::Parse($record.startTime, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::RoundtripKind).ToUniversalTime() }
if ($process.Path -ne $record.executable -or [Math]::Abs(($process.StartTime.ToUniversalTime() - $recordedStart).TotalSeconds) -gt 1) {
    throw (Get-WindowsText 'Could not verify the recorded NimDaydu process. It has been left running.' '无法确认记录中的进程仍是 NimDaydu，已保留该进程。')
}
# Windows venv's python.exe may be a launcher for the real interpreter.
# Stop only its verified NimDaydu child, not an arbitrary process tree.
$children = Get-CimInstance Win32_Process -Filter "ParentProcessId=$($process.Id)" | Where-Object { $_.CommandLine -like '*-m uvicorn nimdaydu.app:app --host 127.0.0.1 --port 8765*' -and $_.Name -eq 'python.exe' }
foreach ($child in $children) { Stop-Process -Id $child.ProcessId -ErrorAction SilentlyContinue }
Stop-Process -Id $process.Id -ErrorAction SilentlyContinue
Write-Host (Get-WindowsText 'NimDaydu local service stopped.' 'NimDaydu 本机字幕服务已关闭。')
