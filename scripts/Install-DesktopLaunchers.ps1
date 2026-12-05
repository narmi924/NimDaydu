$ErrorActionPreference = 'Stop'
$projectDir = Split-Path -Parent $PSScriptRoot
$assets = Join-Path $PSScriptRoot 'desktop'
$buildDir = Join-Path $projectDir '.nimdaydu\launchers'
. (Join-Path $PSScriptRoot 'WindowsText.ps1')
# Windows PowerShell can use English resources even on a Chinese desktop.
$displayLanguage = (Get-WinUILanguageOverride).Name
if (-not $displayLanguage) { $displayLanguage = (Get-WinUserLanguageList)[0].LanguageTag }
$windowsChinese = $displayLanguage -match '^zh(?:-|$)'
$desktop = [Environment]::GetFolderPath('DesktopDirectory')
if (-not (Test-Path -LiteralPath $desktop -PathType Container)) { throw (Get-WindowsText 'Windows desktop folder not found.' '找不到 Windows 桌面目录。') }
$compiler = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
[IO.Directory]::CreateDirectory($buildDir) | Out-Null
[IO.File]::WriteAllText((Join-Path $buildDir 'project.txt'), $projectDir)
$buttons = [ordered]@{
    start = Get-WindowsText 'NimDaydu Start.exe' 'NimDaydu 启动.exe'
    stop = Get-WindowsText 'NimDaydu Stop.exe' 'NimDaydu 关闭.exe'
}
Push-Location -LiteralPath $buildDir
try {
    foreach ($action in $buttons.Keys) {
        $icon = Join-Path $assets "$action.ico"
        & $compiler /nologo /target:winexe /optimize+ /codepage:65001 "/define:$($action.ToUpperInvariant())" `
            /resource:project.txt,project.txt "/win32icon:$icon" "/out:$action.exe" (Join-Path $assets 'Launcher.cs')
        if ($LASTEXITCODE -ne 0) { throw (Get-WindowsText "Could not build $($buttons[$action])." "无法生成 $($buttons[$action])。") }
    }
    foreach ($action in $buttons.Keys) {
        Copy-Item -LiteralPath "$action.exe" -Destination (Join-Path $desktop $buttons[$action])
    }
} finally { Pop-Location }
Write-Host (Get-WindowsText "Installed $($buttons.start) and $($buttons.stop) in $desktop." "已将 $($buttons.start) 和 $($buttons.stop) 安装到 $desktop。")
