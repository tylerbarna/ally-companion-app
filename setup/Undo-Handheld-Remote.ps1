#Requires -Version 5.1
<#
.SYNOPSIS
Restores the OpenSSH keys, sshd_config, firewall rule, and service state recorded by Setup-Handheld-Remote.ps1.
Keys that were authorized before setup, or added by someone else since, are never removed.
Also turns off the Playtime helper, which other computers could not turn off any more. The play time it counted stays.
Does not remove the OpenSSH Server Windows feature, SSH host keys, or Python, and does not restore power or
startup-app settings changed inside Ally Companion.
Pass -RemoveLocalApp to also remove %LOCALAPPDATA%\Programs\AllyCompanion and Desktop/Start Menu shortcuts.
#>
param(
    [switch]$RemoveLocalApp,
    [string]$SandboxRoot = '',
    [switch]$DryRun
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

function Get-LocalAppCleanupPaths([bool]$Sandboxed, [string]$SbRoot) {
    $dirs = New-Object System.Collections.Generic.List[string]
    $shortcuts = New-Object System.Collections.Generic.List[string]
    $startMenuFolders = New-Object System.Collections.Generic.List[string]

    if ($Sandboxed) {
        $fullSb = [System.IO.Path]::GetFullPath($SbRoot)
        $dirs.Add((Join-Path $fullSb 'LocalAppData\AllyCompanion'))
        $dirs.Add((Join-Path $fullSb 'LocalAppData\Programs\AllyCompanion'))
        $shortcuts.Add((Join-Path $fullSb 'Desktop\Ally Companion.lnk'))
        $shortcuts.Add((Join-Path $fullSb 'StartMenu\Programs\Ally Companion.lnk'))
        $shortcuts.Add((Join-Path $fullSb 'StartMenu\Programs\Ally Companion\Ally Companion.lnk'))
        $shortcuts.Add((Join-Path $fullSb 'AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Ally Companion.lnk'))
        $shortcuts.Add((Join-Path $fullSb 'AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Ally Companion\Ally Companion.lnk'))
        $startMenuFolders.Add((Join-Path $fullSb 'StartMenu\Programs\Ally Companion'))
        $startMenuFolders.Add((Join-Path $fullSb 'AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Ally Companion'))
    } else {
        if ($env:LOCALAPPDATA) {
            $dirs.Add((Join-Path $env:LOCALAPPDATA 'AllyCompanion'))
            $dirs.Add((Join-Path $env:LOCALAPPDATA 'Programs\AllyCompanion'))
        }
        $desktopDir = [Environment]::GetFolderPath('Desktop')
        if (-not $desktopDir -and $env:USERPROFILE) {
            $desktopDir = Join-Path $env:USERPROFILE 'Desktop'
        }
        if ($desktopDir) {
            $shortcuts.Add((Join-Path $desktopDir 'Ally Companion.lnk'))
        }
        $programsDir = [Environment]::GetFolderPath('Programs')
        if (-not $programsDir -and $env:APPDATA) {
            $programsDir = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
        }
        if ($programsDir) {
            $shortcuts.Add((Join-Path $programsDir 'Ally Companion.lnk'))
            $appSubFolder = Join-Path $programsDir 'Ally Companion'
            $shortcuts.Add((Join-Path $appSubFolder 'Ally Companion.lnk'))
            $startMenuFolders.Add($appSubFolder)
        }
    }

    return @{
        app_dirs = @($dirs)
        shortcuts = @($shortcuts)
        start_menu_folders = @($startMenuFolders)
    }
}

# The Playtime helper: a sign-in task of this Windows user and one file. The helper ends by itself when its file is gone.
$PlaytimeTask = 'AllyCompanion-Playtime'
function Get-PlaytimeHelperPath([bool]$Sandboxed, [string]$SbRoot) {
    $userHome = if ($Sandboxed) { [System.IO.Path]::GetFullPath($SbRoot) } else { $env:USERPROFILE }
    if (-not $userHome) { return '' }
    $folder = Join-Path (Join-Path $userHome '.ally-companion') 'playtime'
    # This can run as administrator, so it does not follow a folder that leads somewhere else.
    foreach ($part in @((Split-Path -Parent $folder), $folder)) {
        $item = Get-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue
        if (-not $item -or ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) { return '' }
    }
    $helper = Join-Path $folder 'helper.py'
    if (Test-Path -LiteralPath $helper -PathType Leaf) { return $helper }
    return ''
}

$SandboxRoot = Strip-OuterQuotes $SandboxRoot
$IsSandboxed = [bool]($SandboxRoot -ne '')

if (-not $IsSandboxed -and -not $DryRun -and -not (Test-IsAdministrator)) {
    throw "Administrator privileges are required to undo Windows OpenSSH Server and firewall changes. Right-click PowerShell and select 'Run as Administrator'."
}

$SshDir = Resolve-HandheldSshDir $SandboxRoot
$ConfigPath = Join-Path $SshDir 'sshd_config'
$BackupPath = Join-Path $SshDir 'sshd_config.ally_companion.bak'
$KeyFile = Join-Path $SshDir 'administrators_authorized_keys'
$StatePath = Join-Path $SshDir 'ally_companion_ssh_state.json'

# What any program can change must not decide which settings, keys and addresses come back.
if ($IsSandboxed) {
    $OthersCanChangeIt = Test-Path -LiteralPath (Join-Path $SshDir '_sandbox_others_can_change_it')
} else {
    $OthersCanChangeIt = @(@($SshDir, $StatePath, $BackupPath) | Where-Object { (Test-Path -LiteralPath $_) -and -not (Test-IsAdminOnly $_) }).Count -gt 0
}

$StateObj = $null
if (-not $OthersCanChangeIt -and (Test-Path -LiteralPath $StatePath)) {
    $rawState = [System.IO.File]::ReadAllText($StatePath, [System.Text.Encoding]::UTF8)
    if ($rawState -and $rawState.Trim()) {
        $StateObj = $rawState | ConvertFrom-Json
    }
}

$KeysToRemove = New-Object System.Collections.Generic.List[string]
if ($StateObj) {
    foreach ($addedKey in @($StateObj.added_public_keys)) {
        $trimmedKey = ("$addedKey").Trim()
        if ($trimmedKey -and -not $KeysToRemove.Contains($trimmedKey)) {
            $KeysToRemove.Add($trimmedKey)
        }
    }
    # Version 1 state did not say whether the key was already present; later versions list only added keys.
    if ([int]$StateObj.schema_version -lt 2 -and $StateObj.authorized_public_key) {
        $singleKey = ("$($StateObj.authorized_public_key)").Trim()
        if ($singleKey -and -not $KeysToRemove.Contains($singleKey)) {
            $KeysToRemove.Add($singleKey)
        }
    }
}

$CurrentKeys = if (Test-Path -LiteralPath $KeyFile) {
    @(Get-Content -LiteralPath $KeyFile -ErrorAction SilentlyContinue | ForEach-Object { $_.Trim() } | Where-Object { $_ })
} else {
    @()
}
$HasBackup = Test-Path -LiteralPath $BackupPath
$NoActiveCompanionSshState = (-not $StateObj -and -not $HasBackup)

$RemainingKeys = if ($StateObj) {
    @($CurrentKeys | Where-Object { -not $KeysToRemove.Contains($_) })
} else {
    @($CurrentKeys | Where-Object { $_ -notmatch '(?:^|\s)ally-companion(?:[-_][^\s]+)?\s*$' })
}

$PreserveBrownfield = [bool](
    $StateObj -or
    (-not $StateObj -and $HasBackup -and $RemainingKeys.Count -gt 0)
)
$AppCleanup = Get-LocalAppCleanupPaths -Sandboxed $IsSandboxed -SbRoot $SandboxRoot

$PlaytimeHelper = Get-PlaytimeHelperPath -Sandboxed $IsSandboxed -SbRoot $SandboxRoot
$TurnOff = $OthersCanChangeIt -and ((Test-Path -LiteralPath $StatePath) -or $HasBackup)

if ($DryRun) {
    if ($TurnOff) {
        Write-Output "[DRY-RUN] Any program here can change $SshDir, so its records would not be used. Would turn remote access off."
    } elseif ($NoActiveCompanionSshState) {
        Write-Output "[DRY-RUN] No active Ally Companion OpenSSH state detected ($StatePath and $BackupPath are absent)."
        Write-Output "[DRY-RUN] Leaving OpenSSH-Server-In-TCP, $KeyFile, $ConfigPath, and sshd service untouched."
    } elseif ($PreserveBrownfield) {
        Write-Output "[DRY-RUN] Would remove only Ally Companion key(s) from $KeyFile (keeping $($RemainingKeys.Count) other key(s)) and restore $BackupPath if present."
        if ($StateObj) {
            Write-Output "[DRY-RUN] Would restore the recorded firewall rule (existed before: $([bool]$StateObj.firewall_rule_existed_before)) and sshd service (was: $($StateObj.sshd_prior_status), $($StateObj.sshd_prior_start_type))."
        } else {
            Write-Output "[DRY-RUN] No recorded state: would leave the firewall rule and sshd service as they are."
        }
    } else {
        Write-Output "[DRY-RUN] Setup backup found, but no recorded state and no other authorized keys."
        Write-Output "[DRY-RUN] Would remove OpenSSH-Server-In-TCP firewall rule, delete $KeyFile, restore $BackupPath if present, and stop/disable sshd."
    }
    if ($PlaytimeHelper) {
        Write-Output "[DRY-RUN] Would turn off the Playtime helper ($PlaytimeHelper) and its sign-in task. The play time it counted stays."
    }
    if ($RemoveLocalApp) {
        Write-Output "[DRY-RUN] Would also remove local Ally Companion installation ($($AppCleanup.app_dirs -join ', ')) and Desktop/Start Menu shortcuts."
    } else {
        Write-Output "[DRY-RUN] Keeping local Ally Companion app and shortcuts intact (pass -RemoveLocalApp to remove them)."
    }
    exit 0
}

if (-not $IsSandboxed) {
    # Normally gone since the pairing window was closed.
    Get-NetFirewallRule -Name 'AllyCompanion-Pairing' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
}

if (-not $IsSandboxed -and (Get-ScheduledTask -TaskName $PlaytimeTask -ErrorAction SilentlyContinue)) {
    Stop-ScheduledTask -TaskName $PlaytimeTask -ErrorAction SilentlyContinue | Out-Null
    Unregister-ScheduledTask -TaskName $PlaytimeTask -Confirm:$false -ErrorAction SilentlyContinue | Out-Null
}
if ($PlaytimeHelper) {
    try {
        Remove-Item -LiteralPath $PlaytimeHelper -Force
        Write-Output "Turned off the Playtime helper. The play time it counted is still in $(Split-Path -Parent $PlaytimeHelper)."
    } catch {
        # Taking remote access back matters more, so this never stops it.
        Write-Output "The Playtime helper could not be removed. Delete this file yourself: $PlaytimeHelper"
    }
}

if ($TurnOff) {
    if ($IsSandboxed) {
        $OffJson = ([ordered]@{ existed = $true; status = 'Stopped'; start_type = 'Disabled' } | ConvertTo-Json)
        [System.IO.File]::WriteAllText((Join-Path $SshDir '_sandbox_sshd_service.json'), $OffJson, (New-Object System.Text.UTF8Encoding($false)))
        Remove-Item -LiteralPath (Join-Path $SshDir '_sandbox_firewall.json') -Force -ErrorAction SilentlyContinue
    } else {
        if (Get-Service sshd -ErrorAction SilentlyContinue) {
            Stop-Service sshd -Force
            Set-Service -Name sshd -StartupType Disabled
        }
        Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    }
    Write-Output "Remote access is off now. Any program here could change $SshDir, so nothing in it was used or restored."
} elseif ($NoActiveCompanionSshState) {
    Write-Output "No active Ally Companion OpenSSH state detected; leaving OpenSSH keys, firewall rule, sshd_config, and sshd service untouched."
} elseif ($PreserveBrownfield) {
    if (Test-Path -LiteralPath $KeyFile) {
        if ($RemainingKeys.Count -gt 0) {
            [System.IO.File]::WriteAllText($KeyFile, (($RemainingKeys -join "`r`n") + "`r`n"), (New-Object System.Text.UTF8Encoding($false)))
            if ($IsSandboxed) {
                $MockAclPath = Join-Path $SshDir '_sandbox_icacls.json'
                $MockAclJson = ([ordered]@{
                    path = $KeyFile
                    inheritance = 'disabled'
                    grants = @('NT AUTHORITY\SYSTEM:(F)', 'BUILTIN\Administrators:(F)')
                } | ConvertTo-Json -Depth 3)
                [System.IO.File]::WriteAllText($MockAclPath, (($MockAclJson -replace "`r?`n", "`r`n") + "`r`n"), (New-Object System.Text.UTF8Encoding($false)))
            } else {
                icacls $KeyFile /inheritance:r /grant "*S-1-5-18:(F)" /grant "*S-1-5-32-544:(F)" | Out-Null
                if ($LASTEXITCODE -ne 0) {
                    throw "Failed to preserve strict permissions on $KeyFile"
                }
            }
        } elseif ($StateObj -and [bool]$StateObj.authorized_keys_existed_before) {
            [System.IO.File]::WriteAllText($KeyFile, "", (New-Object System.Text.UTF8Encoding($false)))
            if (-not $IsSandboxed) {
                icacls $KeyFile /inheritance:r /grant "*S-1-5-18:(F)" /grant "*S-1-5-32-544:(F)" | Out-Null
                if ($LASTEXITCODE -ne 0) {
                    throw "Failed to preserve strict permissions on $KeyFile"
                }
            }
        } else {
            Remove-Item -LiteralPath $KeyFile -Force
        }
    }

    if (Test-Path -LiteralPath $BackupPath) {
        Copy-Item -LiteralPath $BackupPath -Destination $ConfigPath -Force
        Remove-Item -LiteralPath $BackupPath -Force
    } elseif ($StateObj -and -not [bool]$StateObj.sshd_config_existed_before -and (Test-Path -LiteralPath $ConfigPath)) {
        Remove-Item -LiteralPath $ConfigPath -Force
    } elseif ($StateObj) {
        Write-Warning "The original sshd_config backup is missing, so $ConfigPath was left as it is."
    }

    if ($StateObj) {
        $FwExistedBefore = [bool]$StateObj.firewall_rule_existed_before
        $PriorFwAddresses = @($StateObj.prior_firewall_remote_addresses | Where-Object { $_ })
        $PriorFwProfileRaw = [string]$StateObj.prior_firewall_profile
        $PriorFwEnabled = if ($null -ne $StateObj.prior_firewall_enabled) { [bool]$StateObj.prior_firewall_enabled } else { $true }

        if ($IsSandboxed) {
            $MockFwPath = Join-Path $SshDir '_sandbox_firewall.json'
            if ($FwExistedBefore) {
                $RestoredFwAddrs = if ($PriorFwAddresses.Count -gt 0) { $PriorFwAddresses } else { @('Any') }
                $RestoredFwProfile = if ($PriorFwProfileRaw) { $PriorFwProfileRaw } else { 'Private' }
                $RestoredFwJson = ([ordered]@{
                    existed = $true
                    name = 'OpenSSH-Server-In-TCP'
                    enabled = $PriorFwEnabled
                    profile = $RestoredFwProfile
                    remote_addresses = @($RestoredFwAddrs)
                } | ConvertTo-Json -Depth 4)
                [System.IO.File]::WriteAllText($MockFwPath, (($RestoredFwJson -replace "`r?`n", "`r`n") + "`r`n"), (New-Object System.Text.UTF8Encoding($false)))
            } elseif (Test-Path -LiteralPath $MockFwPath) {
                Remove-Item -LiteralPath $MockFwPath -Force
            }
        } else {
            Restore-OpenSshFirewallRule @{
                existed = $FwExistedBefore
                enabled = $PriorFwEnabled
                profile = $PriorFwProfileRaw
                remote_addresses = $PriorFwAddresses
                local_ports = @($StateObj.prior_firewall_local_ports | Where-Object { $_ })
                program = [string]$StateObj.prior_firewall_program
                action = [string]$StateObj.prior_firewall_action
            }
        }

        $PriorStartType = [string]$StateObj.sshd_prior_start_type
        if ($PriorStartType -notin @('Automatic', 'Manual', 'Disabled')) {
            $PriorStartType = 'Automatic'
        }
        $PriorStatus = [string]$StateObj.sshd_prior_status

        if ($IsSandboxed) {
            $MockSvcPath = Join-Path $SshDir '_sandbox_sshd_service.json'
            $RestoredStatus = if ($PriorStatus -eq 'Running') { 'Running' } else { 'Stopped' }
            $RestoredSvcJson = ([ordered]@{
                existed = [bool]$StateObj.sshd_existed_before
                status = $RestoredStatus
                start_type = $PriorStartType
            } | ConvertTo-Json -Depth 3)
            [System.IO.File]::WriteAllText($MockSvcPath, (($RestoredSvcJson -replace "`r?`n", "`r`n") + "`r`n"), (New-Object System.Text.UTF8Encoding($false)))
        } elseif (Get-Service sshd -ErrorAction SilentlyContinue) {
            # Restart before restoring the start type: a Disabled service cannot be started.
            if ($PriorStatus -eq 'Running') {
                Restart-Service sshd
            } else {
                Stop-Service sshd -Force
            }
            Set-Service -Name sshd -StartupType $PriorStartType
        }
    } elseif (-not $IsSandboxed) {
        $LiveSvc = Get-Service sshd -ErrorAction SilentlyContinue
        if ($LiveSvc -and "$($LiveSvc.Status)" -eq 'Running') {
            Restart-Service sshd
        }
    }

    if (Test-Path -LiteralPath $StatePath) {
        Remove-Item -LiteralPath $StatePath -Force
    }
    if ($StateObj) {
        Write-Output "Removed Ally Companion SSH key(s) and restored the recorded sshd_config, firewall rule, and sshd service state."
    } else {
        Write-Output "Removed Ally Companion SSH key(s) and restored sshd_config. No earlier firewall or service state was recorded, so those were left as they are."
    }
} else {
    if ($IsSandboxed) {
        $MockFwPath = Join-Path $SshDir '_sandbox_firewall.json'
        if (Test-Path -LiteralPath $MockFwPath) {
            Remove-Item -LiteralPath $MockFwPath -Force
        }
        $MockAclPath = Join-Path $SshDir '_sandbox_icacls.json'
        if (Test-Path -LiteralPath $MockAclPath) {
            Remove-Item -LiteralPath $MockAclPath -Force
        }
    } else {
        Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
        Get-NetFirewallRule -DisplayName 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    }

    if (Test-Path -LiteralPath $KeyFile) {
        Remove-Item -LiteralPath $KeyFile -Force
    }

    if (Test-Path -LiteralPath $BackupPath) {
        Copy-Item -LiteralPath $BackupPath -Destination $ConfigPath -Force
        Remove-Item -LiteralPath $BackupPath -Force
    } elseif ($StateObj -and -not [bool]$StateObj.sshd_config_existed_before -and (Test-Path -LiteralPath $ConfigPath)) {
        Remove-Item -LiteralPath $ConfigPath -Force
    }

    if ($IsSandboxed) {
        $MockSvcPath = Join-Path $SshDir '_sandbox_sshd_service.json'
        $DisabledSvcJson = ([ordered]@{
            existed = [bool]($StateObj -and [bool]$StateObj.sshd_existed_before)
            status = 'Stopped'
            start_type = 'Disabled'
        } | ConvertTo-Json -Depth 3)
        [System.IO.File]::WriteAllText($MockSvcPath, (($DisabledSvcJson -replace "`r?`n", "`r`n") + "`r`n"), (New-Object System.Text.UTF8Encoding($false)))
    } elseif (Get-Service sshd -ErrorAction SilentlyContinue) {
        Stop-Service sshd -Force -ErrorAction SilentlyContinue
        Set-Service -Name sshd -StartupType Disabled
    }

    if (Test-Path -LiteralPath $StatePath) {
        Remove-Item -LiteralPath $StatePath -Force
    }
    Write-Output "No earlier state was recorded and no other keys remain: removed the OpenSSH firewall rule and Ally Companion key(s), restored the sshd_config backup, and disabled sshd."
}

if (-not $NoActiveCompanionSshState) {
    $LeftInPlace = New-Object System.Collections.Generic.List[string]
    if ($StateObj -and [bool]$StateObj.openssh_capability_installed_by_setup) {
        $LeftInPlace.Add('the OpenSSH Server Windows feature that setup installed (Settings > System > Optional features)')
    }
    $LeftInPlace.Add('SSH host keys')
    $LeftInPlace.Add('Python, if setup installed it')
    $LeftInPlace.Add('power presets and startup-app changes made in Ally Companion (restore those in the app)')
    Write-Output "Not changed by this script: $($LeftInPlace -join '; ')."
}

if ($RemoveLocalApp) {
    foreach ($appDir in $AppCleanup.app_dirs) {
        if ($appDir -and (Test-Path -LiteralPath $appDir)) {
            Remove-Item -LiteralPath $appDir -Recurse -Force
        }
    }
    foreach ($lnkPath in $AppCleanup.shortcuts) {
        if ($lnkPath -and (Test-Path -LiteralPath $lnkPath)) {
            Remove-Item -LiteralPath $lnkPath -Force
        }
    }
    foreach ($smFolder in $AppCleanup.start_menu_folders) {
        if ($smFolder -and (Test-Path -LiteralPath $smFolder)) {
            $remainingItems = @(Get-ChildItem -LiteralPath $smFolder -Force -ErrorAction SilentlyContinue)
            if ($remainingItems.Count -eq 0) {
                Remove-Item -LiteralPath $smFolder -Force -ErrorAction SilentlyContinue
            }
        }
    }
    Write-Output "Removed local Ally Companion installation and Desktop/Start Menu shortcuts."
}
