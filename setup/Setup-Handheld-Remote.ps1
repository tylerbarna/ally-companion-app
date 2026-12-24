#Requires -Version 5.1
<#
.SYNOPSIS
Sets up key-only OpenSSH on a Windows handheld for Remote Companion Mode.
Preserves pre-existing OpenSSH keys, service state, and Private firewall subnets on configured systems.
A customized sshd_config is only replaced when -ReplaceExistingConfig is passed (the original is backed up).
If any step fails, the files, firewall rule, and service state are put back as they were.
Run Undo-Handheld-Remote.ps1 to restore the recorded keys, sshd_config, firewall rule, and service state.
#>
param(
    [string]$AuthorizedPublicKey = '',
    [string]$AuthorizedKeyFile = '',
    [string]$AllowedUser = '',
    [string]$AllowedSubnet = '',
    [switch]$IncludeTailscaleSubnet,
    [switch]$InstallPython,
    [switch]$ReplaceExistingConfig,
    [string]$SandboxRoot = '',
    [switch]$DryRun,
    [switch]$ShowResult,
    [int]$PairingWindow = 0,
    [string]$HomeNetworks = '',
    [int]$PairingPort = 8766
)

$ErrorActionPreference = 'Stop'
# This can run as administrator, so it only uses PowerShell modules that an administrator put there.
if ($env:SystemRoot) { $env:PSModulePath = "$PSHOME\Modules;$env:SystemRoot\System32\WindowsPowerShell\v1.0\Modules;$env:ProgramFiles\WindowsPowerShell\Modules" }

function Strip-OuterQuotes([string]$Val) {
    $c = ($Val -replace '^\s+|\s+$', '')
    if ($c.Length -ge 2 -and (($c.StartsWith('"') -and $c.EndsWith('"')) -or ($c.StartsWith("'") -and $c.EndsWith("'")))) {
        $c = $c.Substring(1, $c.Length - 2).Trim()
    }
    return $c
}

function Test-IsAdministrator {
    if ($PSVersionTable.Platform -and $PSVersionTable.Platform -ne 'Win32NT') {
        return $true
    }
    try {
        $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
        $principal = New-Object Security.Principal.WindowsPrincipal($identity)
        return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch {
        return $false
    }
}

# The short name "winget" leads into the user's own folder, where any program could put something else.
function Find-Winget {
    $pkg = @(Get-AppxPackage -AllUsers -Name 'Microsoft.DesktopAppInstaller' -ErrorAction SilentlyContinue | Sort-Object { [version]$_.Version } -Descending) | Select-Object -First 1
    if (-not $pkg -or -not "$($pkg.InstallLocation)".StartsWith("$env:ProgramFiles\WindowsApps\", [System.StringComparison]::OrdinalIgnoreCase)) { return '' }
    $exe = Join-Path $pkg.InstallLocation 'winget.exe'
    if (Test-Path -LiteralPath $exe) { return $exe }
    return ''
}

# True when only Windows and administrators own and can change a file or folder. Anything else could have been put there.
function Test-IsAdminOnly([string]$Path) {
    $trusted = @('S-1-5-18', 'S-1-5-32-544', 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')
    try {
        $item = Get-Item -LiteralPath $Path -Force
        if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { return $false }
        $acl = $item.GetAccessControl('Access,Owner')
        if ($trusted -notcontains $acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value) { return $false }
        foreach ($rule in $acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])) {
            # Any right to write, delete or take over. S-1-3-0 stands for whoever makes a file, so for one of the above.
            if ("$($rule.AccessControlType)" -eq 'Allow' -and ([int]$rule.FileSystemRights -band 0x500D0156) -and ($trusted + 'S-1-3-0') -notcontains $rule.IdentityReference.Value) { return $false }
        }
        return $true
    } catch {
        return $false
    }
}

function New-AdminOnlyFolder([string]$Path) {
    # Made with its permissions in one step, so that nobody can put anything into it in between.
    $acl = New-Object System.Security.AccessControl.DirectorySecurity
    $acl.SetSecurityDescriptorSddlForm('O:BAG:BAD:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;AU)')
    # Under a name nobody can guess first. Moving it to its real name fails if another program was quicker there.
    $fresh = "$Path.ally-companion-$([guid]::NewGuid().ToString('N'))"
    [System.IO.Directory]::CreateDirectory($fresh, $acl) | Out-Null
    try {
        [System.IO.Directory]::Move($fresh, $Path)
    } catch {
        [System.IO.Directory]::Delete($fresh)
        throw
    }
}

# The server runs as Windows itself and refuses to start with key files that belong to a person. ssh-keygen gives them to
# whoever runs it, so they are handed over the way the server would have made them.
function Protect-HostKeys([string]$Dir) {
    foreach ($key in @(Get-ChildItem -LiteralPath $Dir -Force | Where-Object { $_.Name -like 'ssh_host_*_key' -or $_.Name -like 'ssh_host_*_key.pub' })) {
        icacls $key.FullName /setowner "*S-1-5-18" | Out-Null
        if ($LASTEXITCODE -eq 0) { icacls $key.FullName /reset | Out-Null }
        if ($LASTEXITCODE -eq 0 -and $key.Extension -ne '.pub') {
            icacls $key.FullName /inheritance:r /grant "*S-1-5-18:(F)" /grant "*S-1-5-32-544:(F)" | Out-Null
        }
        if ($LASTEXITCODE -ne 0) { throw "Failed to apply strict permissions on $($key.FullName)" }
    }
}

function Resolve-HandheldSshDir([string]$SbRoot) {
    if (-not $SbRoot) {
        return (Join-Path $env:ProgramData 'ssh')
    }
    $fullSb = [System.IO.Path]::GetFullPath($SbRoot)
    $progDataSsh = Join-Path (Join-Path $fullSb 'ProgramData') 'ssh'
    $directSsh = Join-Path $fullSb 'ssh'
    if ((Test-Path -LiteralPath $directSsh) -and -not (Test-Path -LiteralPath $progDataSsh)) {
        return $directSsh
    }
    return $progDataSsh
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

function Get-PreExistingSshdState([bool]$Sandboxed, [string]$SshDirPath, [bool]$HadAuthKeys) {
    if ($Sandboxed) {
        $mockSvcPath = Join-Path $SshDirPath '_sandbox_sshd_service.json'
        if (Test-Path -LiteralPath $mockSvcPath) {
            $rawSvc = [System.IO.File]::ReadAllText($mockSvcPath, [System.Text.Encoding]::UTF8)
            if ($rawSvc -and $rawSvc.Trim()) {
                $svcObj = $rawSvc | ConvertFrom-Json
                return @{
                    existed = [bool]$svcObj.existed
                    status = [string]$svcObj.status
                    start_type = [string]$svcObj.start_type
                }
            }
        }
        if ($HadAuthKeys) {
            return @{ existed = $true; status = 'Running'; start_type = 'Automatic' }
        }
        return @{ existed = $false; status = 'NotInstalled'; start_type = 'Disabled' }
    }

    $svc = Get-Service -Name sshd -ErrorAction SilentlyContinue
    if (-not $svc) {
        return @{ existed = $false; status = 'NotInstalled'; start_type = 'Disabled' }
    }
    $startType = "$($svc.StartType)"
    if (-not $startType) {
        $cimSvc = Get-CimInstance -ClassName Win32_Service -Filter "Name='sshd'" -ErrorAction SilentlyContinue
        if ($cimSvc -and $cimSvc.StartMode) {
            $startType = if ($cimSvc.StartMode -eq 'Auto') { 'Automatic' } else { "$($cimSvc.StartMode)" }
        } else {
            $startType = 'Manual'
        }
    }
    return @{
        existed = $true
        status = "$($svc.Status)"
        start_type = $startType
    }
}

function Get-PreExistingFirewallState([bool]$Sandboxed, [string]$SshDirPath) {
    if ($Sandboxed) {
        $mockFwPath = Join-Path $SshDirPath '_sandbox_firewall.json'
        if (Test-Path -LiteralPath $mockFwPath) {
            $rawFw = [System.IO.File]::ReadAllText($mockFwPath, [System.Text.Encoding]::UTF8)
            if ($rawFw -and $rawFw.Trim()) {
                $fwObj = $rawFw | ConvertFrom-Json
                $en = if ($null -ne $fwObj.enabled) { [bool]$fwObj.enabled } else { $true }
                return @{
                    existed = [bool]$fwObj.existed
                    enabled = $en
                    profile = [string]$fwObj.profile
                    remote_addresses = @($fwObj.remote_addresses | Where-Object { $_ })
                }
            }
        }
        return @{ existed = $false; enabled = $false; profile = ''; remote_addresses = @() }
    }

    $rules = @(Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue)
    if ($rules.Count -eq 0) {
        $rules = @(Get-NetFirewallRule -DisplayName 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue)
    }
    if ($rules.Count -eq 0) {
        return @{ existed = $false; enabled = $false; profile = ''; remote_addresses = @() }
    }

    $remoteAddrs = New-Object System.Collections.Generic.List[string]
    $profiles = New-Object System.Collections.Generic.List[string]
    $localPorts = New-Object System.Collections.Generic.List[string]
    $anyEnabled = $false
    $program = ''
    $action = "$($rules[0].Action)"
    foreach ($rule in $rules) {
        $portFilter = $rule | Get-NetFirewallPortFilter -ErrorAction SilentlyContinue
        foreach ($port in @($portFilter.LocalPort)) {
            if ($port -and -not $localPorts.Contains("$port")) { $localPorts.Add("$port") }
        }
        $appFilter = $rule | Get-NetFirewallApplicationFilter -ErrorAction SilentlyContinue
        if ($appFilter -and $appFilter.Program -and -not $program) { $program = "$($appFilter.Program)" }
        if ("$($rule.Enabled)" -eq 'True' -or $rule.Enabled -eq 1) {
            $anyEnabled = $true
        }
        $profStr = ("$($rule.Profile)").Trim()
        if ($profStr -and -not $profiles.Contains($profStr)) {
            $profiles.Add($profStr)
        }
        $addrFilter = $rule | Get-NetFirewallAddressFilter -ErrorAction SilentlyContinue
        if ($addrFilter -and $addrFilter.RemoteAddress) {
            foreach ($addr in @($addrFilter.RemoteAddress)) {
                $cleanAddr = ("$addr").Trim()
                if ($cleanAddr -and -not $remoteAddrs.Contains($cleanAddr)) {
                    $remoteAddrs.Add($cleanAddr)
                }
            }
        }
    }
    return @{
        existed = $true
        enabled = $anyEnabled
        profile = ($profiles -join ', ')
        remote_addresses = @($remoteAddrs)
        local_ports = @($localPorts)
        program = $program
        action = $action
    }
}

function Test-FirewallProfileIncludesPrivate([string]$ProfileText) {
    if (-not $ProfileText) { return $false }
    if ($ProfileText -match '(?i)\b(Private|Any)\b') { return $true }
    $num = 0
    if ([int]::TryParse($ProfileText.Trim(), [ref]$num)) {
        return ($num -eq 0 -or (($num -band 2) -ne 0))
    }
    return $false
}

# Recreate a previously recorded OpenSSH firewall rule, or just remove the current one if none existed.
function Restore-OpenSshFirewallRule([hashtable]$Prior) {
    Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    Get-NetFirewallRule -DisplayName 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    if (-not $Prior.existed) { return }

    $decoded = New-Object System.Collections.Generic.List[string]
    foreach ($rawTok in ("$($Prior.profile)" -split ',')) {
        $tok = $rawTok.Trim()
        $num = 0
        if ($tok -in @('Any', 'Domain', 'Private', 'Public')) {
            $decoded.Add($tok)
        } elseif ($tok -and [int]::TryParse($tok, [ref]$num)) {
            if ($num -eq 0 -or (($num -band 7) -eq 7)) { $decoded.Add('Any') }
            else {
                if (($num -band 1) -ne 0) { $decoded.Add('Domain') }
                if (($num -band 2) -ne 0) { $decoded.Add('Private') }
                if (($num -band 4) -ne 0) { $decoded.Add('Public') }
            }
        }
    }
    $profiles = @($decoded | Select-Object -Unique)
    if ($profiles -contains 'Any') { $profiles = @('Any') }
    if ($profiles.Count -eq 0) { $profiles = @('Private') }
    $addresses = @($Prior.remote_addresses | Where-Object { $_ })
    if ($addresses.Count -eq 0) { $addresses = @('Any') }
    $ports = @($Prior.local_ports | Where-Object { $_ })
    if ($ports.Count -eq 0) { $ports = @('22') }

    $ruleParams = @{
        Name = 'OpenSSH-Server-In-TCP'
        DisplayName = 'OpenSSH-Server-In-TCP'
        Enabled = $(if ($Prior.enabled) { 'True' } else { 'False' })
        Direction = 'Inbound'
        Protocol = 'TCP'
        LocalPort = $ports
        Action = $(if ("$($Prior.action)" -eq 'Block') { 'Block' } else { 'Allow' })
        Profile = $profiles
        RemoteAddress = $addresses
    }
    if ($Prior.program -and "$($Prior.program)" -ne 'Any') { $ruleParams.Program = "$($Prior.program)" }
    New-NetFirewallRule @ruleParams | Out-Null
}

function Get-SshdConfigDirectives([string]$Text) {
    return @($Text -split "`r?`n" | ForEach-Object { ($_ -replace '\s+', ' ').Trim() } | Where-Object { $_ -and -not $_.StartsWith('#') })
}

# True only when every active line also ships in the Windows default sshd_config.
function Test-IsDefaultSshdConfig([string]$Text) {
    $defaults = @(
        'AuthorizedKeysFile .ssh/authorized_keys',
        'Subsystem sftp sftp-server.exe',
        'Match Group administrators',
        'AuthorizedKeysFile __PROGRAMDATA__/ssh/administrators_authorized_keys'
    )
    foreach ($line in @(Get-SshdConfigDirectives $Text)) {
        if ($defaults -notcontains $line) { return $false }
    }
    return $true
}

# Get-FileHash goes missing when this runs from a PowerShell 7 window, so the hash is computed directly.
function Get-FileSha256([string]$FilePath) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $stream = [System.IO.File]::OpenRead($FilePath)
    try {
        return ([System.BitConverter]::ToString($sha.ComputeHash($stream)) -replace '-', '')
    } finally {
        $stream.Dispose()
        $sha.Dispose()
    }
}

function Get-FileBytesOrNull([string]$FilePath) {
    if (Test-Path -LiteralPath $FilePath) { return ,([System.IO.File]::ReadAllBytes($FilePath)) }
    return $null
}

# Every address a computer on the same network could use, with the main Wi-Fi or cable connection first.
function Get-ConnectAddresses {
    $physical = @(Get-NetAdapter -Physical -ErrorAction SilentlyContinue | Where-Object { $_.Status -eq 'Up' } | Select-Object -ExpandProperty ifIndex)
    $online = @(Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | Select-Object -ExpandProperty InterfaceIndex)
    $found = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object {
        $_.IPAddress -notmatch '^(127\.|169\.254\.)' -and
        $_.InterfaceAlias -notmatch 'Loopback|Tailscale|vEthernet|WSL|Hyper-V|VirtualBox|VMware' -and
        ($_.AddressState -eq 'Preferred' -or -not $_.AddressState)
    })
    return @($found | Sort-Object @{ Expression = {
        $(if ($physical -contains $_.InterfaceIndex) { 0 } else { 2 }) + $(if ($online -contains $_.InterfaceIndex) { 0 } else { 1 })
    } } | Select-Object -ExpandProperty IPAddress)
}

# Only after the person said that this is their home network. The name is checked again, because the handheld may have
# joined another network in the meantime.
function Set-HomeNetwork([int]$InterfaceIndex, [string]$Name) {
    $net = @(Get-NetConnectionProfile -InterfaceIndex $InterfaceIndex -ErrorAction SilentlyContinue | Where-Object { $_.Name -ceq $Name })
    if ($net.Count -ne 1) { return $false }
    # A rule of an employer or school can forbid it. The setup goes on, and says afterwards what to do.
    try { Set-NetConnectionProfile -InterfaceIndex $InterfaceIndex -NetworkCategory Private } catch { Write-Verbose "$_" }
    $now = @(Get-NetConnectionProfile -InterfaceIndex $InterfaceIndex -ErrorAction SilentlyContinue)
    return ($now.Count -eq 1 -and "$($now[0].NetworkCategory)" -eq 'Private')
}

# Nobody there to answer, or anything but a yes, leaves the network as it is.
function Read-HomeNetworkAnswer([string]$Name) {
    if ([Console]::IsInputRedirected) { return $false }
    Write-Host ''
    Write-Host "Windows treats your network '$Name' as Public, which blocks your computer."
    Write-Host 'Is it your own network at home? Then it can be made a Private network now, like in the Windows settings.'
    Write-Host 'Not in a hotel, a cafe, at school or at work: others there could reach this handheld.'
    return ("$(Read-Host "Type yes if '$Name' is your home network, or press Enter to leave it as it is")".Trim() -in @('yes', 'y'))
}

function Get-PublicNetworks {
    return @(Get-NetConnectionProfile -ErrorAction SilentlyContinue | Where-Object {
        $_.NetworkCategory -eq 'Public' -and $_.InterfaceAlias -notmatch 'Tailscale|vEthernet|Loopback'
    })
}

# What the person needs next, in plain words. Changes nothing without a yes.
function Show-PairingResult {
    $addresses = @(Get-ConnectAddresses)
    $todo = New-Object System.Collections.Generic.List[string]
    if ($addresses.Count -eq 0) {
        $todo.Add('This handheld is not on a network. Connect it to your home Wi-Fi, then run this file again.')
    }
    foreach ($net in @(Get-PublicNetworks)) {
        if ((Test-IsAdministrator) -and (Read-HomeNetworkAnswer $net.Name) -and (Set-HomeNetwork $net.InterfaceIndex $net.Name)) {
            Write-Host "'$($net.Name)' is a Private network now."
            continue
        }
        $todo.Add("Windows treats your network '$($net.Name)' as Public, which blocks your computer. If this is your home network, open Settings > Network & internet > Wi-Fi > $($net.Name) properties, and choose Private network.")
    }
    if (-not (Find-RealPython310)) {
        $todo.Add('Python is missing, and Ally Companion needs it. Check that the handheld is online, then run this file again.')
    }
    Write-Output '================================================================'
    Write-Output 'Pairing setup succeeded!'
    Write-Output "  Windows Account Name : $env:USERNAME"
    if ($addresses.Count -gt 0) { Write-Output "  Handheld address     : $($addresses[0])" }
    if ($addresses.Count -gt 1) { Write-Output "  If that address does not work, try: $(@($addresses | Select-Object -Skip 1) -join ' or ')" }
    if ($todo.Count -gt 0) {
        Write-Output ''
        Write-Output 'DO THIS FIRST:'
        foreach ($item in $todo) { Write-Output "  - $item" }
    }
    Write-Output ''
    Write-Output 'Leave this window open. In Ally Companion on your computer, type the account name and address, then choose Connect.'
    Write-Output '================================================================'
}

function Install-MissingPython {
    $DetectedPython = Find-RealPython310
    if (-not $DetectedPython -and $InstallPython) {
        if ($DryRun) {
            Write-Host "[DRY-RUN] Would install Python.Python.3.12 via winget."
        } else {
            $WingetCmd = Find-Winget
            if (-not $WingetCmd) {
                Write-Warning "Python could not be installed, because Windows App Installer (winget) is missing. Get App Installer from the Microsoft Store, then run this again."
            } else {
                Write-Host "Installing Python, which Ally Companion needs. This can take a few minutes..."
                & $WingetCmd install -e --id Python.Python.3.12 --source winget --scope machine --accept-package-agreements --accept-source-agreements | Out-Host
                $DetectedPython = Find-RealPython310
            }
        }
    }
    if ($DetectedPython) {
        Write-Host "Python is ready: $DetectedPython"
    } elseif (-not $DryRun) {
        Write-Warning "Python 3.10 or newer was not found on this handheld, and Ally Companion needs it. Check that the handheld is online, then run this again. To install it yourself: winget install -e --id Python.Python.3.12 --source winget --scope machine"
    }
    return $DetectedPython
}

# For pairing with a PIN: lets the pairing port through for as long as the pairing window is open.
function Open-ForPinPairing([string]$PythonPath) {
    $ruleName = 'AllyCompanion-Pairing'
    Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    if (-not (Get-Process -Id $PairingWindow -ErrorAction SilentlyContinue)) { return }
    try {
        New-NetFirewallRule -Name $ruleName -DisplayName 'Ally Companion pairing (temporary)' -Direction Inbound -Action Allow `
            -Protocol TCP -LocalPort $PairingPort -Profile Private -RemoteAddress LocalSubnet -Program $PythonPath | Out-Null
        Wait-Process -Id $PairingWindow -Timeout 3600 -ErrorAction SilentlyContinue
    } finally {
        Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    }
}

if ($ShowResult) {
    Show-PairingResult
    exit 0
}

$SandboxRoot = Strip-OuterQuotes $SandboxRoot
$IsSandboxed = [bool]($SandboxRoot -ne '')

if (-not $IsSandboxed -and -not $DryRun -and -not (Test-IsAdministrator)) {
    throw "Administrator privileges are required to configure Windows OpenSSH Server and firewall rules. Right-click PowerShell and select 'Run as Administrator'."
}

if ($PairingWindow -gt 0) {
    # The other window looks afterwards whether it worked, and tells the person.
    foreach ($line in @([System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($HomeNetworks)) -split "`n")) {
        if ($line -match '^(\d{1,9}) (.+)$') { $null = Set-HomeNetwork ([int]$Matches[1]) $Matches[2] }
    }
    $ReadyPython = Install-MissingPython
    if (-not $ReadyPython) { exit 1 }
    Open-ForPinPairing $ReadyPython
    exit 0
}

if (-not $AuthorizedPublicKey -and $AuthorizedKeyFile) {
    $AuthorizedKeyFile = Strip-OuterQuotes $AuthorizedKeyFile
    if (-not (Test-Path -LiteralPath $AuthorizedKeyFile)) {
        throw "Key file not found: $AuthorizedKeyFile"
    }
    $rawKeyContent = [System.IO.File]::ReadAllText($AuthorizedKeyFile, [System.Text.Encoding]::UTF8)
    $AuthorizedPublicKey = ("$rawKeyContent").Trim()
}

if (-not $AuthorizedPublicKey) {
    if ($IsSandboxed -or $DryRun) {
        throw "AuthorizedPublicKey or AuthorizedKeyFile is required when running with -SandboxRoot or -DryRun."
    }
    Write-Output "Paste the pairing public key from handheld-key.pub.txt (or enter the path to handheld-key.pub.txt):"
    $PromptInput = Strip-OuterQuotes (Read-Host "Public key or file path")
    if ($PromptInput -and (Test-Path -LiteralPath $PromptInput)) {
        $AuthorizedPublicKey = ([System.IO.File]::ReadAllText($PromptInput, [System.Text.Encoding]::UTF8)).Trim()
    } else {
        $AuthorizedPublicKey = $PromptInput
    }
}

$AuthorizedPublicKey = ($AuthorizedPublicKey -replace '^[\s"\x27]+|[\s"\x27]+$', '')
if ($AuthorizedPublicKey -match '[\r\n]' -or $AuthorizedPublicKey -match 'PRIVATE KEY') {
    throw "Please provide a single public key line (from id_ed25519_ally_companion.pub or handheld-key.pub.txt), never a private key."
}
if ($AuthorizedPublicKey -notmatch '^(ssh-ed25519|ecdsa-sha2-nistp256|ecdsa-sha2-nistp384|ecdsa-sha2-nistp521|ssh-rsa)\s+[A-Za-z0-9+/=]+(?:\s+[^\r\n]*)?$') {
    throw "AuthorizedPublicKey does not look like a valid OpenSSH public key."
}

$DefaultUser = if ($env:USERNAME) { $env:USERNAME } elseif ($env:USER) { $env:USER } else { '' }
$UserName = if ($AllowedUser) { Strip-OuterQuotes $AllowedUser } else { $DefaultUser }
if (-not $UserName -or $UserName -match '[\r\n\t"\x27;&|`$<>\\]') {
    throw "Invalid Windows username: '$UserName'"
}

if (-not $IsSandboxed) {
    $null = Install-MissingPython
}

$AllowedSubnets = New-Object System.Collections.Generic.List[string]
if ($AllowedSubnet) {
    $AllowedSubnet = Strip-OuterQuotes $AllowedSubnet
    foreach ($token in ($AllowedSubnet -split ',')) {
        $sub = $token.Trim()
        if (-not $sub) { continue }
        if ($sub -notmatch '^\d{1,3}(\.\d{1,3}){3}/\d{1,2}$' -and $sub -notmatch '^[0-9a-fA-F:]+/\d{1,3}$') {
            throw "AllowedSubnet must be a CIDR range such as 192.168.1.0/24 (got '$sub')."
        }
        if (-not $AllowedSubnets.Contains($sub)) {
            $AllowedSubnets.Add($sub)
        }
    }
} elseif (-not $IsSandboxed -and (Get-Command Get-NetIPAddress -ErrorAction SilentlyContinue)) {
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
    $DefaultIfIndexes = @(
        Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue |
            Select-Object -ExpandProperty InterfaceIndex
    )
    $EligibleIndexes = @($PrivateIfIndexes + $PhysicalIfIndexes + $DefaultIfIndexes | Select-Object -Unique)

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

# Inspect pre-existing OpenSSH, authorized_keys, and firewall state BEFORE installing capabilities or modifying files.
$SshDir = Resolve-HandheldSshDir $SandboxRoot
$ConfigPath = Join-Path $SshDir 'sshd_config'
$BackupPath = Join-Path $SshDir 'sshd_config.ally_companion.bak'
$KeyFile = Join-Path $SshDir 'administrators_authorized_keys'
$StatePath = Join-Path $SshDir 'ally_companion_ssh_state.json'

$AuthKeysExistedNow = Test-Path -LiteralPath $KeyFile
$ExistingKeys = if ($AuthKeysExistedNow) {
    @(Get-Content -LiteralPath $KeyFile -ErrorAction SilentlyContinue | ForEach-Object { $_.Trim() } | Where-Object { $_ })
} else {
    @()
}
$ConfigExistedNow = Test-Path -LiteralPath $ConfigPath
$OtherKeysNow = @($ExistingKeys | Where-Object { $_ -ne $AuthorizedPublicKey })

$LiveSshd = Get-PreExistingSshdState -Sandboxed $IsSandboxed -SshDirPath $SshDir -HadAuthKeys ($AuthKeysExistedNow -and $OtherKeysNow.Count -gt 0)
$LiveFw = Get-PreExistingFirewallState -Sandboxed $IsSandboxed -SshDirPath $SshDir

# Any program can make this folder. Without an SSH server, or when others can change it, keys and settings in it must not
# let anyone in. A server alone proves nothing: an earlier setup may have stopped right after installing it.
$FolderIsFine = Test-Path -LiteralPath $SshDir
if ($IsSandboxed) {
    $OthersCanChangeIt = Test-Path -LiteralPath (Join-Path $SshDir '_sandbox_others_can_change_it')
} elseif ($DryRun -and -not (Test-IsAdministrator)) {
    # Without administrator rights, the permissions of the key list cannot be read. The real run checks them.
    $OthersCanChangeIt = $false
} else {
    # Looked at once: another program cannot replace the folder any more if this says that it is fine.
    $FolderExisted = $FolderIsFine
    $FolderIsFine = Test-IsAdminOnly $SshDir
    $OthersCanChangeIt = ($FolderExisted -and -not $FolderIsFine) -or @(@($KeyFile, $StatePath) | Where-Object { (Test-Path -LiteralPath $_) -and -not (Test-IsAdminOnly $_) }).Count -gt 0
}
# A folder that is missing now could be made by any program before it is needed.
$OldFolderName = ''
$SetOldFolderAside = (-not $LiveSshd.existed) -or $OthersCanChangeIt -or -not $FolderIsFine
if ($SetOldFolderAside) {
    $AuthKeysExistedNow = $false
    $ConfigExistedNow = $false
    $ExistingKeys = @()
    $OtherKeysNow = @()
}
$HasPriorState = (-not $SetOldFolderAside) -and (Test-Path -LiteralPath $StatePath)

$CapabilityInstalledBySetup = $false
$RecordedConfigHash = ''
$AddedKeys = New-Object System.Collections.Generic.List[string]
if ($HasPriorState) {
    $rawPrior = [System.IO.File]::ReadAllText($StatePath, [System.Text.Encoding]::UTF8)
    $PriorState = $rawPrior | ConvertFrom-Json
    $SshdExistedBefore = [bool]$PriorState.sshd_existed_before
    $SshdPriorStatus = [string]$PriorState.sshd_prior_status
    $SshdPriorStartType = [string]$PriorState.sshd_prior_start_type
    $ConfigExistedBefore = [bool]$PriorState.sshd_config_existed_before
    $AuthKeysExistedBefore = [bool]$PriorState.authorized_keys_existed_before
    $PreExistingKeyCount = [int]$PriorState.pre_existing_key_count
    $FirewallExistedBefore = [bool]$PriorState.firewall_rule_existed_before
    $PriorFwEnabled = [bool]$PriorState.prior_firewall_enabled
    $PriorFwProfile = [string]$PriorState.prior_firewall_profile
    $PriorFwAddresses = @($PriorState.prior_firewall_remote_addresses | Where-Object { $_ })
    $WasBrownfield = [bool]$PriorState.was_brownfield
    foreach ($prevAdded in @($PriorState.added_public_keys)) {
        $pk = ("$prevAdded").Trim()
        if ($pk -and -not $AddedKeys.Contains($pk)) { $AddedKeys.Add($pk) }
    }
    $PriorFwPorts = @($PriorState.prior_firewall_local_ports | Where-Object { $_ })
    $PriorFwProgram = [string]$PriorState.prior_firewall_program
    $PriorFwAction = [string]$PriorState.prior_firewall_action
    $CapabilityInstalledBySetup = [bool]$PriorState.openssh_capability_installed_by_setup
    $RecordedConfigHash = [string]$PriorState.applied_sshd_config_sha256
    if ([int]$PriorState.schema_version -lt 2 -and $PriorState.authorized_public_key) {
        $pkSingle = ("$($PriorState.authorized_public_key)").Trim()
        if ($pkSingle -and -not $AddedKeys.Contains($pkSingle)) { $AddedKeys.Add($pkSingle) }
    }
} else {
    $SshdExistedBefore = [bool]$LiveSshd.existed
    $SshdPriorStatus = [string]$LiveSshd.status
    $SshdPriorStartType = [string]$LiveSshd.start_type
    $ConfigExistedBefore = [bool]$ConfigExistedNow
    $AuthKeysExistedBefore = [bool]$AuthKeysExistedNow
    $PreExistingKeyCount = $OtherKeysNow.Count
    $FirewallExistedBefore = [bool]$LiveFw.existed
    $PriorFwEnabled = [bool]$LiveFw.enabled
    $PriorFwProfile = [string]$LiveFw.profile
    $PriorFwAddresses = @($LiveFw.remote_addresses)
    $PriorFwPorts = @($LiveFw.local_ports | Where-Object { $_ })
    $PriorFwProgram = [string]$LiveFw.program
    $PriorFwAction = [string]$LiveFw.action
    $SshdWasActive = ($SshdExistedBefore -and ($SshdPriorStatus -eq 'Running' -or $SshdPriorStartType -eq 'Automatic'))
    $WasBrownfield = ($PreExistingKeyCount -gt 0 -or $SshdWasActive)
}
# A key that was already authorized belongs to the owner, so Undo must not remove it.
if (($ExistingKeys -notcontains $AuthorizedPublicKey) -and -not $AddedKeys.Contains($AuthorizedPublicKey)) {
    $AddedKeys.Add($AuthorizedPublicKey)
}

$ReplacesCustomConfig = $false
if ($ConfigExistedNow) {
    $CurrentConfigText = [System.IO.File]::ReadAllText($ConfigPath, [System.Text.Encoding]::UTF8)
    if ($HasPriorState) {
        $CurrentConfigHash = (Get-FileSha256 $ConfigPath)
        $ReplacesCustomConfig = ($RecordedConfigHash -and $CurrentConfigHash -ne $RecordedConfigHash)
    } else {
        $ReplacesCustomConfig = -not (Test-IsDefaultSshdConfig $CurrentConfigText)
    }
}
$ReplaceConfigMessage = "$ConfigPath has custom settings that this script would replace, including who may sign in and which ports are used. Nothing was changed. To continue, re-run with -ReplaceExistingConfig; the current file is backed up first."
if ($ReplacesCustomConfig -and -not $ReplaceExistingConfig -and -not $DryRun) {
    throw $ReplaceConfigMessage
}

# Merge pre-existing Private firewall subnets with newly requested subnets rather than wiping existing subnets.
$MergedAddresses = New-Object System.Collections.Generic.List[string]
if ($FirewallExistedBefore -and (Test-FirewallProfileIncludesPrivate $PriorFwProfile)) {
    foreach ($priorAddr in $PriorFwAddresses) {
        $cleanPrior = ("$priorAddr").Trim()
        if ($cleanPrior -and $cleanPrior -notmatch '^(?i)(Any|\*)$' -and -not $MergedAddresses.Contains($cleanPrior)) {
            $MergedAddresses.Add($cleanPrior)
        }
    }
}
if ($LiveFw.existed -and (Test-FirewallProfileIncludesPrivate ([string]$LiveFw.profile))) {
    foreach ($liveAddr in @($LiveFw.remote_addresses)) {
        $cleanLive = ("$liveAddr").Trim()
        if ($cleanLive -and $cleanLive -notmatch '^(?i)(Any|\*)$' -and -not $MergedAddresses.Contains($cleanLive)) {
            $MergedAddresses.Add($cleanLive)
        }
    }
}
foreach ($newSub in $AllowedSubnets) {
    if ($newSub -and -not $MergedAddresses.Contains($newSub)) {
        $MergedAddresses.Add($newSub)
    }
}
if ($IncludeTailscaleSubnet) {
    foreach ($tsSub in @('100.64.0.0/10', 'fd7a:115c:a1e0::/48')) {
        if (-not $MergedAddresses.Contains($tsSub)) {
            $MergedAddresses.Add($tsSub)
        }
    }
}
$Addresses = @($MergedAddresses)

if ($DryRun) {
    Write-Output "[DRY-RUN] Handheld SSH directory: $SshDir"
    Write-Output "[DRY-RUN] Brownfield OpenSSH detected: $WasBrownfield (pre-existing keys: $($OtherKeysNow.Count))"
    if ($ReplacesCustomConfig -and -not $ReplaceExistingConfig) {
        Write-Output "[DRY-RUN] Would stop: $ConfigPath has custom settings; -ReplaceExistingConfig is required to replace it."
    }
    Write-Output "[DRY-RUN] Would record baseline state to: $StatePath"
    Write-Output "[DRY-RUN] Would authorize key for user '$UserName' and allow Private subnets: $($Addresses -join ', ')"
    exit 0
}

if (-not $IsSandboxed) {
    $Cap = Get-WindowsCapability -Online | Where-Object { $_.Name -like 'OpenSSH.Server*' } | Select-Object -First 1
    if ($Cap -and $Cap.State -ne 'Installed') {
        Write-Output "Downloading a Windows part called OpenSSH Server. This can take several minutes..."
        try {
            Add-WindowsCapability -Online -Name $Cap.Name | Out-Null
        } catch {
            throw "Windows could not download OpenSSH Server. Check that the handheld is online, restart it, and run this again. ($_)"
        }
        $CapabilityInstalledBySetup = $true
    }
}

if ($SetOldFolderAside -and (Test-Path -LiteralPath $SshDir) -and @(Get-ChildItem -LiteralPath $SshDir -Force).Count -eq 0) {
    # Windows can make this folder itself while it adds the server. It is made again below, with strict permissions.
    try { [System.IO.Directory]::Delete($SshDir) } catch { Write-Verbose "Not empty any more, so it is set aside below." }
}
if ($SetOldFolderAside -and (Test-Path -LiteralPath $SshDir)) {
    $OldFolderName = "$(Split-Path -Leaf $SshDir).before-ally-companion-$((Get-Date).ToString('yyyyMMdd-HHmmss'))"
    try {
        if (-not $IsSandboxed -and $LiveSshd.existed) {
            Stop-Service sshd -Force
            Set-Service -Name sshd -StartupType Disabled
        }
        Rename-Item -LiteralPath $SshDir -NewName $OldFolderName
    } catch {
        if (-not $IsSandboxed -and $LiveSshd.existed) {
            Set-Service -Name sshd -StartupType $LiveSshd.start_type -ErrorAction SilentlyContinue
            if ($LiveSshd.status -eq 'Running') { Start-Service sshd -ErrorAction SilentlyContinue }
        }
        throw "$SshDir could not be set aside, because a program is using it. Restart this handheld, then run this again. ($_)"
    }
    # Without its folder, the server would use Windows' own settings, which allow passwords. So if this setup fails, or is
    # undone later, the server stays off.
    $LiveSshd = @{ existed = $LiveSshd.existed; status = 'Stopped'; start_type = 'Disabled' }
    $SshdPriorStatus = 'Stopped'
    $SshdPriorStartType = 'Disabled'
    if ($OthersCanChangeIt) {
        Write-Output "The folder for remote access could be changed by any program here, so it was set aside as $OldFolderName. Keys in it cannot sign in. Pair other computers again."
    } else {
        Write-Output "A folder for remote access was already there, but nothing used it. It was kept as $OldFolderName, and keys in it cannot sign in."
    }
}
if ($IsSandboxed) {
    New-Item -ItemType Directory -Path $SshDir -Force | Out-Null
} else {
    $MadeByOther = $false
    if ($SetOldFolderAside) {
        try { New-AdminOnlyFolder $SshDir } catch { $MadeByOther = $true }
    }
    if ($MadeByOther -or -not (Test-IsAdminOnly $SshDir)) {
        Stop-Service sshd -Force -ErrorAction SilentlyContinue
        Set-Service -Name sshd -StartupType Disabled -ErrorAction SilentlyContinue
        throw "Another program made $SshDir during the setup, so it was stopped. Check this handheld for harmful programs, then run this again."
    }
}

# Snapshot everything changed below so that any failure can be rolled back.
$FileSnapshot = [ordered]@{}
foreach ($trackedFile in @($KeyFile, $ConfigPath, $BackupPath, $StatePath)) {
    $FileSnapshot[$trackedFile] = Get-FileBytesOrNull $trackedFile
}

try {

$StateRecord = [ordered]@{
    schema_version = 2
    recorded_at = (Get-Date).ToString('o')
    was_brownfield = [bool]$WasBrownfield
    sshd_existed_before = [bool]$SshdExistedBefore
    sshd_prior_status = $SshdPriorStatus
    sshd_prior_start_type = $SshdPriorStartType
    sshd_config_existed_before = [bool]$ConfigExistedBefore
    authorized_keys_existed_before = [bool]$AuthKeysExistedBefore
    pre_existing_key_count = [int]$PreExistingKeyCount
    authorized_public_key = $AuthorizedPublicKey
    added_public_keys = @($AddedKeys)
    firewall_rule_existed_before = [bool]$FirewallExistedBefore
    prior_firewall_enabled = [bool]$PriorFwEnabled
    prior_firewall_profile = $PriorFwProfile
    prior_firewall_remote_addresses = @($PriorFwAddresses)
    prior_firewall_local_ports = @($PriorFwPorts)
    prior_firewall_program = $PriorFwProgram
    prior_firewall_action = $PriorFwAction
    openssh_capability_installed_by_setup = [bool]$CapabilityInstalledBySetup
    applied_sshd_config_sha256 = ''
}
$StateJson = ($StateRecord | ConvertTo-Json -Depth 5)
[System.IO.File]::WriteAllText($StatePath, (($StateJson -replace "`r?`n", "`r`n") + "`r`n"), (New-Object System.Text.UTF8Encoding($false)))

if ((Test-Path -LiteralPath $ConfigPath) -and -not (Test-Path -LiteralPath $BackupPath)) {
    Copy-Item -LiteralPath $ConfigPath -Destination $BackupPath
} elseif ($ReplacesCustomConfig) {
    # The original backup is kept for Undo; edits made since then get their own copy.
    $EditedCopy = "$ConfigPath.ally_companion.$((Get-Date).ToString('yyyyMMdd-HHmmss-fff')).bak"
    Copy-Item -LiteralPath $ConfigPath -Destination $EditedCopy
    Write-Output "Saved the edited sshd_config as $EditedCopy."
}

# Getting the server can take minutes. Another computer may have been added or removed since the list was read.
if (-not $SetOldFolderAside -and (Test-Path -LiteralPath $KeyFile)) {
    $ExistingKeys = @(Get-Content -LiteralPath $KeyFile -ErrorAction Stop | ForEach-Object { $_.Trim() } | Where-Object { $_ })
}
if ($ExistingKeys -notcontains $AuthorizedPublicKey) {
    $UpdatedKeys = @($ExistingKeys) + @($AuthorizedPublicKey)
    [System.IO.File]::WriteAllText($KeyFile, (($UpdatedKeys -join "`r`n") + "`r`n"), (New-Object System.Text.UTF8Encoding($false)))
} elseif (-not (Test-Path -LiteralPath $KeyFile)) {
    [System.IO.File]::WriteAllText($KeyFile, ($AuthorizedPublicKey + "`r`n"), (New-Object System.Text.UTF8Encoding($false)))
}

if ($IsSandboxed) {
    $MockAclPath = Join-Path $SshDir '_sandbox_icacls.json'
    $MockAclJson = ([ordered]@{
        path = $KeyFile
        inheritance = 'disabled'
        grants = @('NT AUTHORITY\SYSTEM:(F)', 'BUILTIN\Administrators:(F)')
    } | ConvertTo-Json -Depth 3)
    [System.IO.File]::WriteAllText($MockAclPath, (($MockAclJson -replace "`r?`n", "`r`n") + "`r`n"), (New-Object System.Text.UTF8Encoding($false)))
} else {
    # Whoever made the file could still own it, and an owner can always change it.
    icacls $KeyFile /setowner "*S-1-5-32-544" | Out-Null
    icacls $KeyFile /reset | Out-Null
    icacls $KeyFile /inheritance:r /grant "*S-1-5-18:(F)" /grant "*S-1-5-32-544:(F)" | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to apply strict permissions on $KeyFile"
    }
}

# Keep ListenAddress unset so boot order never blocks sshd; keep Match Group administrators last.
$HardenedConfig = @"
Port 22
PubkeyAuthentication yes
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitEmptyPasswords no
AllowUsers "$UserName"
MaxAuthTries 3
LoginGraceTime 30
ClientAliveInterval 60
ClientAliveCountMax 3
Subsystem sftp sftp-server.exe

Match Group administrators
  AuthorizedKeysFile __PROGRAMDATA__/ssh/administrators_authorized_keys
"@
# A new file belongs to the administrators. The old one could still belong to whoever made it.
if (Test-Path -LiteralPath $ConfigPath) { Remove-Item -LiteralPath $ConfigPath -Force }
[System.IO.File]::WriteAllText($ConfigPath, ($HardenedConfig -replace "`r?`n", "`r`n"), (New-Object System.Text.UTF8Encoding($false)))
$StateRecord['applied_sshd_config_sha256'] = (Get-FileSha256 $ConfigPath)
$StateJson = ($StateRecord | ConvertTo-Json -Depth 5)
[System.IO.File]::WriteAllText($StatePath, (($StateJson -replace "`r?`n", "`r`n") + "`r`n"), (New-Object System.Text.UTF8Encoding($false)))

if (-not $IsSandboxed) {
    $SshdExe = Join-Path $env:SystemRoot 'System32\OpenSSH\sshd.exe'
    if (Test-Path -LiteralPath $SshdExe) {
        # A fresh install has no host keys until sshd first starts, and "sshd -t" fails without them.
        # -A only creates missing key types and never replaces an existing host key. Only the exit codes count: beside a
        # window, a mere warning of these programs would end the setup without the 'Continue'.
        $KeygenExe = Join-Path $env:SystemRoot 'System32\OpenSSH\ssh-keygen.exe'
        if (Test-Path -LiteralPath $KeygenExe) {
            & { $ErrorActionPreference = 'Continue'; & $KeygenExe -A } | Out-Null
            if ($LASTEXITCODE -ne 0) { throw "Could not create SSH host keys (exit code $LASTEXITCODE)." }
            Protect-HostKeys $SshDir
        }
        & { $ErrorActionPreference = 'Continue'; & $SshdExe -t }
        if ($LASTEXITCODE -ne 0) {
            throw "sshd_config validation failed (exit code $LASTEXITCODE)."
        }
    }

    Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    Get-NetFirewallRule -DisplayName 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    New-NetFirewallRule `
        -Name 'OpenSSH-Server-In-TCP' `
        -DisplayName 'OpenSSH-Server-In-TCP' `
        -Enabled True `
        -Direction Inbound `
        -Protocol TCP `
        -LocalPort 22 `
        -Action Allow `
        -Profile Private `
        -RemoteAddress $Addresses | Out-Null

    Set-Service -Name sshd -StartupType Automatic
    Restart-Service sshd

    $PublicNets = @(Get-PublicNetworks)
} else {
    $MockFwPath = Join-Path $SshDir '_sandbox_firewall.json'
    $MockFwJson = ([ordered]@{
        existed = $true
        name = 'OpenSSH-Server-In-TCP'
        enabled = $true
        profile = 'Private'
        remote_addresses = @($Addresses)
    } | ConvertTo-Json -Depth 4)
    [System.IO.File]::WriteAllText($MockFwPath, (($MockFwJson -replace "`r?`n", "`r`n") + "`r`n"), (New-Object System.Text.UTF8Encoding($false)))

    $MockSvcPath = Join-Path $SshDir '_sandbox_sshd_service.json'
    $MockSvcJson = ([ordered]@{
        existed = $true
        status = 'Running'
        start_type = 'Automatic'
    } | ConvertTo-Json -Depth 3)
    [System.IO.File]::WriteAllText($MockSvcPath, (($MockSvcJson -replace "`r?`n", "`r`n") + "`r`n"), (New-Object System.Text.UTF8Encoding($false)))

    $PublicNets = @()
}

} catch {
    $SetupError = $_
    $RollbackProblems = New-Object System.Collections.Generic.List[string]
    foreach ($trackedFile in @($FileSnapshot.Keys)) {
        try {
            if ($null -ne $FileSnapshot[$trackedFile]) {
                [System.IO.File]::WriteAllBytes($trackedFile, $FileSnapshot[$trackedFile])
            } elseif (Test-Path -LiteralPath $trackedFile) {
                Remove-Item -LiteralPath $trackedFile -Force
            }
        } catch {
            $RollbackProblems.Add("$trackedFile ($_)")
        }
    }
    if (-not $IsSandboxed) {
        try {
            Restore-OpenSshFirewallRule $LiveFw
        } catch {
            $RollbackProblems.Add("OpenSSH-Server-In-TCP firewall rule ($_)")
        }
        try {
            if (Get-Service sshd -ErrorAction SilentlyContinue) {
                if ($LiveSshd.status -eq 'Running') { Restart-Service sshd } else { Stop-Service sshd -Force }
                Set-Service -Name sshd -StartupType $LiveSshd.start_type
            }
        } catch {
            $RollbackProblems.Add("sshd service ($_)")
        }
    }
    if ($CapabilityInstalledBySetup) {
        Write-Warning "The OpenSSH Server Windows feature stays installed. Remove it under Settings > System > Optional features if you do not want it."
    }
    if ($OldFolderName) {
        Write-Warning "Remote access is off, because its old folder could not be trusted. The folder is still there as $OldFolderName."
    }
    if ($RollbackProblems.Count -gt 0) {
        throw "Setup failed: $SetupError These could not be put back: $($RollbackProblems -join '; ')."
    }
    throw "Setup failed and its changes were rolled back: $SetupError"
}

Write-Output ""
Write-Output "This handheld now accepts your computer on Private networks ($($Addresses -join ', '))."
if ($OtherKeysNow.Count -gt 0) {
    Write-Output "It already accepted $($OtherKeysNow.Count) other key(s), for example of another computer of yours. They can still sign in."
}
if ($PublicNets.Count -gt 0) {
    $Names = ($PublicNets | ForEach-Object { "$($_.Name) ($($_.InterfaceAlias))" }) -join ', '
    Write-Warning "Windows treats this network as Public, which blocks your computer: $Names. If it is your home network, choose Private network under Settings > Network & internet > Wi-Fi > properties."
}
Write-Output "The computer that made the pairing file can now control this handheld as '$UserName', with administrator rights if that account has them."
Write-Output "To undo this later, open Ally Companion > Health & Settings > Technical details, which shows how to remove remote access."
