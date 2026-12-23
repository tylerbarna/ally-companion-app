<#
.SYNOPSIS
Opt-in setup for Ally Companion Direct Mobile Access (Mode A) on a Windows handheld.
Configures Private-network-only Windows Firewall rule 'AllyCompanion-Mobile-In-TCP' scoped to
local LAN and Tailscale subnets, initializes local TLS key storage permissions, and keeps
background startup On-Demand by default to preserve handheld battery life.
Run Undo-Handheld-Mobile.ps1 to remove the firewall rule, startup task, pairings, and TLS keys.
#>
param(
    [int]$Port = 8766,
    [string]$AllowedSubnet = '',
    [switch]$ExcludeTailscaleSubnet,
    [ValidateSet('OnDemand', 'OnLogon', 'OnAcLogon')]
    [string]$StartupMode = 'OnDemand',
    [string]$PythonPath = '',
    [switch]$InstallDependencies,
    [string]$SandboxRoot = '',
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

function Convert-IpToSubnetCidr([string]$IpAddress, [int]$PrefixLength) {
    if ($IpAddress -notmatch '^(\d+)\.(\d+)\.(\d+)\.(\d+)$') { return '' }
    foreach ($idx in 1..4) {
        if ([int]$Matches[$idx] -gt 255) { return '' }
    }
    $prefix = if ($PrefixLength -ge 16 -and $PrefixLength -le 30) { $PrefixLength } else { 24 }
    $ipInt = [uint32]((([uint64][int]$Matches[1] -shl 24) -bor ([uint64][int]$Matches[2] -shl 16) -bor ([uint64][int]$Matches[3] -shl 8) -bor [uint64][int]$Matches[4]) -band [uint64][uint32]::MaxValue)
    $mask = [uint32](([uint64][uint32]::MaxValue -shl (32 - $prefix)) -band [uint64][uint32]::MaxValue)
    $netInt = [uint32]($ipInt -band $mask)
    return "{0}.{1}.{2}.{3}/{4}" -f (($netInt -shr 24) -band [uint32]255), (($netInt -shr 16) -band [uint32]255), (($netInt -shr 8) -band [uint32]255), ($netInt -band [uint32]255), $prefix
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

function Test-IsMachineWidePath([string]$PathText) {
    foreach ($root in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:SystemRoot)) {
        if ($root -and $PathText.StartsWith(($root.TrimEnd('\') + '\'), [System.StringComparison]::OrdinalIgnoreCase)) {
            return $true
        }
    }
    return $false
}

# Runs elevated, so versions are read from file metadata and no discovered program is started.
# Machine-wide installs come first because standard programs cannot modify them.
function Find-RealPython310 {
    $candidates = New-Object System.Collections.Generic.List[string]
    foreach ($hive in @('HKLM:\SOFTWARE\Python\PythonCore', 'HKCU:\SOFTWARE\Python\PythonCore')) {
        foreach ($verKey in @(Get-ChildItem -Path $hive -ErrorAction SilentlyContinue)) {
            $installKey = Get-Item -Path (Join-Path $verKey.PSPath 'InstallPath') -ErrorAction SilentlyContinue
            if ($installKey) {
                $installDir = [string]$installKey.GetValue('')
                if ($installDir) { $candidates.Add((Join-Path $installDir 'python.exe')) }
            }
        }
    }
    foreach ($pattern in @(
        "$env:ProgramFiles\Python3*\python.exe",
        "${env:ProgramFiles(x86)}\Python3*\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe",
        "C:\Python3*\python.exe"
    )) {
        foreach ($f in @(Get-Item -Path $pattern -ErrorAction SilentlyContinue | Sort-Object FullName -Descending)) {
            $candidates.Add($f.FullName)
        }
    }
    foreach ($cmd in @(Get-Command python.exe -All -ErrorAction SilentlyContinue)) {
        if ($cmd.Source) { $candidates.Add($cmd.Source) }
    }

    $usable = New-Object System.Collections.Generic.List[string]
    foreach ($cand in ($candidates | Select-Object -Unique)) {
        if (-not $cand -or $cand -match '[\\/]Microsoft[\\/]WindowsApps[\\/]') { continue }
        $info = Get-Item -LiteralPath $cand -ErrorAction SilentlyContinue
        if (-not $info -or $info.Length -le 0) { continue }
        $ver = $info.VersionInfo
        if ($ver -and $ver.FileMajorPart -eq 3 -and $ver.FileMinorPart -ge 10) { $usable.Add($info.FullName) }
    }
    foreach ($cand in $usable) {
        if (Test-IsMachineWidePath $cand) { return $cand }
    }
    if ($usable.Count -gt 0) { return $usable[0] }
    return ''
}

if ($Port -lt 1024 -or $Port -gt 65535) {
    throw "Port must be between 1024 and 65535 (got $Port)."
}

$CleanSandbox = Strip-OuterQuotes $SandboxRoot
$IsSandbox = [bool]($CleanSandbox.Length -gt 0)
$OnWindows = Test-IsWindowsPlatform
$IsAdmin = Test-IsElevatedAdmin

if (-not $DryRun -and -not $IsSandbox -and $OnWindows -and -not $IsAdmin) {
    throw "Administrator permission is required to configure the Private Windows Firewall rule '$RuleName'. Right-click PowerShell and choose Run as administrator (or pass -DryRun to preview)."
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
$StateFile = Join-Path $ConfigDir 'mobile_setup_state.json'

$AllowedSubnets = New-Object System.Collections.Generic.List[string]
if ($AllowedSubnet) {
    $CleanAllowed = Strip-OuterQuotes $AllowedSubnet
    foreach ($token in ($CleanAllowed -split ',')) {
        $sub = $token.Trim()
        if (-not $sub) { continue }
        if ($sub -notmatch '^\d{1,3}(\.\d{1,3}){3}/\d{1,2}$' -and $sub -notmatch '^[0-9a-fA-F:]+/\d{1,3}$') {
            throw "AllowedSubnet must be a valid CIDR range such as 192.168.1.0/24 (got '$sub')."
        }
        if (-not $AllowedSubnets.Contains($sub)) {
            $AllowedSubnets.Add($sub)
        }
    }
} elseif (-not $IsSandbox -and $OnWindows -and (Get-Command Get-NetIPAddress -ErrorAction SilentlyContinue)) {
    $PrivateIfIndexes = @(
        Get-NetConnectionProfile -ErrorAction SilentlyContinue |
            Where-Object { $_.NetworkCategory -eq 'Private' } |
            Select-Object -ExpandProperty InterfaceIndex
    )
    $PhysicalIfIndexes = @(
        Get-NetAdapter -Physical -ErrorAction SilentlyContinue |
            Where-Object { $_.Status -eq 'Up' } |
            Select-Object -ExpandProperty ifIndex
    )
    $EligibleIndexes = @($PrivateIfIndexes + $PhysicalIfIndexes | Select-Object -Unique)
    $IpCandidates = @(
        Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object {
                $_.InterfaceAlias -notmatch 'Loopback|Tailscale|vEthernet|WSL|Hyper-V' -and
                $_.IPAddress -notmatch '^(127\.|169\.254\.)' -and
                ($_.AddressState -eq 'Preferred' -or -not $_.AddressState) -and
                ($EligibleIndexes.Count -eq 0 -or $EligibleIndexes -contains $_.InterfaceIndex)
            }
    )
    foreach ($ipObj in $IpCandidates) {
        $cidr = Convert-IpToSubnetCidr -IpAddress $ipObj.IPAddress -PrefixLength ([int]$ipObj.PrefixLength)
        if ($cidr -and -not $AllowedSubnets.Contains($cidr)) {
            $AllowedSubnets.Add($cidr)
        }
    }
}

if ($AllowedSubnets.Count -eq 0) {
    $AllowedSubnets.Add('192.168.0.0/16')
}

$RemoteAddresses = @($AllowedSubnets)
if (-not $ExcludeTailscaleSubnet) {
    $RemoteAddresses += @('100.64.0.0/10', 'fd7a:115c:a1e0::/48')
}
$RemoteAddresses = @($RemoteAddresses | Select-Object -Unique)

$RepoParentObj = Resolve-Path -Path (Join-Path $PSScriptRoot '..') -ErrorAction SilentlyContinue
$RepoSrc = if ($RepoParentObj) { Join-Path $RepoParentObj.Path 'src' } else { '' }
$HasRepoSrc = [bool]($RepoSrc -and (Test-Path -LiteralPath (Join-Path (Join-Path $RepoSrc 'ally_companion') '__main__.py')))

$EffPython = Strip-OuterQuotes $PythonPath
$ResolvedPython = if ($EffPython) { $EffPython } else { Find-RealPython310 }
$HasValidPython = [bool]($ResolvedPython -and $ResolvedPython -notmatch '[\\/]Microsoft[\\/]WindowsApps[\\/]' -and (Test-Path -LiteralPath $ResolvedPython))
$HasCryptography = $false

# Python loads code from folders that standard programs can write to, so this administrator window reads files
# instead of starting it. The only exception is -InstallDependencies into a machine-wide Python.
$RunsElevated = [bool]($OnWindows -and $IsAdmin -and -not $IsSandbox)

function Test-CryptographyFiles([string]$PythonExe) {
    $sites = New-Object System.Collections.Generic.List[string]
    $sites.Add((Join-Path (Split-Path -Parent $PythonExe) 'Lib\site-packages'))
    $ver = (Get-Item -LiteralPath $PythonExe).VersionInfo
    if ($env:APPDATA) {
        $sites.Add((Join-Path $env:APPDATA "Python\Python$($ver.FileMajorPart)$($ver.FileMinorPart)\site-packages"))
    }
    foreach ($site in $sites) {
        foreach ($meta in @(Get-ChildItem -Path (Join-Path $site 'cryptography-*.dist-info') -Directory -ErrorAction SilentlyContinue)) {
            if ($meta.Name -match '^cryptography-(\d+)\.' -and [int]$Matches[1] -ge 42) { return $true }
        }
    }
    return $false
}

if ($HasValidPython -and $RunsElevated) {
    $HasCryptography = Test-CryptographyFiles $ResolvedPython
} elseif ($HasValidPython) {
    try {
        & $ResolvedPython -c "import cryptography" 2>$null | Out-Null
        $HasCryptography = ($LASTEXITCODE -eq 0)
    } catch {
        $HasCryptography = $false
    }
}

$PlanObject = [ordered]@{
    dry_run                = [bool]$DryRun
    sandbox_mode           = [bool]$IsSandbox
    python_found           = [bool]$HasValidPython
    python_path            = [string]$ResolvedPython
    cryptography_installed = [bool]$HasCryptography
    firewall_rule          = [ordered]@{
        name           = $RuleName
        display_name   = $RuleName
        direction      = 'Inbound'
        protocol       = 'TCP'
        local_port     = $Port
        action         = 'Allow'
        profile        = 'Private'
        remote_address = $RemoteAddresses
    }
    startup_mode           = $StartupMode
    scheduled_task         = $TaskName
    config_dir             = $ConfigDir
    tls_dir                = $TlsDir
}

if ($DryRun) {
    Write-Output ($PlanObject | ConvertTo-Json -Depth 5)
    exit 0
}

New-Item -ItemType Directory -Path $ConfigDir -Force | Out-Null
New-Item -ItemType Directory -Path $TlsDir -Force | Out-Null
foreach ($Folder in @($ConfigDir, $TlsDir)) {
    # Permissions are changed below. A link here would change them on the folder it leads to.
    if ((Get-Item -LiteralPath $Folder -Force).Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
        throw "'$Folder' is a link to another folder, so nothing was changed."
    }
}

if ($OnWindows -and -not $IsSandbox) {
    $CurrentAccount = if ($env:USERDOMAIN -and $env:USERNAME) {
        "$($env:USERDOMAIN)\$($env:USERNAME)"
    } else {
        $env:USERNAME
    }
    if ($CurrentAccount) {
        & icacls $TlsDir /inheritance:r /grant "*S-1-5-18:(OI)(CI)(F)" /grant "*S-1-5-32-544:(OI)(CI)(F)" /grant "${CurrentAccount}:(OI)(CI)(F)" | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to apply strict permissions on $TlsDir"
        }
    }
}

if ($HasValidPython -and -not $HasCryptography -and $InstallDependencies) {
    if ($OnWindows -and -not $IsSandbox -and -not (Test-IsMachineWidePath $ResolvedPython)) {
        throw "'$ResolvedPython' is a per-user Python that other programs can modify, so packages are not installed into it from this administrator window. In a normal (non-administrator) PowerShell, run: `"$ResolvedPython`" -m pip install --only-binary :all: `"cryptography>=42.0`" and then re-run this script."
    }
    Write-Output "Installing optional Python package 'cryptography>=42.0' into '$ResolvedPython'..."
    # Prebuilt wheels from PyPI only: no package build scripts, and no per-user pip configuration.
    & $ResolvedPython -I -m pip --isolated install --only-binary :all: --index-url https://pypi.org/simple "cryptography>=42.0"
    if ($LASTEXITCODE -eq 0) {
        $HasCryptography = if ($OnWindows) { Test-CryptographyFiles $ResolvedPython } else { $true }
    }
    $PlanObject['cryptography_installed'] = [bool]$HasCryptography
}

if ($StartupMode -in @('OnLogon', 'OnAcLogon')) {
    if (-not $HasValidPython) {
        throw "Python 3.10+ runtime was not found to register optional '$TaskName' startup task (WindowsApps Store stub is excluded). Pass -PythonPath or keep -StartupMode OnDemand."
    }
    if (-not $HasCryptography) {
        throw "Python package 'cryptography>=42.0' is required before registering the '$TaskName' startup task. Run: `"$ResolvedPython`" -m pip install `"cryptography>=42.0`" (or re-run with -InstallDependencies)."
    }
}

if ($HasValidPython -and $HasCryptography -and $RunsElevated) {
    Write-Output "The TLS certificate will be created when the phone agent first starts under your normal account."
} elseif ($HasValidPython -and $HasCryptography) {
    $PrevCfgEnv = $env:ALLY_COMPANION_CONFIG_DIR
    $PrevPyPath = $env:PYTHONPATH
    $TlsExit = 1
    $TlsErr = ''
    try {
        $env:ALLY_COMPANION_CONFIG_DIR = $ConfigDir
        if ($HasRepoSrc) {
            $env:PYTHONPATH = if ($PrevPyPath) { "$RepoSrc$([System.IO.Path]::PathSeparator)$PrevPyPath" } else { $RepoSrc }
        }
        $TlsOut = & $ResolvedPython -c "from ally_companion.api.tls import ensure_tls_identity; ensure_tls_identity()" 2>&1
        $TlsExit = $LASTEXITCODE
        if ($TlsExit -ne 0) {
            $TlsErr = ($TlsOut | Out-String).Trim()
        }
    } catch {
        $TlsExit = 1
        $TlsErr = "$_"
    } finally {
        $env:ALLY_COMPANION_CONFIG_DIR = $PrevCfgEnv
        $env:PYTHONPATH = $PrevPyPath
    }
    $ExpectedCert = Join-Path $TlsDir 'agent_cert.pem'
    if ($TlsExit -ne 0 -or -not (Test-Path -LiteralPath $ExpectedCert)) {
        if ($StartupMode -in @('OnLogon', 'OnAcLogon')) {
            throw "Failed to initialize mobile TLS certificate in '$TlsDir' ($TlsErr)."
        }
        Write-Warning "Could not pre-generate mobile TLS certificate in '$TlsDir' ($TlsErr)."
    }
} elseif ($HasValidPython -and -not $HasCryptography) {
    Write-Warning "Optional Python package 'cryptography>=42.0' is not installed in '$ResolvedPython', so TLS keys were not pre-generated. Before running 'ally-companion agent', install it with: `"$ResolvedPython`" -m pip install `"cryptography>=42.0`" (or re-run with -InstallDependencies)."
} elseif (-not $HasValidPython) {
    Write-Warning "Python 3.10+ was not detected on this handheld, so TLS keys were not pre-generated yet."
}

if (-not $IsSandbox -and $OnWindows) {
    Get-NetFirewallRule -Name $RuleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule `
        -Name $RuleName `
        -DisplayName $RuleName `
        -Enabled True `
        -Direction Inbound `
        -Protocol TCP `
        -LocalPort $Port `
        -Action Allow `
        -Profile Private `
        -RemoteAddress $RemoteAddresses | Out-Null

    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue | Out-Null
    }

    if ($StartupMode -in @('OnLogon', 'OnAcLogon')) {
        $PyCmd = $ResolvedPython
        if (-not $PyCmd -or $PyCmd -match '[\\/]Microsoft[\\/]WindowsApps[\\/]' -or -not (Test-Path -LiteralPath $PyCmd)) {
            throw "Python 3.10+ runtime was not found to register optional '$TaskName' startup task (WindowsApps Store stub is excluded). Pass -PythonPath or keep -StartupMode OnDemand."
        }
        $Action = if ($HasRepoSrc) {
            New-ScheduledTaskAction -Execute $PyCmd -Argument "-m ally_companion agent --port $Port" -WorkingDirectory $RepoSrc
        } else {
            New-ScheduledTaskAction -Execute $PyCmd -Argument "-m ally_companion agent --port $Port"
        }
        $Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
        $Principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
        $SettingsParams = @{
            AllowStartIfOnBatteries = ($StartupMode -eq 'OnLogon')
            DontStopIfGoingOnBatteries = ($StartupMode -eq 'OnLogon')
            MultipleInstances = 'IgnoreNew'
        }
        $Settings = New-ScheduledTaskSettingsSet @SettingsParams
        Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings -Force | Out-Null
    }
}

$StateJson = ($PlanObject | ConvertTo-Json -Depth 5)
[System.IO.File]::WriteAllText($StateFile, ($StateJson + "`n"), (New-Object System.Text.UTF8Encoding($false)))

if (-not $IsSandbox -and $OnWindows -and (Get-Command Get-NetConnectionProfile -ErrorAction SilentlyContinue)) {
    $PublicNets = @(Get-NetConnectionProfile -ErrorAction SilentlyContinue | Where-Object {
        $_.NetworkCategory -eq 'Public' -and $_.InterfaceAlias -notmatch 'Tailscale|vEthernet|Loopback'
    })
    if ($PublicNets.Count -gt 0) {
        $Names = ($PublicNets | ForEach-Object { "$($_.Name) ($($_.InterfaceAlias))" }) -join ', '
        Write-Warning "Active network(s) marked Public: $Names. Public Wi-Fi remains blocked; switch your home Wi-Fi network profile to Private in Windows Settings so your phone can connect over LAN."
    }
}

Write-Output "Configured '$RuleName' on Private networks (port $Port; subnets: $($RemoteAddresses -join ', '); startup: $StartupMode)."
Write-Output "Run setup\Undo-Handheld-Mobile.ps1 at any time to remove mobile access completely."
