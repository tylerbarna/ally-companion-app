<#
.SYNOPSIS
1-click removal of Ally Companion Direct Mobile Access (Mode A).
Removes the 'AllyCompanion-Mobile-In-TCP' Windows Firewall rule, unregisters any optional
'AllyCompanion-Mobile-Agent' startup task, clears paired mobile devices, and removes TLS keys.
#>
param(
    [string]$SandboxRoot = '',
    [switch]$KeepTlsCert,
    [switch]$KeepPairedDevices,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
# This can run as administrator, so it only uses PowerShell modules that an administrator put there.
if ($env:SystemRoot) { $env:PSModulePath = "$PSHOME\Modules;$env:SystemRoot\System32\WindowsPowerShell\v1.0\Modules;$env:ProgramFiles\WindowsPowerShell\Modules" }

$RuleName = 'AllyCompanion-Mobile-In-TCP'
$TaskName = 'AllyCompanion-Mobile-Agent'

function Strip-OuterQuotes([string]$Val) {
    $c = ($Val -replace '^\s+|\s+$', '')
    if ($c.Length -ge 2 -and (($c.StartsWith('"') -and $c.EndsWith('"')) -or ($c.StartsWith("'") -and $c.EndsWith("'")))) {
        $c = $c.Substring(1, $c.Length - 2).Trim()
    }
    return $c
}

function Test-IsWindowsPlatform {
    if (Get-Variable -Name IsWindows -ErrorAction SilentlyContinue) {
        return [bool]$IsWindows
    }
    return ($env:OS -eq 'Windows_NT')
}

function Test-IsElevatedAdmin {
    if (-not (Test-IsWindowsPlatform)) { return $false }
    try {
        $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
        return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch {
        return $false
    }
}

$CleanSandbox = Strip-OuterQuotes $SandboxRoot
$IsSandbox = [bool]($CleanSandbox.Length -gt 0)
$OnWindows = Test-IsWindowsPlatform
$IsAdmin = Test-IsElevatedAdmin

if (-not $DryRun -and -not $IsSandbox -and $OnWindows -and -not $IsAdmin) {
    throw "Administrator permission is required to remove the Windows Firewall rule '$RuleName'. Right-click PowerShell and choose Run as administrator (or pass -DryRun to preview)."
}

$BaseHome = if ($IsSandbox) {
    $CleanSandbox
} elseif ($env:USERPROFILE) {
    $env:USERPROFILE
} else {
    $HOME
}

$ConfigDir = Join-Path $BaseHome '.ally-companion'
$TlsDir = Join-Path $ConfigDir 'tls'
$PairedDevicesFile = Join-Path $ConfigDir 'paired_devices.json'
$PendingSessionFile = Join-Path $ConfigDir '.paired_devices.pending_session.json'
$StateFile = Join-Path $ConfigDir 'mobile_setup_state.json'

$UndoPlan = [ordered]@{
    dry_run                = [bool]$DryRun
    sandbox_mode           = [bool]$IsSandbox
    remove_firewall_rule   = $RuleName
    remove_scheduled_task  = $TaskName
    remove_paired_devices  = if ($KeepPairedDevices) { '' } else { $PairedDevicesFile }
    remove_pending_session = if ($KeepPairedDevices) { '' } else { $PendingSessionFile }
    remove_setup_state     = $StateFile
    remove_tls_dir         = if ($KeepTlsCert) { '' } else { $TlsDir }
}

if ($DryRun) {
    Write-Output ($UndoPlan | ConvertTo-Json -Depth 4)
    exit 0
}

if (-not $IsSandbox -and $OnWindows) {
    Get-NetFirewallRule -Name $RuleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule

    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue | Out-Null
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue | Out-Null
    }
}

$FilesToClear = if ($KeepPairedDevices) {
    @($StateFile)
} else {
    @($PairedDevicesFile, $PendingSessionFile, $StateFile)
}
foreach ($targetFile in $FilesToClear) {
    if (Test-Path -LiteralPath $targetFile) {
        Remove-Item -LiteralPath $targetFile -Force
    }
}

if (-not $KeepTlsCert -and (Test-Path -LiteralPath $TlsDir)) {
    Remove-Item -LiteralPath $TlsDir -Recurse -Force
}

Write-Output "Removed '$RuleName' firewall rule, cleared '$TaskName' startup task, and wiped paired mobile credentials."
