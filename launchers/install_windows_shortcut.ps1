#Requires -Version 5.1
<#
.SYNOPSIS
Creates a Start Menu and Desktop shortcut for Ally Companion on native Windows (no WSL or active explorer.exe shell required).
#>
$ErrorActionPreference = 'Stop'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Launcher = Join-Path $RepoRoot 'launchers\Launch Ally Companion.cmd'
if (-not (Test-Path -LiteralPath $Launcher)) {
    throw "Launcher not found at $Launcher"
}

$ProgramsDir = [Environment]::GetFolderPath('Programs')
if (-not $ProgramsDir -and $env:APPDATA) {
    $ProgramsDir = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
}
$DesktopDir = [Environment]::GetFolderPath('Desktop')
if (-not $DesktopDir -and $env:USERPROFILE) {
    $DesktopDir = Join-Path $env:USERPROFILE 'Desktop'
}

$Shell = New-Object -ComObject WScript.Shell
$Destinations = @($DesktopDir, $ProgramsDir) | Where-Object { $_ }

foreach ($Dir in $Destinations) {
    if (-not (Test-Path -LiteralPath $Dir)) {
        New-Item -ItemType Directory -Path $Dir -Force | Out-Null
    }
    $LinkPath = Join-Path $Dir 'Ally Companion.lnk'
    $Shortcut = $Shell.CreateShortcut($LinkPath)
    $Shortcut.TargetPath = $Launcher
    $Shortcut.WorkingDirectory = $RepoRoot
    $Shortcut.WindowStyle = 7
    $Shortcut.Description = 'Launch Ally Companion local web console'
    $Shortcut.Save()
    Write-Output "Created shortcut: $LinkPath"
}
