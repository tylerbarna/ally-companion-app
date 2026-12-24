"""Interactive local pre-flight, 1-click SSH key generation, bootstrap zip builder, and 6-digit PIN pairing."""

from __future__ import annotations

import base64
import contextlib
import getpass
import hashlib
import hmac
import http.client
import io
import ipaddress
import json
import os
import platform
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import __version__
from .config import CompanionConfig, save_config
from .macos_app import running_app_bundle
from .safety import (
    SafetyViolationError,
    bind_exclusive_http_server,
    lookup_own_addresses,
    pairing_part_missing,
    sanitize_ssh_field,
    send_http_json_response,
)
from .transport.ssh import SshTransport

DEFAULT_KEY_FILENAME = "id_ed25519_ally_companion"
DEFAULT_PAIR_PORT = 8766
DEFAULT_PAIR_TTL_SECONDS = 300
DEFAULT_PAIR_MAX_ATTEMPTS = 3

_OPENSSH_PUBKEY_RE = re.compile(
    r"^(ssh-ed25519|ecdsa-sha2-nistp256|ecdsa-sha2-nistp384|ecdsa-sha2-nistp521|ssh-rsa)\s+"
    r"([A-Za-z0-9+/=]+)(?:\s+([^\r\n]*))?$"
)
_CIDR_TOKEN_RE = re.compile(
    r"^(?:\d{1,3}(?:\.\d{1,3}){3}/\d{1,2}|[0-9a-fA-F:]+/\d{1,3})$"
)
_PIN_RE = re.compile(r"^\d{6}$")
_PAIR_FILE = "1-Double-Click-To-Pair-Handheld.cmd"

_HANDHELD_NAME_HINTS = ("ally", "rog", "legion", "claw", "deck", "handheld", "rc71", "rc72", "rc73")

# Exact copy of setup/Setup-Handheld-Remote.ps1 for installs that ship without the setup folder (a test keeps
# them identical).
_FALLBACK_SETUP_HANDHELD_PS1 = r"""#Requires -Version 5.1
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
"""


def _host_os_label() -> str:
    raw = platform.system()
    if raw == "Darwin":
        return "macOS"
    if raw == "Windows":
        return "Windows"
    if raw == "Linux":
        return "Linux"
    return raw or "Unknown"


def _resolve_ssh_dir(ssh_dir: str | Path | None = None) -> Path:
    if ssh_dir is not None and str(ssh_dir).strip():
        return Path(ssh_dir).expanduser()
    env_override = os.environ.get("ALLY_COMPANION_SSH_DIR", "").strip()
    if env_override:
        return Path(env_override).expanduser()
    return Path.home() / ".ssh"


def _find_openssh_binary(binary_name: str) -> str:
    found = shutil.which(binary_name)
    if found:
        return found
    if os.name == "nt":
        sys_root = os.environ.get("SystemRoot", r"C:\Windows")
        cand = Path(sys_root) / "System32" / "OpenSSH" / f"{binary_name}.exe"
        if cand.is_file():
            return str(cand)
    return ""


def validate_openssh_public_key(pubkey: str) -> str:
    """Validate a single-line OpenSSH public key and strictly reject private keys."""
    cleaned = (pubkey or "").strip()
    if len(cleaned) >= 2 and (
        (cleaned[0] == cleaned[-1] == '"') or (cleaned[0] == cleaned[-1] == "'")
    ):
        cleaned = cleaned[1:-1].strip()
    if not cleaned:
        raise SafetyViolationError("Public key cannot be empty.")
    if "PRIVATE KEY" in cleaned.upper():
        raise SafetyViolationError(
            "Private key material detected. Only share or upload the .pub public key line."
        )
    if "\r" in cleaned or "\n" in cleaned or any(ord(c) < 32 for c in cleaned):
        raise SafetyViolationError("Public key must be a single clean line.")
    match = _OPENSSH_PUBKEY_RE.fullmatch(cleaned)
    if not match:
        raise SafetyViolationError(
            "Invalid OpenSSH public key format (expected ssh-ed25519, ecdsa-sha2-*, or ssh-rsa)."
        )
    blob_b64 = match.group(2)
    try:
        decoded = base64.b64decode(blob_b64, validate=True)
    except ValueError as exc:
        raise SafetyViolationError("Invalid base64 payload in OpenSSH public key.") from exc
    if len(decoded) < 16:
        raise SafetyViolationError("OpenSSH public key payload is truncated.")
    return cleaned


def compute_pubkey_fingerprint(pubkey: str) -> str:
    """Compute the standard OpenSSH SHA256:<base64> fingerprint from a validated public key."""
    cleaned = validate_openssh_public_key(pubkey)
    blob_b64 = cleaned.split()[1]
    raw_blob = base64.b64decode(blob_b64)
    digest_b64 = base64.b64encode(hashlib.sha256(raw_blob).digest()).decode("ascii").rstrip("=")
    return f"SHA256:{digest_b64}"


def own_home_addresses() -> list[str]:
    """Return this device's addresses on the home network, the one it uses for the internet first."""
    found: list[str] = []
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe_sock:
        probe_sock.connect(("192.0.2.1", 80))  # sends nothing
        found.append(str(probe_sock.getsockname()[0]))
    home: list[str] = []
    for raw_ip in [*found, *lookup_own_addresses()]:
        try:
            addr = ipaddress.IPv4Address(raw_ip)
        except ipaddress.AddressValueError:
            continue
        if addr.is_loopback or addr.is_link_local or addr.is_multicast:
            continue
        # Not a Tailscale address (100.64.0.0/10)
        if addr.is_private and addr not in ipaddress.IPv4Network("100.64.0.0/10") and str(addr) not in home:
            home.append(str(addr))
    return home


def _detect_local_lan_subnets() -> list[str]:
    return sorted({str(ipaddress.IPv4Network(f"{ip}/24", strict=False)) for ip in own_home_addresses()})


def _find_tailscale_cli() -> str:
    found = shutil.which("tailscale")
    if found:
        return found
    for extra in (
        "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
        r"C:\Program Files\Tailscale\tailscale.exe",
    ):
        if os.path.isfile(extra):
            return extra
    return ""


def parse_tailscale_status_peers(raw_json: str) -> list[dict[str, Any]]:
    """Extract candidate Windows / handheld Tailscale peers from `tailscale status --json` in memory."""
    cleaned = (raw_json or "").strip()
    if not cleaned:
        return []
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, dict):
        return []

    peers_map = parsed.get("Peer")
    if not isinstance(peers_map, dict):
        return []

    candidates: list[dict[str, Any]] = []
    for peer in peers_map.values():
        if not isinstance(peer, dict):
            continue
        peer_os = str(peer.get("OS") or "").strip()
        host_name = str(peer.get("HostName") or "").strip()
        dns_raw = str(peer.get("DNSName") or "").strip().rstrip(".")
        short_dns = dns_raw.split(".", 1)[0] if dns_raw else ""
        ips_raw = peer.get("TailscaleIPs")
        ips = [str(x).strip() for x in (ips_raw if isinstance(ips_raw, list) else []) if str(x).strip()]
        if not ips:
            continue
        os_low = peer_os.lower()
        name_blob = f"{host_name} {short_dns}".lower()
        is_windows = os_low == "windows" or not os_low
        has_handheld_hint = any(tok in name_blob for tok in _HANDHELD_NAME_HINTS)
        if not (is_windows or has_handheld_hint):
            continue
        ipv4 = next((ip for ip in ips if ":" not in ip), ips[0])
        candidates.append({
            "hostname": host_name or short_dns or ipv4,
            "dns_name": short_dns,
            "os": peer_os or "unknown",
            "ip": ipv4,
            "ips": ips,
            "online": bool(peer.get("Online", False)),
            "is_handheld_candidate": bool(has_handheld_hint or os_low == "windows"),
        })

    candidates.sort(
        key=lambda item: (
            not item["online"],
            not any(tok in str(item["hostname"]).lower() for tok in _HANDHELD_NAME_HINTS),
            str(item["hostname"]).lower(),
        )
    )
    return candidates


def looks_like_handheld() -> bool:
    """Return True on a Windows device whose maker's name for it is one of the handhelds this app knows."""
    if sys.platform != "win32":
        return False
    import winreg

    from .discovery.handheld_profiles import classify_handheld_profile

    said: dict[str, str] = {}
    with contextlib.suppress(OSError), winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS") as key:
        for name in ("SystemManufacturer", "SystemProductName", "BaseBoardProduct", "SystemFamily"):
            with contextlib.suppress(OSError):
                said[name] = str(winreg.QueryValueEx(key, name)[0])
    profile = classify_handheld_profile(
        said.get("SystemManufacturer", ""), said.get("SystemProductName", ""), said.get("BaseBoardProduct", ""),
        system_family=said.get("SystemFamily", ""),
    )
    return profile.family_id != "generic_windows_handheld"


def run_local_preflight(
    cfg: CompanionConfig | None = None,
    *,
    ssh_dir: str | Path | None = None,
    tailscale_json_override: str | None = None,
    timeout: int = 5,
) -> dict[str, Any]:
    """Inspect local OS, Python >=3.10, OpenSSH client, pairing key state, LAN subnets, and Tailscale peers.

    Never writes anything to disk and never returns private key contents.

    Args:
        cfg: Optional active CompanionConfig for reporting current setup completeness.
        ssh_dir: Optional override directory for checking ``id_ed25519_ally_companion``.
        tailscale_json_override: Optional JSON string used by tests instead of invoking Tailscale CLI.
        timeout: Subprocess timeout in seconds when querying ``tailscale status --json``.
    """
    active_cfg = cfg or CompanionConfig()
    host_os = _host_os_label()
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = sys.version_info >= (3, 10)

    ssh_bin = _find_openssh_binary("ssh")
    keygen_bin = _find_openssh_binary("ssh-keygen")

    resolved_ssh_dir = _resolve_ssh_dir(ssh_dir)
    priv_path = resolved_ssh_dir / DEFAULT_KEY_FILENAME
    pub_path = resolved_ssh_dir / f"{DEFAULT_KEY_FILENAME}.pub"

    key_exists = priv_path.is_file() and pub_path.is_file()
    public_key = ""
    fingerprint = ""
    if pub_path.is_file():
        try:
            raw_pub = pub_path.read_text(encoding="utf-8").strip()
            public_key = validate_openssh_public_key(raw_pub)
            fingerprint = compute_pubkey_fingerprint(public_key)
        except (OSError, SafetyViolationError):
            key_exists = False
            public_key = ""
            fingerprint = ""

    lan_subnets = _detect_local_lan_subnets()

    tailscale_installed = False
    tailscale_running = False
    tailscale_peers: list[dict[str, Any]] = []
    if tailscale_json_override is not None:
        tailscale_installed = True
        tailscale_running = True
        tailscale_peers = parse_tailscale_status_peers(tailscale_json_override)
    else:
        ts_cli = _find_tailscale_cli()
        if ts_cli:
            tailscale_installed = True
            try:
                proc = subprocess.run(
                    [ts_cli, "status", "--json"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=max(1, int(timeout)),
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    parsed_ts = json.loads(proc.stdout)
                    backend_state = str(parsed_ts.get("BackendState") or "")
                    tailscale_running = backend_state.lower() == "running"
                    tailscale_peers = parse_tailscale_status_peers(proc.stdout)
            except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
                tailscale_running = False

    default_key_hint = (
        r"%USERPROFILE%\.ssh\id_ed25519_ally_companion"
        if host_os == "Windows"
        else "~/.ssh/id_ed25519_ally_companion"
    )
    mode = active_cfg.resolved_mode()
    is_configured = (mode == "local_handheld" and host_os == "Windows") or bool(active_cfg.host.strip())

    macos_app_path = Path.home() / "Applications" / "Ally Companion.app"
    return {
        "ok": True,
        "host_os": host_os,
        "can_run_local_handheld_mode": host_os == "Windows",
        "looks_like_handheld": looks_like_handheld(),
        "macos_app_installed": bool(host_os == "macOS" and macos_app_path.is_dir()),
        "running_as_mac_app": running_app_bundle() is not None,
        "macos_app_default_path": str(macos_app_path) if host_os == "macOS" else "",
        "is_configured": is_configured,
        "python": {
            "version": py_ver,
            "ok": py_ok,
            "executable": sys.executable,
        },
        "openssh": {
            "ssh_available": bool(ssh_bin),
            "ssh_keygen_available": bool(keygen_bin),
            "ready": bool(ssh_bin and keygen_bin),
        },
        "pairing_key": {
            "exists": key_exists,
            "key_path_hint": str(priv_path) if ssh_dir is not None else default_key_hint,
            "public_key": public_key,
            "fingerprint": fingerprint,
        },
        "network": {
            "lan_subnets": lan_subnets,
            "tailscale_installed": tailscale_installed,
            "tailscale_running": tailscale_running,
            "tailscale_peers": tailscale_peers,
        },
    }


def ensure_companion_ssh_key(
    *,
    ssh_dir: str | Path | None = None,
    key_name: str = DEFAULT_KEY_FILENAME,
    comment: str = "",
    timeout: int = 15,
) -> dict[str, Any]:
    """Generate ~/.ssh/id_ed25519_ally_companion (0o600) if missing and return ONLY public key metadata.

    Args:
        ssh_dir: Optional target ``.ssh`` directory override (defaults to ``~/.ssh``).
        key_name: Key filename stem (defaults to ``id_ed25519_ally_companion``).
        comment: Optional public key comment label.
        timeout: Subprocess execution timeout in seconds for ``ssh-keygen``.
    """
    clean_name = sanitize_ssh_field(key_name, "SSH key filename", allow_empty=False)
    if "/" in clean_name or "\\" in clean_name or ".." in clean_name:
        raise SafetyViolationError(f"Invalid SSH key filename: {key_name!r}")

    target_dir = _resolve_ssh_dir(ssh_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target_dir, 0o700)
    except OSError:
        pass

    priv_path = target_dir / clean_name
    pub_path = target_dir / f"{clean_name}.pub"
    created = False

    if not (priv_path.is_file() and pub_path.is_file()):
        keygen_bin = _find_openssh_binary("ssh-keygen")
        if not keygen_bin:
            raise SafetyViolationError(
                "SSH, the program that makes the connection, is missing. On Windows, open Settings > System > Optional features and add OpenSSH Client."
            )
        # Remove partial half-pair if only one of private/public existed
        if priv_path.exists() and not pub_path.exists():
            priv_path.unlink(missing_ok=True)
        if pub_path.exists() and not priv_path.exists():
            pub_path.unlink(missing_ok=True)

        eff_comment = sanitize_ssh_field(
            comment or f"ally-companion-{_host_os_label().lower()}",
            "SSH key comment",
            allow_empty=False,
        )
        proc = subprocess.run(
            [
                keygen_bin,
                "-q",
                "-t",
                "ed25519",
                "-N",
                "",
                "-C",
                eff_comment,
                "-f",
                str(priv_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(3, int(timeout)),
            check=False,
        )
        if proc.returncode != 0 or not pub_path.is_file():
            err_detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
            raise SafetyViolationError(f"The key for the connection could not be made: {err_detail}")
        created = True

    try:
        os.chmod(priv_path, 0o600)
        os.chmod(pub_path, 0o644)
    except OSError:
        pass

    pub_text = validate_openssh_public_key(pub_path.read_text(encoding="utf-8"))
    fingerprint = compute_pubkey_fingerprint(pub_text)
    return {
        "ok": True,
        "created": created,
        "key_path": str(priv_path),
        "pub_path": str(pub_path),
        "public_key": pub_text,
        "fingerprint": fingerprint,
    }


def _load_setup_handheld_ps1_source(repo_or_pkg_root: str | Path | None = None) -> str:
    search_roots: list[Path] = []
    if repo_or_pkg_root is not None:
        given = Path(repo_or_pkg_root).resolve()
        if given.is_file():
            given = given.parent
        search_roots.extend([
            given,
            given / "_internal",
            given / "Contents" / "Resources" / "app",
        ])
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        search_roots.append(Path(str(meipass)).resolve())
    here = Path(__file__).resolve()
    search_roots.extend(here.parents)
    for parent in search_roots:
        cand = parent / "setup" / "Setup-Handheld-Remote.ps1"
        if cand.is_file():
            try:
                return cand.read_text(encoding="utf-8")
            except OSError:
                continue
    return _FALLBACK_SETUP_HANDHELD_PS1


def _validate_allowed_subnet_csv(allowed_subnet: str) -> str:
    cleaned = (allowed_subnet or "").strip()
    if not cleaned:
        return ""
    tokens: list[str] = []
    for raw_tok in cleaned.split(","):
        tok = raw_tok.strip()
        if not tok:
            continue
        if not _CIDR_TOKEN_RE.fullmatch(tok):
            raise SafetyViolationError(
                f"Invalid CIDR subnet '{tok}'. Expected format like 192.168.1.0/24."
            )
        try:
            ipaddress.ip_network(tok, strict=False)
        except ValueError as exc:
            raise SafetyViolationError(f"Invalid CIDR subnet '{tok}': {exc}") from exc
        tokens.append(tok)
    return ",".join(tokens)


def _build_local_app_install_ps1(app_version: str, bundle_sha256: str) -> str:
    safe_ver = app_version.replace("'", "''")
    safe_sha = (bundle_sha256 or "").lower().replace("'", "''")
    return f"""#Requires -Version 5.1
param(
    [string]$BundlePath = ''
)
$ErrorActionPreference = 'Stop'
# This can run as administrator, so it only uses PowerShell modules that an administrator put there.
if ($env:SystemRoot) {{ $env:PSModulePath = "$PSHOME\\Modules;$env:SystemRoot\\System32\\WindowsPowerShell\\v1.0\\Modules;$env:ProgramFiles\\WindowsPowerShell\\Modules" }}
if (-not $BundlePath) {{
    $BundlePath = Join-Path $PSScriptRoot 'AllyCompanion-LocalApp.zip'
}}
if (-not (Test-Path -LiteralPath $BundlePath)) {{
    Write-Warning "Local app archive not found at $BundlePath; skipping local handheld installation."
    exit 0
}}

# Read once: what is checked here is what gets unpacked, even if another program changes the file in between.
$Bundle = [System.IO.File]::ReadAllBytes($BundlePath)
$ExpectedSha = '{safe_sha}'
if ($ExpectedSha) {{
    # Not Get-FileHash: that goes missing when this runs from a PowerShell 7 window.
    $Hasher = [System.Security.Cryptography.SHA256]::Create()
    try {{
        $ActualSha = ([System.BitConverter]::ToString($Hasher.ComputeHash($Bundle)) -replace '-', '').ToLowerInvariant()
    }} finally {{
        $Hasher.Dispose()
    }}
    if ($ActualSha -ne $ExpectedSha) {{
        throw "AllyCompanion-LocalApp.zip SHA-256 mismatch ($ActualSha vs $ExpectedSha)."
    }}
}}

$BaseParent = if ($env:LOCALAPPDATA) {{ Join-Path $env:LOCALAPPDATA 'AllyCompanion' }} else {{ Join-Path $env:USERPROFILE 'AllyCompanion' }}
$InstallDir = Join-Path $BaseParent 'app'
$StageDir = Join-Path $BaseParent 'app_stage'
$PrevDir = Join-Path $BaseParent 'app_prev'
New-Item -ItemType Directory -Path $BaseParent -Force | Out-Null

if (Test-Path -LiteralPath $StageDir) {{ Remove-Item -LiteralPath $StageDir -Recurse -Force }}
# Not Expand-Archive: a newer one, from PowerShell 7 or an update, may not work in Windows' own PowerShell.
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
$Archive = New-Object System.IO.Compression.ZipArchive((New-Object System.IO.MemoryStream(,$Bundle)))
try {{ [System.IO.Compression.ZipFileExtensions]::ExtractToDirectory($Archive, $StageDir) }} finally {{ $Archive.Dispose() }}

$LauncherRel = Join-Path $InstallDir 'launchers\\Launch Ally Companion.cmd'
$MetaObj = [ordered]@{{
    version = '{safe_ver}'
    bundle_sha256 = $ExpectedSha
    installed_at = (Get-Date).ToString('yyyy-MM-ddTHH:mm:sszzz')
    mode = 'local_handheld'
    install_dir = $InstallDir
    launcher_path = $LauncherRel
}}
[System.IO.File]::WriteAllText(
    (Join-Path $StageDir 'installed_version.json'),
    (($MetaObj | ConvertTo-Json -Depth 4) + "`n"),
    (New-Object System.Text.UTF8Encoding($false))
)

if (Test-Path -LiteralPath $PrevDir) {{ Remove-Item -LiteralPath $PrevDir -Recurse -Force }}
if (Test-Path -LiteralPath $InstallDir) {{ Move-Item -LiteralPath $InstallDir -Destination $PrevDir -Force }}
try {{
    Move-Item -LiteralPath $StageDir -Destination $InstallDir -Force
}} catch {{
    if ((Test-Path -LiteralPath $PrevDir) -and -not (Test-Path -LiteralPath $InstallDir)) {{
        Move-Item -LiteralPath $PrevDir -Destination $InstallDir -Force
    }}
    throw
}}
if (Test-Path -LiteralPath $PrevDir) {{ Remove-Item -LiteralPath $PrevDir -Recurse -Force }}

$CfgDir = Join-Path $env:USERPROFILE '.ally-companion'
New-Item -ItemType Directory -Path $CfgDir -Force | Out-Null
$CfgPath = Join-Path $CfgDir 'config.json'
$CfgObj = [ordered]@{{}}
if (Test-Path -LiteralPath $CfgPath) {{
    try {{
        $Parsed = [System.IO.File]::ReadAllText($CfgPath, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
        if ($Parsed) {{
            foreach ($p in $Parsed.PSObject.Properties) {{ $CfgObj[$p.Name] = $p.Value }}
        }}
    }} catch {{}}
}}
$CfgObj['mode'] = 'local_handheld'
if (-not $CfgObj.Contains('host')) {{ $CfgObj['host'] = '' }}
if (-not $CfgObj.Contains('ssh_user')) {{ $CfgObj['ssh_user'] = '' }}
if (-not $CfgObj.Contains('ssh_key')) {{ $CfgObj['ssh_key'] = '' }}
if (-not $CfgObj.Contains('port')) {{ $CfgObj['port'] = 22 }}
if (-not $CfgObj.Contains('data_root')) {{ $CfgObj['data_root'] = '' }}
if (-not $CfgObj.Contains('nexus_api_key')) {{ $CfgObj['nexus_api_key'] = '' }}
if (-not $CfgObj.Contains('xbox_remote_play_client')) {{ $CfgObj['xbox_remote_play_client'] = 'xbox_app' }}
if (-not $CfgObj.Contains('pc_streaming_host')) {{ $CfgObj['pc_streaming_host'] = '' }}
[System.IO.File]::WriteAllText(
    $CfgPath,
    (($CfgObj | ConvertTo-Json -Depth 6) + "`n"),
    (New-Object System.Text.UTF8Encoding($false))
)

# Made here and not by the app's own script: other programs of this user can change that one, and this can run as administrator.
if (Test-Path -LiteralPath $LauncherRel) {{
    $Shell = New-Object -ComObject WScript.Shell
    foreach ($Dir in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {{
        if (-not $Dir) {{ continue }}
        New-Item -ItemType Directory -Path $Dir -Force | Out-Null
        $Shortcut = $Shell.CreateShortcut((Join-Path $Dir 'Ally Companion.lnk'))
        $Shortcut.TargetPath = $LauncherRel
        $Shortcut.Arguments = ''  # what a shortcut that was there before had
        $Shortcut.WorkingDirectory = $InstallDir
        $Shortcut.WindowStyle = 7
        $Shortcut.Description = 'Launch Ally Companion local web console'
        $Shortcut.Save()
        Write-Output "Created shortcut: $(Join-Path $Dir 'Ally Companion.lnk')"
    }}
}}
Write-Output "Ally Companion is installed on this handheld."
"""


PAIR_WITH_PIN_PS1 = r"""#Requires -Version 5.1
# Opens pairing with a PIN on this handheld. This window has no special rights: it runs files that other programs of this
# user could change. What needs an administrator is done by Setup-Handheld-Remote.ps1, after Windows has asked.
param([int]$Port = 8766)
$ErrorActionPreference = 'Stop'
# From a PowerShell 7 window comes a list of modules that Windows' own PowerShell cannot load.
if ($env:SystemRoot) { $env:PSModulePath = "$PSHOME\Modules;$env:SystemRoot\System32\WindowsPowerShell\v1.0\Modules;$env:ProgramFiles\WindowsPowerShell\Modules" }
$SetupScript = Join-Path $PSScriptRoot 'Setup-Handheld-Remote.ps1'

function Get-ConnectedNetworks {
    return @(Get-NetConnectionProfile -ErrorAction SilentlyContinue | Where-Object {
        "$($_.IPv4Connectivity)" -ne 'Disconnected' -and $_.InterfaceAlias -notmatch 'Tailscale|vEthernet|Loopback'
    })
}

$homeNets = @()
while ($true) {
    $nets = @(Get-ConnectedNetworks)
    $open = @($nets | Where-Object { $_.NetworkCategory -eq 'Public' })
    if ($open.Count -eq 0) { break }
    foreach ($net in $open) {
        Write-Host ''
        Write-Host "Windows treats your network '$($net.Name)' as Public, which blocks your computer."
        Write-Host 'Is it your own network at home? Then it can be made a Private network now, like in the Windows settings.'
        Write-Host 'Not in a hotel, a cafe, at school or at work: others there could reach this handheld.'
        $answer = Read-Host "Type yes if '$($net.Name)' is your home network, or press Enter to leave it as it is"
        if ("$answer".Trim() -in @('yes', 'y')) { $homeNets += $net }
    }
    # One home network is enough. The others stay as they are.
    if ($homeNets.Count -gt 0 -or $open.Count -lt $nets.Count) { break }
    Write-Host 'Nothing was changed. Connect this handheld to your home network, or close this window.'
    $null = Read-Host 'Press Enter to look again'
}
$homeArgs = ''
if ($homeNets.Count -gt 0) {
    # The change needs the permission that Windows asks for below. A name can hold any character, so it is encoded.
    $list = @($homeNets | ForEach-Object { "$([int]$_.InterfaceIndex) $($_.Name)" }) -join "`n"
    $homeArgs = ' -HomeNetworks ' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($list))
}

Write-Host ''
Write-Host 'Getting this handheld ready. The first time can take several minutes.'
Write-Host 'Windows will ask for permission. Choose Yes.'
$helperArgs = "-NoProfile -ExecutionPolicy Bypass -File `"$SetupScript`" -InstallPython -PairingWindow $PID -PairingPort $Port$homeArgs"
try {
    $helper = Start-Process -FilePath 'powershell.exe' -ArgumentList $helperArgs -Verb RunAs -WindowStyle Minimized -PassThru
} catch {
    Write-Host 'Nothing was changed, because Windows did not get permission.'
    exit 1
}

# The installer checks its own files, so it can work while the other window gets Python.
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'Install-Handheld-LocalApp.ps1')
if ($LASTEXITCODE -ne 0) { throw 'Ally Companion could not be added to this handheld.' }

# The other window opens the pairing port once Python is there. The rule names it, and only an administrator can write
# this list, so what it says can be started. Every user may read it here, and that is quicker than asking the firewall.
$rules = 'HKLM:\SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\FirewallRules'
$python = ''
while (-not $python) {
    $rule = [string](Get-ItemProperty -LiteralPath $rules -Name 'AllyCompanion-Pairing' -ErrorAction SilentlyContinue).'AllyCompanion-Pairing'
    # A rule for the app itself is left over from the newer way to connect, and its program is not Python.
    if ($rule -match '\|App=([^|]+)\|' -and $Matches[1] -notlike '*\AllyCompanion.exe') { $python = [Environment]::ExpandEnvironmentVariables($Matches[1]) }
    elseif ($helper.HasExited) { throw 'Python could not be installed. Check that this handheld is online.' }
    else { Start-Sleep -Seconds 1 }
}
foreach ($net in $homeNets) {
    $still = @(Get-ConnectedNetworks | Where-Object { $_.InterfaceIndex -eq $net.InterfaceIndex -and $_.NetworkCategory -eq 'Public' })
    if ($still.Count -eq 0) { continue }
    Write-Host ''
    Write-Host "'$($still[0].Name)' is still a Public network, so your computer may not reach this handheld."
    Write-Host "Open Settings > Network & internet, choose that network's properties, and choose Private network."
    Write-Host 'If the choice is missing, someone else manages this handheld.'
    $null = Read-Host 'Press Enter to go on'
}

$parts = Join-Path $PSScriptRoot 'parts'
if (-not (Test-Path -LiteralPath (Join-Path $parts 'cryptography\__init__.py'))) {
    Write-Host 'Downloading the part that keeps pairing private...'
    & $python -I -m pip --isolated install --quiet --disable-pip-version-check --only-binary :all: --index-url https://pypi.org/simple --require-hashes --target $parts -r (Join-Path $PSScriptRoot 'parts.txt')
    if ($LASTEXITCODE -ne 0) { throw 'A download from the internet did not work. Check that this handheld is online.' }
}
$env:PYTHONPATH = (Join-Path $env:LOCALAPPDATA 'AllyCompanion\app\src') + ';' + $parts
$env:PYTHONDONTWRITEBYTECODE = '1'
& $python -m ally_companion pair-host --port $Port --keep-going
exit $LASTEXITCODE
"""


def build_pin_pairing_bundle(repo_or_pkg_root: str | Path | None = None) -> bytes:
    """Build the ``Pair-This-Handheld.zip`` that is the same for everyone and part of every release.

    It holds no key. The handheld shows a PIN instead, and the computer sends its key after both screens showed the
    same code. ``build_handheld_bootstrap_bundle`` makes the file with one computer's key in it, for a USB drive.
    """
    from .provisioning import _extract_version_from_zip_bytes, build_clean_handheld_app_zip_bytes

    app = build_clean_handheld_app_zip_bytes(repo_or_pkg_root)
    install = _build_local_app_install_ps1(_extract_version_from_zip_bytes(app), hashlib.sha256(app).hexdigest())
    cmd = """@echo off
setlocal EnableExtensions
title Ally Companion - Pair This Handheld
if exist "%~dp0Pair-With-PIN.ps1" goto extracted
echo.
echo Please extract Pair-This-Handheld.zip first before running this file.
echo Right-click Pair-This-Handheld.zip, choose "Extract All...", and double-click again.
echo.
pause
exit /b 1
:extracted
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Pair-With-PIN.ps1"
set "RC=%ERRORLEVEL%"
echo.
if %RC% EQU 0 goto done
echo This handheld is not paired yet.
echo   1. Check that the handheld is online.
echo   2. Double-click this file again.
echo If it stops again, the text above says why.
:done
echo.
pause
exit /b %RC%
"""
    files = {
        _PAIR_FILE: _crlf(cmd),
        "Pair-With-PIN.ps1": _crlf(PAIR_WITH_PIN_PS1),
        "Setup-Handheld-Remote.ps1": _crlf(_load_setup_handheld_ps1_source(repo_or_pkg_root)),
        "Install-Handheld-LocalApp.ps1": _crlf(install),
        "parts.txt": _crlf(_pin_pairing_parts()),
        "AllyCompanion-LocalApp.zip": app,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.external_attr = (0o100755 if name.endswith(".cmd") else 0o100644) << 16
            zf.writestr(info, data, zipfile.ZIP_DEFLATED)
    return buf.getvalue()


def _pin_pairing_parts() -> str:
    """Return exact versions and checksums of ``cryptography`` and what it needs, from the Mac app's list."""
    listed = (Path(__file__).resolve().parent / "mac_parts" / "wheels.txt").read_text(encoding="utf-8")
    parts = re.findall(r"(?m)^(?:cryptography|cffi|pycparser|typing-extensions)==.*(?:\n    .*)*", listed)
    return "\n".join(parts)


def _crlf(text: str) -> bytes:
    # With bare line feeds, cmd.exe can lose a "goto" label.
    return ("\r\n".join(text.splitlines()) + "\r\n").encode("utf-8")


def build_handheld_bootstrap_bundle(
    pubkey: str,
    allowed_subnet: str = "",
    include_tailscale: bool = True,
    include_local_app: bool = True,
    *,
    repo_or_pkg_root: str | Path | None = None,
) -> bytes:
    """Build a downloadable ``Pair-This-Handheld.zip`` bootstrap bundle for 1-double-click pairing.

    Contains ``1-Double-Click-To-Pair-Handheld.cmd`` and ``Setup-Handheld-Remote.ps1`` pre-populated
    with the validated OpenSSH public key, UAC elevation prompt, Python >=3.10 verification,
    ``sshd.exe -t`` self-test, and ``Private``-only Windows Firewall scoping. When
    ``include_local_app`` is True (the default), also bundles ``AllyCompanion-LocalApp.zip`` and
    ``Install-Handheld-LocalApp.ps1`` so the handheld gets its own local ``mode="local_handheld"``
    app installation and Start Menu / Desktop shortcuts automatically.
    """
    clean_pub = validate_openssh_public_key(pubkey)
    clean_subnet = _validate_allowed_subnet_csv(allowed_subnet)

    local_app_bytes = b""
    local_app_install_crlf = ""
    if include_local_app:
        from .provisioning import (
            _extract_version_from_zip_bytes,
            build_clean_handheld_app_zip_bytes,
        )

        local_app_bytes = build_clean_handheld_app_zip_bytes(repo_or_pkg_root)
        app_sha = hashlib.sha256(local_app_bytes).hexdigest().lower()
        app_ver = _extract_version_from_zip_bytes(local_app_bytes)
        install_ps1 = _build_local_app_install_ps1(app_ver, app_sha)
        local_app_install_crlf = "\r\n".join(install_ps1.splitlines()) + "\r\n"

    ps_escaped_pub = clean_pub.replace("'", "''")
    base_ps1 = _load_setup_handheld_ps1_source(repo_or_pkg_root)
    populated_ps1 = base_ps1.replace(
        "[string]$AuthorizedPublicKey = ''",
        f"[string]$AuthorizedPublicKey = '{ps_escaped_pub}'",
        1,
    )
    populated_crlf = "\r\n".join(populated_ps1.splitlines()) + "\r\n"

    extra_flags = ["-InstallPython"]
    if clean_subnet:
        extra_flags.append(f'-AllowedSubnet "{clean_subnet}"')
    if include_tailscale:
        extra_flags.append("-IncludeTailscaleSubnet")
    setup_cmd = " ".join(
        [
            'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Setup-Handheld-Remote.ps1"',
            *extra_flags,
        ]
    )

    local_install_cmd_lines: list[str] = []
    if include_local_app:
        local_install_cmd_lines = [
            '    if exist "%~dp0Install-Handheld-LocalApp.ps1" (',
            "        echo.",
            "        echo Adding Ally Companion to this handheld...",
            '        powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install-Handheld-LocalApp.ps1"',
            "        if errorlevel 1 echo Ally Companion was not added here. Your computer can add it once you connect.",
            "    )",
        ]

    cmd_lines = [
        "@echo off",
        "setlocal EnableExtensions",
        "title Ally Companion - Handheld Pairing Setup",
        'if not exist "%~dp0Setup-Handheld-Remote.ps1" (',
        "    echo.",
        "    echo Please extract Pair-This-Handheld.zip first before running this file.",
        '    echo Right-click Pair-This-Handheld.zip, choose "Extract All...", and double-click again.',
        "    echo.",
        "    pause",
        "    exit /b 1",
        ")",
        "net session >nul 2>&1",
        "if not errorlevel 1 goto have_permission",
        "echo Windows will ask for permission. Choose Yes to continue.",
        'set "ALLY_SELF_CMD=%~f0"',
        'powershell.exe -NoProfile -Command "try { Start-Process -FilePath $env:ALLY_SELF_CMD -Verb RunAs -ErrorAction Stop } catch { exit 1 }"',
        "if not errorlevel 1 exit /b 0",
        "echo.",
        "echo Nothing was changed, because Windows did not get permission.",
        "echo To try again, double-click this file and choose Yes.",
        "echo.",
        "pause",
        "exit /b 1",
        ":have_permission",
        "echo.",
        "echo Setting up this handheld so your computer can connect to it.",
        "echo Keep it plugged in and online. The first time can take several minutes.",
        "echo.",
        'set "ALLY_REPLACE="',
        # The check changes nothing; findstr only tells whether the script would stop.
        f'{setup_cmd} -DryRun 2>nul | findstr /C:"{_CUSTOM_CONFIG_MARKER}" >nul',
        "if errorlevel 1 goto run_setup",
        "echo.",
        "echo This handheld already has its own remote access settings. Replacing them can change who may sign in",
        "echo and which ports are used. The current file is backed up first.",
        'set "ALLY_ANSWER="',
        'set /p "ALLY_ANSWER=Type REPLACE to replace them, or press Enter to stop: "',
        'if /i "%ALLY_ANSWER%"=="REPLACE" goto allow_replace',
        "echo Nothing was changed.",
        "pause",
        "exit /b 1",
        ":allow_replace",
        'set "ALLY_REPLACE=-ReplaceExistingConfig"',
        ":run_setup",
        f"{setup_cmd} %ALLY_REPLACE%",
        'set "RC=%ERRORLEVEL%"',
        "echo.",
        "if %RC% EQU 0 (",
        *local_install_cmd_lines,
        "    echo.",
        '    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Setup-Handheld-Remote.ps1" -ShowResult',
        ") else (",
        # An unescaped ")" would close this block early and make cmd.exe reject the whole if/else.
        "    echo Setup did not finish, so this handheld is not paired yet.",
        "    echo   1. Check that the handheld is online.",
        "    echo   2. Restart it.",
        "    echo   3. Double-click this file again.",
        "    echo If it stops again, the red text above says why.",
        ")",
        "echo.",
        "pause",
        "exit /b %RC%",
    ]
    cmd_crlf = "\r\n".join(cmd_lines) + "\r\n"

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        cmd_info = zipfile.ZipInfo(_PAIR_FILE)
        cmd_info.date_time = (2026, 1, 1, 0, 0, 0)
        cmd_info.external_attr = 0o100755 << 16
        zf.writestr(cmd_info, cmd_crlf.encode("utf-8"))

        ps_info = zipfile.ZipInfo("Setup-Handheld-Remote.ps1")
        ps_info.date_time = (2026, 1, 1, 0, 0, 0)
        ps_info.external_attr = 0o100644 << 16
        zf.writestr(ps_info, populated_crlf.encode("utf-8"))

        if include_local_app:
            inst_info = zipfile.ZipInfo("Install-Handheld-LocalApp.ps1")
            inst_info.date_time = (2026, 1, 1, 0, 0, 0)
            inst_info.external_attr = 0o100644 << 16
            zf.writestr(inst_info, local_app_install_crlf.encode("utf-8"))

            app_info = zipfile.ZipInfo("AllyCompanion-LocalApp.zip")
            app_info.date_time = (2026, 1, 1, 0, 0, 0)
            app_info.external_attr = 0o100644 << 16
            zf.writestr(app_info, local_app_bytes)

    return buf.getvalue()


# Keep exact camel-case alias available for callers referencing build_handheld_Bootstrap_bundle.
build_handheld_Bootstrap_bundle = build_handheld_bootstrap_bundle


def _read_windows_ssh_host_key() -> str:
    pub_path = Path(os.environ.get("PROGRAMDATA") or r"C:\ProgramData") / "ssh" / "ssh_host_ed25519_key.pub"
    try:
        return validate_openssh_public_key(pub_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SafetyViolationError):
        return ""


# What the setup script's dry run prints when it would refuse to replace a customized sshd_config.
_CUSTOM_CONFIG_MARKER = "Would stop:"


class CustomSshdConfigError(SafetyViolationError):
    """The handheld has its own sshd_config, which is only replaced when its user explicitly agrees."""


def checked_script_command(script: Path, content: bytes, *arguments: str) -> str:
    """Return a ``-EncodedCommand`` value that runs a script file only if it holds exactly ``content``.

    The script lies in the user's folder. Another program of that user could change it while Windows asks for
    permission, and would then run as administrator. The approved command holds the checksum and all values itself.
    """

    def text(value: str) -> str:
        packed = base64.b64encode(value.encode("utf-8")).decode("ascii")
        return f"([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{packed}')))"

    given = " ".join(a if re.fullmatch(r"-[A-Za-z]+", a) else text(a) for a in arguments)
    command = f"""$ErrorActionPreference = 'Stop'
$bytes = [IO.File]::ReadAllBytes({text(str(script))})
$sum = [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($bytes)).Replace('-', '')
if ($sum -ne '{hashlib.sha256(content).hexdigest()}') {{ throw 'The setup file was changed by another program, so nothing was done.' }}
& ([ScriptBlock]::Create([Text.Encoding]::UTF8.GetString($bytes))) {given}
"""
    return base64.b64encode(command.encode("utf-16-le")).decode("ascii")


def _default_windows_apply_pubkey(
    pubkey: str,
    allowed_subnet: str,
    include_tailscale: bool,
    *,
    replace_config: bool = False,
) -> dict[str, Any]:
    if os.name != "nt":
        raise SafetyViolationError(
            "Applying handheld OpenSSH configuration requires running pair-host on Windows."
        )
    clean_pub = validate_openssh_public_key(pubkey)
    clean_subnet = _validate_allowed_subnet_csv(allowed_subnet)
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_root = Path(tmp_dir)
        ps1_path = tmp_root / "Setup-Handheld-Remote.ps1"
        key_path = tmp_root / "handheld-key.pub.txt"
        script = _load_setup_handheld_ps1_source().encode("utf-8")
        ps1_path.write_bytes(script)
        key_path.write_text(clean_pub + "\r\n", encoding="utf-8")

        ps_args = [
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ps1_path),
            "-AuthorizedKeyFile",
            str(key_path),
            "-InstallPython",
        ]
        if clean_subnet:
            ps_args.extend(["-AllowedSubnet", clean_subnet])
        if include_tailscale:
            ps_args.append("-IncludeTailscaleSubnet")
        if replace_config:
            ps_args.append("-ReplaceExistingConfig")
        else:
            # Ask before elevating: the elevated window closes without its message reaching this process.
            check = subprocess.run(
                ["powershell.exe", *ps_args, "-DryRun"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                check=False,
            )
            for line in check.stdout.splitlines():
                if _CUSTOM_CONFIG_MARKER in line:
                    raise CustomSshdConfigError(line.split(_CUSTOM_CONFIG_MARKER, 1)[1].strip())

        is_admin = False
        try:
            import ctypes
            is_admin = bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
        except (AttributeError, OSError):
            is_admin = False

        flags = ps_args[ps_args.index("-InstallPython"):]
        command = checked_script_command(ps1_path, script, "-AuthorizedPublicKey", clean_pub, *flags)
        powershell = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / r"System32\WindowsPowerShell\v1.0\powershell.exe")
        run_args = ["-NoProfile", "-ExecutionPolicy", "Bypass", "-OutputFormat", "Text", "-EncodedCommand", command]
        if is_admin:
            proc = subprocess.run(
                [powershell, *run_args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=900,
                check=False,
            )
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
                raise SafetyViolationError(f"Setup-Handheld-Remote.ps1 failed: {detail}")
        else:
            quoted_args = ", ".join(f"'{a}'" for a in run_args)
            elevate_cmd = (
                f"$p = Start-Process -FilePath '{powershell}' -ArgumentList @({quoted_args}) "
                "-Verb RunAs -Wait -PassThru; exit $p.ExitCode"
            )
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-Command", elevate_cmd],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=900,
                check=False,
            )
            if proc.returncode != 0:
                raise SafetyViolationError(
                    f"Elevated Setup-Handheld-Remote.ps1 exited with code {proc.returncode}."
                )

    return {
        "ok": True,
        "ssh_user": os.environ.get("USERNAME") or getpass.getuser(),
        "hostname": platform.node(),
        "ssh_host_key": _read_windows_ssh_host_key(),
    }


PAIR_SERVICE = "ally-companion-pair"
PAIR_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
PAIR_APPROVAL_SECONDS = 180
PAIR_APPLY_TIMEOUT_SECONDS = 1000  # Windows may first have to download its remote access
PAIR_RESULT_GRACE_SECONDS = 20
MAX_PAIR_SESSIONS = 10
_NONCE_BYTES = 32


def _hash_fields(label: str, *fields: bytes) -> bytes:
    hasher = hashlib.sha256(label.encode("ascii"))
    for item in fields:
        hasher.update(len(item).to_bytes(4, "big"))
        hasher.update(item)
    return hasher.digest()


def _pairing_request_fields(public_key: str, allowed_subnet: str, include_tailscale: bool) -> tuple[bytes, ...]:
    return (public_key.encode("utf-8"), allowed_subnet.encode("utf-8"), b"1" if include_tailscale else b"0")


def compute_pair_commitment(
    public_key: str,
    allowed_subnet: str,
    include_tailscale: bool,
    client_nonce: bytes,
) -> str:
    """Hash the desktop sends first, so it cannot choose its key after seeing the handheld's random value."""
    fields = _pairing_request_fields(public_key, allowed_subnet, include_tailscale)
    return _hash_fields("ally-companion-pair-commit-v1", *fields, client_nonce).hex()


def compute_pair_code(
    cert_sha256: bytes,
    public_key: str,
    allowed_subnet: str,
    include_tailscale: bool,
    client_nonce: bytes,
    server_nonce: bytes,
) -> str:
    """Return the 40-bit ``XXXX-XXXX`` code both screens show.

    It covers the TLS certificate the desktop saw and the SSH key the handheld received, so anyone relaying the
    connection produces two different codes. Because each side commits to its random value before learning the
    other's, a relay gets one 1-in-2^40 chance per session and cannot search for a matching pair offline.
    """
    fields = _pairing_request_fields(public_key, allowed_subnet, include_tailscale)
    digest = _hash_fields("ally-companion-pair-code-v1", cert_sha256, *fields, client_nonce, server_nonce)
    bits = int.from_bytes(digest[:5], "big")
    chars = "".join(PAIR_CODE_ALPHABET[(bits >> shift) & 31] for shift in range(35, -1, -5))
    return f"{chars[:4]}-{chars[4:]}"


def _decode_pair_nonce(raw: Any) -> bytes:
    try:
        nonce = bytes.fromhex(str(raw or ""))
    except ValueError:
        nonce = b""
    if len(nonce) != _NONCE_BYTES:
        raise SafetyViolationError("Invalid pairing nonce.")
    return nonce


class _PinPairingHandler(BaseHTTPRequestHandler):
    """The four questions a computer asks while it pairs. ``pair_owner`` of the server answers them."""

    server_version = f"AllyCompanionPair/{__version__}"

    @property
    def pair_server(self) -> Any:
        return self.server.pair_owner  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        send_http_json_response(self, status, payload)

    def do_GET(self) -> None:
        owner = self.pair_server
        if self.path.split("?", 1)[0] == "/pair/info":
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "service": PAIR_SERVICE, "version": __version__, "name": platform.node(), **owner.info()},
            )
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown pairing endpoint."})

    def do_POST(self) -> None:
        owner = self.pair_server
        route = {
            "/pair/start": owner.handle_start,
            "/pair/reveal": owner.handle_reveal,
            "/pair/status": owner.handle_status,
            "/pair/cancel": owner.handle_cancel,
        }.get(self.path.split("?", 1)[0])
        if route is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown pairing endpoint."})
            return

        try:
            length = int((self.headers.get("Content-Length") or "0").strip())
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid Content-Length."})
            return
        if length <= 0 or length > 16384:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Pairing payload size out of bounds."})
            return

        try:
            body = json.loads(self.rfile.read(length).decode("utf-8", errors="strict"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body."})
            return
        if not isinstance(body, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "JSON body must be an object."})
            return

        status_code, response_payload = route(body, str(self.client_address[0]))
        self._send_json(status_code, response_payload)


def pairing_listener(owner: Any, context: ssl.SSLContext, bind_host: str, port: int) -> Any:
    """Listen for a computer that wants to pair. ``owner`` answers it, see ``_PinPairingHandler``."""
    from .api.tls import DeferredTlsServerMixin

    class _PairingHTTPServer(DeferredTlsServerMixin, ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = os.name != "nt"

        def server_bind(self) -> None:
            bind_exclusive_http_server(self)

        def handle_error(self, request: Any, client_address: Any) -> None:
            return

    httpd = _PairingHTTPServer((bind_host, port), _PinPairingHandler)
    httpd.init_tls(context)
    httpd.pair_owner = owner  # type: ignore[attr-defined]
    return httpd


@dataclass
class _PairSession:
    session_id: str
    commitment: str
    server_nonce: bytes
    status: str = "started"
    code: str = ""
    public_key: str = ""
    allowed_subnet: str = ""
    include_tailscale: bool = True
    client_ip: str = ""
    approve_by: float = 0.0
    result: dict[str, Any] | None = None
    error: str = ""


class TemporaryPinPairingServer:
    """5-minute TLS pairing listener that installs an SSH key only after the handheld's user approves a code.

    The 6-digit PIN only stops strangers on the network from raising prompts. It does not authenticate either
    end; the comparison code does (see ``compute_pair_code``).
    """

    def __init__(
        self,
        *,
        bind_host: str = "0.0.0.0",
        port: int = DEFAULT_PAIR_PORT,
        ttl_seconds: int = DEFAULT_PAIR_TTL_SECONDS,
        max_attempts: int = DEFAULT_PAIR_MAX_ATTEMPTS,
        pin: str = "",
        apply_key_callback: Callable[..., dict[str, Any]] | None = None,
        confirm_callback: Callable[[str, str], bool] | None = None,
        replace_config_prompt: Callable[[str], bool] | None = None,
    ) -> None:
        """Bind the listener.

        Args:
            max_attempts: Wrong PINs allowed per network address (ten times that in total).
            confirm_callback: Called with ``(code, client_ip)`` to approve a key. Without it, approval comes from
                the console prompt in ``serve_until_done`` or from ``respond()``.
            replace_config_prompt: Called with the reason when the handheld has a customized sshd_config. Setup
                stops unless it returns True. ``serve_until_done`` asks on the console by default.
        """
        clean_pin = pin.strip() if pin else f"{secrets.randbelow(1_000_000):06d}"
        if not _PIN_RE.fullmatch(clean_pin):
            raise SafetyViolationError("Pairing PIN must be exactly 6 digits.")
        self.pin = clean_pin
        self.bind_host = bind_host
        self.ttl_seconds = max(5, int(ttl_seconds))
        self.max_attempts = max(1, int(max_attempts))
        self.paired = False
        self._attempts_by_ip: dict[str, int] = {}
        self._sessions_started = 0
        self._locked = False
        self._session: _PairSession | None = None
        self._delivered = threading.Event()
        self._guard = threading.Lock()
        self._apply_cb = apply_key_callback or _default_windows_apply_pubkey
        self._confirm_cb = confirm_callback
        self._replace_config_prompt = replace_config_prompt
        self.expires_at = time.monotonic() + self.ttl_seconds

        ssl_context, self._cert_sha256 = _create_ephemeral_pair_tls_context()
        self.httpd = pairing_listener(self, ssl_context, self.bind_host, int(port))
        self.port = int(self.httpd.server_address[1])
        self._thread: threading.Thread | None = None

    def info(self) -> dict[str, Any]:
        """What anyone on the home network may know: that a computer can be paired here, and how."""
        remaining = max(0, int(self.expires_at - time.monotonic()))
        return {"needs_pin": True, "expires_in": remaining, "locked": self.is_locked_or_expired()}

    def is_locked_or_expired(self) -> bool:
        with self._guard:
            self._expire_unapproved_unlocked()
            busy = self._session is not None and self._session.status in ("awaiting_confirmation", "applying")
            return self._locked or self.paired or (not busy and time.monotonic() > self.expires_at)

    def _expire_unapproved_unlocked(self) -> None:
        sess = self._session
        if sess and sess.status == "awaiting_confirmation" and time.monotonic() > sess.approve_by:
            sess.status = "denied"
            sess.error = "Nobody approved the request on the handheld in time."

    def handle_start(self, body: dict[str, Any], client_ip: str = "") -> tuple[int, dict[str, Any]]:
        """Check the PIN and exchange the desktop's commitment for this side's random value."""
        with self._guard:
            self._expire_unapproved_unlocked()
            if self.paired:
                return HTTPStatus.GONE, {"error": "Pairing session has already completed."}
            if time.monotonic() > self.expires_at:
                return HTTPStatus.GONE, {"error": "This PIN has run out. The handheld can show a new one."}
            used = self._attempts_by_ip.get(client_ip, 0)
            if self._locked or used >= self.max_attempts:
                return HTTPStatus.TOO_MANY_REQUESTS, {"error": "Too many wrong PINs. Start pairing on the handheld again."}
            if not hmac.compare_digest(str(body.get("pin") or "").strip().encode("utf-8"), self.pin.encode("utf-8")):
                self._attempts_by_ip[client_ip] = used + 1
                if sum(self._attempts_by_ip.values()) >= self.max_attempts * 10:
                    self._locked = True
                remaining = max(0, self.max_attempts - used - 1)
                return (
                    HTTPStatus.FORBIDDEN,
                    {"error": f"That is not the PIN on the handheld. {remaining} more {'try' if remaining == 1 else 'tries'}."},
                )
            if self._session is not None and self._session.status in ("awaiting_confirmation", "applying"):
                return HTTPStatus.CONFLICT, {"error": "Another computer is being paired with this handheld."}
            commitment = str(body.get("commitment") or "")
            if not re.fullmatch(r"[0-9a-f]{64}", commitment):
                return HTTPStatus.BAD_REQUEST, {
                    "error": "Update Ally Companion on your computer, then pair again."
                }
            self._sessions_started += 1
            if self._sessions_started > MAX_PAIR_SESSIONS:
                self._locked = True
                return HTTPStatus.TOO_MANY_REQUESTS, {"error": "Too many pairing requests. Start pairing on the handheld again."}
            self._session = _PairSession(
                session_id=secrets.token_hex(16),
                commitment=commitment,
                server_nonce=secrets.token_bytes(_NONCE_BYTES),
                client_ip=client_ip,
            )
            return HTTPStatus.OK, {
                "ok": True,
                "session_id": self._session.session_id,
                "server_nonce": self._session.server_nonce.hex(),
            }

    def _find_session_unlocked(self, body: dict[str, Any]) -> _PairSession | None:
        sess = self._session
        supplied = str(body.get("session_id") or "").encode("utf-8")
        if sess is None or not hmac.compare_digest(supplied, sess.session_id.encode("utf-8")):
            return None
        return sess

    def handle_reveal(self, body: dict[str, Any], client_ip: str = "") -> tuple[int, dict[str, Any]]:
        """Accept the key matching the commitment and start waiting for approval on the handheld."""
        try:
            clean_pub = validate_openssh_public_key(str(body.get("public_key") or ""))
            clean_subnet = _validate_allowed_subnet_csv(str(body.get("allowed_subnet") or ""))
            client_nonce = _decode_pair_nonce(body.get("client_nonce"))
        except SafetyViolationError as exc:
            return HTTPStatus.BAD_REQUEST, {"error": str(exc)}
        inc_ts = bool(body.get("include_tailscale", True))
        with self._guard:
            sess = self._find_session_unlocked(body)
            if sess is None or sess.status != "started":
                return HTTPStatus.CONFLICT, {"error": "This pairing request is no longer active."}
            expected = compute_pair_commitment(clean_pub, clean_subnet, inc_ts, client_nonce)
            if not hmac.compare_digest(expected, sess.commitment):
                self._session = None
                return HTTPStatus.BAD_REQUEST, {"error": "Pairing data changed in transit; nothing was installed."}
            sess.public_key, sess.allowed_subnet, sess.include_tailscale = clean_pub, clean_subnet, inc_ts
            sess.code = compute_pair_code(
                self._cert_sha256,
                clean_pub,
                clean_subnet,
                inc_ts,
                client_nonce,
                sess.server_nonce,
            )
            sess.approve_by = time.monotonic() + PAIR_APPROVAL_SECONDS
            sess.status = "awaiting_confirmation"
            session_id, code = sess.session_id, sess.code
        if self._confirm_cb is not None:

            def _ask() -> None:
                approved = False
                with contextlib.suppress(Exception):
                    approved = bool(self._confirm_cb(code, client_ip))  # type: ignore[misc]
                self.respond(session_id, approved)

            threading.Thread(target=_ask, name="ally-pin-pair-confirm", daemon=True).start()
        return HTTPStatus.ACCEPTED, {"ok": True, "status": "awaiting_confirmation"}

    def handle_status(self, body: dict[str, Any], client_ip: str = "") -> tuple[int, dict[str, Any]]:
        with self._guard:
            self._expire_unapproved_unlocked()
            sess = self._find_session_unlocked(body)
            if sess is None:
                return HTTPStatus.CONFLICT, {"error": "This pairing request is no longer active."}
            out: dict[str, Any] = {"ok": True, "status": sess.status}
            if sess.status == "done":
                out.update(sess.result or {})
                self._delivered.set()
            elif sess.error:
                out["error"] = sess.error
            return HTTPStatus.OK, out

    def handle_cancel(self, body: dict[str, Any], client_ip: str = "") -> tuple[int, dict[str, Any]]:
        with self._guard:
            sess = self._find_session_unlocked(body)
            if sess is not None and sess.status in ("started", "awaiting_confirmation"):
                sess.status = "denied"
                sess.error = "Pairing was cancelled on the computer."
        return HTTPStatus.OK, {"ok": True}

    def pending_approval(self) -> tuple[str, str, str] | None:
        """Return ``(session_id, code, client_ip)`` while a key waits for approval."""
        with self._guard:
            self._expire_unapproved_unlocked()
            sess = self._session
            if sess is None or sess.status != "awaiting_confirmation":
                return None
            return sess.session_id, sess.code, sess.client_ip

    def respond(self, session_id: str, approved: bool) -> bool:
        """Approve or refuse the waiting key. Returns True once the key has been installed."""
        with self._guard:
            self._expire_unapproved_unlocked()
            sess = self._session
            if sess is None or sess.session_id != session_id or sess.status != "awaiting_confirmation":
                return False
            if not approved:
                sess.status = "denied"
                sess.error = "The request was refused on the handheld."
                return False
            sess.status = "applying"
        result: dict[str, Any] | None = None
        error = ""
        try:
            applied = self._apply(sess)
            result = {
                "ssh_user": str(applied.get("ssh_user") or getpass.getuser()),
                "hostname": str(applied.get("hostname") or platform.node()),
                "ssh_port": int(applied.get("ssh_port") or 22),
                "ssh_host_key": str(applied.get("ssh_host_key") or ""),
            }
        except (SafetyViolationError, OSError, subprocess.SubprocessError, ValueError) as exc:
            error = str(exc) or "Setup on the handheld failed."
        with self._guard:
            sess.result, sess.error = result, error
            sess.status = "failed" if result is None else "done"
            self.paired = result is not None
        return result is not None

    def _apply(self, sess: _PairSession) -> dict[str, Any]:
        args = (sess.public_key, sess.allowed_subnet, sess.include_tailscale)
        try:
            return self._apply_cb(*args)
        except CustomSshdConfigError as exc:
            if self._replace_config_prompt is None or not self._replace_config_prompt(str(exc)):
                raise
            return self._apply_cb(*args, replace_config=True)

    def start_background(self) -> None:
        self._thread = threading.Thread(
            target=self.httpd.serve_forever,
            name="ally-pin-pair-server",
            daemon=True,
        )
        self._thread.start()

    def _prompt_on_console(self, session_id: str, code: str, client_ip: str) -> None:
        print(f"\nA computer at {client_ip or 'an unknown address'} wants to manage this handheld.")
        print(f"\n    Verification code:  {code}\n")
        print("Your computer shows a code too. Approve only if both are exactly the same.")
        try:
            answer = input("Type yes to approve, or press Enter to refuse: ")
        except EOFError:
            answer = ""
        approved = answer.strip().lower() in ("yes", "y")
        if approved:
            print("Setting up access. Windows asks for permission once more: choose Yes. This can take a few minutes...", flush=True)
        if self.respond(session_id, approved):
            print("Pairing finished. You can go on at your computer and close this window.")
            return
        with self._guard:
            reason = self._session.error if self._session else ""
        print(reason or "Nothing was installed.")

    def serve_until_done(self) -> int:
        """Serve until paired, expired, or locked, asking for approval on this console."""
        if self._replace_config_prompt is None and self._confirm_cb is None:
            self._replace_config_prompt = _ask_replace_config_on_console
        self.start_background()
        try:
            while not self.is_locked_or_expired():
                pending = self.pending_approval() if self._confirm_cb is None else None
                if pending is not None:
                    self._prompt_on_console(*pending)
                time.sleep(0.25)
            if self.paired:
                self._delivered.wait(PAIR_RESULT_GRACE_SECONDS)
                time.sleep(0.25)
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()
        return 0 if self.paired else 1

    def stop(self) -> None:
        with contextlib.suppress(OSError, RuntimeError):
            self.httpd.shutdown()
        with contextlib.suppress(OSError):
            self.httpd.server_close()


def run_pairing_window(*, bind_host: str, port: int, ttl_seconds: int, keep_going: bool) -> int:
    """Show the address and a PIN on the handheld until a computer is paired. ``keep_going`` offers a new PIN."""
    addresses = own_home_addresses()
    while True:
        srv = TemporaryPinPairingServer(bind_host=bind_host, port=port, ttl_seconds=ttl_seconds)
        minutes = max(1, round(srv.ttl_seconds / 60))
        print("\n================================================================")
        print("In Ally Companion on your computer, open the Setup Wizard and type:\n")
        print(f"    Handheld address :  {addresses[0] if addresses else 'not found, check the Wi-Fi'}")
        print(f"    PIN              :  {srv.pin}\n")
        if len(addresses) > 1:
            print(f"If that address does not work, try: {' or '.join(addresses[1:])}")
        print(f"The PIN works for {minutes} minute{'s' if minutes != 1 else ''}. Leave this window open.")
        print("================================================================", flush=True)
        result = srv.serve_until_done()
        if result == 0 or not keep_going:
            return result
        try:
            input("\nThis PIN has run out. Press Enter for a new one, or close this window: ")
        except EOFError:
            return result


def _create_ephemeral_pair_tls_context() -> tuple[ssl.SSLContext, bytes]:
    """Create a one-session TLS identity; its hash is part of the comparison code."""
    try:
        from .api.tls import create_tls_server_context, ensure_tls_identity
    except ModuleNotFoundError as exc:
        if (exc.name or "").split(".")[0] != "cryptography":
            raise
        raise SafetyViolationError(pairing_part_missing()) from exc
    with tempfile.TemporaryDirectory(prefix="ally_pair_") as tmp_dir:
        ident = ensure_tls_identity(tls_dir=Path(tmp_dir) / "tls", common_name="Ally Companion Pairing")
        context = create_tls_server_context(ident.cert_path, ident.key_path)
    return context, hashlib.sha256(ssl.PEM_cert_to_DER_cert(ident.cert_pem.decode("ascii"))).digest()


def _ask_replace_config_on_console(reason: str) -> bool:
    print(f"\nThis handheld already has its own SSH settings: {reason}")
    print("Replacing them can change who may sign in and which ports are used. The current file is backed up first.")
    try:
        answer = input("Type REPLACE to replace them, or press Enter to stop: ")
    except EOFError:
        return False
    return answer.strip().upper() == "REPLACE"


class PendingPinPairing:
    """Desktop side of one pairing: shows ``code`` and polls the handheld until its user decides."""

    def __init__(
        self,
        *,
        handheld_host: str,
        pin: str,
        pair_port: int = DEFAULT_PAIR_PORT,
        allowed_subnet: str = "",
        include_tailscale: bool = True,
        ssh_dir: str | Path | None = None,
        request_timeout: float = 15.0,
        needs_pin: bool = True,
    ) -> None:
        """Ask the handheld to pair. ``needs_pin`` is False for one that asks its user to choose the code instead."""
        self.host = sanitize_ssh_field(handheld_host, "Handheld IP or hostname", allow_empty=False)
        clean_pin = (pin or "").strip()
        if needs_pin and not _PIN_RE.fullmatch(clean_pin):
            raise SafetyViolationError("Enter the 6-digit numeric PIN displayed on your handheld.")
        self.pair_port = int(pair_port)
        if not (1 <= self.pair_port <= 65535):
            raise SafetyViolationError(f"Invalid pairing port: {pair_port}")
        self.ssh_dir = ssh_dir
        self._request_timeout = max(3.0, float(request_timeout))
        self._cert_sha256 = b""
        subnet = _validate_allowed_subnet_csv(allowed_subnet)
        self.key_info = ensure_companion_ssh_key(ssh_dir=ssh_dir)
        public_key = validate_openssh_public_key(self.key_info["public_key"])
        nonce = secrets.token_bytes(_NONCE_BYTES)
        started = self._post(
            "/pair/start",
            {
                "pin": clean_pin,
                "commitment": compute_pair_commitment(public_key, subnet, bool(include_tailscale), nonce),
            },
        )
        self.session_id = str(started.get("session_id") or "")
        server_nonce = _decode_pair_nonce(started.get("server_nonce"))
        self._post(
            "/pair/reveal",
            {
                "session_id": self.session_id,
                "public_key": public_key,
                "allowed_subnet": subnet,
                "include_tailscale": bool(include_tailscale),
                "client_nonce": nonce.hex(),
            },
        )
        self.code = compute_pair_code(
            self._cert_sha256, public_key, subnet, bool(include_tailscale), nonce, server_nonce
        )

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        # The certificate is self-signed, so the code comparison authenticates it. Every later connection in
        # this session must present the same one.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        conn = http.client.HTTPSConnection(
            self.host.strip("[]"), self.pair_port, timeout=self._request_timeout, context=context
        )
        try:
            conn.connect()
            der = conn.sock.getpeercert(binary_form=True) or b""  # type: ignore[union-attr]
            seen = hashlib.sha256(der).digest()
            if not self._cert_sha256:
                self._cert_sha256 = seen
            elif not hmac.compare_digest(seen, self._cert_sha256):
                raise SafetyViolationError("The handheld's identity changed during pairing. Pairing was stopped.")
            conn.request("POST", path, json.dumps(payload).encode("utf-8"), {"Content-Type": "application/json"})
            resp = conn.getresponse()
            raw = resp.read(65536)
        except (OSError, http.client.HTTPException) as exc:
            raise PairingConnectionError(
                f"Nothing answered at {self.host}. Check that the handheld is awake and still waits for your computer, that "
                "the address is right, and that both devices are on the same home Wi-Fi."
            ) from exc
        finally:
            conn.close()
        try:
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            parsed = None
        if not isinstance(parsed, dict):
            raise SafetyViolationError(f"Pairing server returned an unexpected reply (HTTP {resp.status}).")
        if resp.status >= 400:
            raise SafetyViolationError(str(parsed.get("error") or f"Pairing server returned HTTP {resp.status}."))
        return parsed

    def poll(self) -> dict[str, Any]:
        """Return the handheld's status; raise once it refused or its setup failed."""
        out = self._post("/pair/status", {"session_id": self.session_id})
        if out.get("status") in ("denied", "failed"):
            raise SafetyViolationError(str(out.get("error") or "The handheld did not accept this computer."))
        return out

    def wait(self, timeout: float = PAIR_APPLY_TIMEOUT_SECONDS) -> dict[str, Any]:
        """Poll until the handheld has installed the key, tolerating brief network drops during its setup."""
        deadline = time.monotonic() + max(3.0, float(timeout))
        while True:
            try:
                out = self.poll()
                if out.get("status") == "done":
                    return out
            except PairingConnectionError:
                if time.monotonic() >= deadline:
                    raise
            if time.monotonic() >= deadline:
                raise SafetyViolationError("The handheld did not finish pairing in time. Check its screen and retry.")
            time.sleep(1.0)

    def cancel(self) -> None:
        with contextlib.suppress(SafetyViolationError):
            self._post("/pair/cancel", {"session_id": self.session_id})


class PairingConnectionError(SafetyViolationError):
    """The pairing listener could not be reached (as opposed to answering with a refusal)."""


def _remember_ssh_host_key(host: str, port: int, host_key: str, ssh_dir: str | Path | None) -> bool:
    """Pin the handheld's SSH host key received over the verified channel unless one is already recorded."""
    try:
        key_type, blob = validate_openssh_public_key(host_key).split()[:2]
    except (SafetyViolationError, ValueError):
        return False
    keygen_bin = _find_openssh_binary("ssh-keygen")
    if not keygen_bin:
        return False
    label = host.strip("[]") if port == 22 else f"[{host.strip('[]')}]:{port}"
    known_hosts = _resolve_ssh_dir(ssh_dir) / "known_hosts"
    try:
        if known_hosts.is_file():
            found = subprocess.run(
                [keygen_bin, "-F", label, "-f", str(known_hosts)],
                capture_output=True,
                timeout=10,
                check=False,
            )
            if found.returncode == 0:
                return False
        needs_newline = known_hosts.is_file() and not known_hosts.read_bytes().endswith(b"\n")
        with known_hosts.open("a", encoding="utf-8", newline="\n") as fh:
            if needs_newline and known_hosts.stat().st_size:
                fh.write("\n")
            fh.write(f"{label} {key_type} {blob}\n")
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def finish_pin_pairing(
    cfg: CompanionConfig,
    pending: PendingPinPairing,
    exchange: dict[str, Any],
    *,
    save_to_disk: bool = True,
    probe_fn: Callable[[CompanionConfig], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Store the paired handheld in ``cfg`` and test SSH. Call only after the user confirmed the codes match."""
    clean_host = pending.host
    key_info = pending.key_info
    ssh_user = sanitize_ssh_field(
        str(exchange.get("ssh_user") or ""),
        "Handheld username",
        allow_empty=True,
        allow_spaces=True,
    )
    ssh_port = int(exchange.get("ssh_port") or 22)
    _remember_ssh_host_key(clean_host, ssh_port, str(exchange.get("ssh_host_key") or ""), pending.ssh_dir)
    device_name = str(exchange.get("hostname") or clean_host).strip() or clean_host

    cfg.upsert_device(
        name=device_name,
        mode="remote_ssh",
        host=clean_host,
        ssh_user=ssh_user,
        ssh_key=key_info["key_path"],
        port=ssh_port,
        activate=True,
    )

    if probe_fn is not None:
        probe = probe_fn(cfg)
    else:
        transport = SshTransport(
            host=cfg.host,
            ssh_user=cfg.ssh_user,
            ssh_key=cfg.ssh_key,
            port=cfg.port,
        )
        probe = transport.probe()

    if save_to_disk:
        save_config(cfg)

    return {
        "ok": bool(probe.get("ok", True)),
        "host": cfg.host,
        "ssh_user": cfg.ssh_user,
        "device_name": device_name,
        "fingerprint": key_info["fingerprint"],
        "connection": probe,
    }


def _confirm_code_on_terminal(code: str) -> bool:
    if not sys.stdin or not sys.stdin.isatty():
        raise SafetyViolationError("Pairing needs a person to compare the verification code on both screens.")
    print(f"\n    Verification code:  {code}\n")
    answer = input("Type yes if your handheld shows exactly the same code: ")
    return answer.strip().lower() in ("yes", "y")


def complete_pin_pairing(
    cfg: CompanionConfig,
    *,
    handheld_host: str,
    pin: str,
    pair_port: int = DEFAULT_PAIR_PORT,
    allowed_subnet: str = "",
    include_tailscale: bool = True,
    ssh_dir: str | Path | None = None,
    timeout: int = PAIR_APPLY_TIMEOUT_SECONDS,
    save_to_disk: bool = True,
    probe_fn: Callable[[CompanionConfig], dict[str, Any]] | None = None,
    confirm_callback: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """Pair with a handheld running pair-host, sending ONLY the .pub key, then test SSH and save config.json.

    ``confirm_callback`` receives the verification code and returns whether the handheld shows the same one;
    by default the user is asked on the terminal.
    """
    pending = PendingPinPairing(
        handheld_host=handheld_host,
        pin=pin,
        pair_port=pair_port,
        allowed_subnet=allowed_subnet,
        include_tailscale=include_tailscale,
        ssh_dir=ssh_dir,
    )
    confirmed = False
    try:
        confirmed = bool((confirm_callback or _confirm_code_on_terminal)(pending.code))
    finally:
        if not confirmed:
            pending.cancel()
    if not confirmed:
        raise SafetyViolationError(
            "Pairing was cancelled because the codes were not confirmed. If the handheld still asks, refuse there too."
        )
    return finish_pin_pairing(
        cfg,
        pending,
        pending.wait(timeout),
        save_to_disk=save_to_disk,
        probe_fn=probe_fn,
    )


def mask_secret_key(secret_value: str) -> str:
    """Return a non-reversible masked indicator for personal API keys (never echoing full secrets)."""
    cleaned = (secret_value or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 8:
        return "********"
    return f"{cleaned[:3]}...{cleaned[-4:]}"


def export_sanitized_config(
    cfg: CompanionConfig,
    *,
    include_nexus_key: bool = False,
) -> dict[str, Any]:
    """Serialize CompanionConfig to a clean dictionary with personal API keys stripped by default."""
    raw = asdict(cfg)
    if not include_nexus_key:
        raw["nexus_api_key"] = ""
    return raw


NOT_A_SETTINGS_FILE = (
    "This is not a settings file from Ally Companion, or it is damaged. Choose the file the app saved."
)
_CONNECTION_SETTINGS = {"mode", "host", "ssh_user", "ssh_key", "port", "devices", "active_device_id"}


def import_config_json(
    raw_json: str | dict[str, Any],
    *,
    existing_cfg: CompanionConfig | None = None,
) -> CompanionConfig:
    """Validate and construct a CompanionConfig from imported JSON text or object."""
    if isinstance(raw_json, str):
        cleaned = raw_json.strip()
        if not cleaned:
            raise SafetyViolationError(NOT_A_SETTINGS_FILE)
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            raise SafetyViolationError(NOT_A_SETTINGS_FILE) from exc
    elif isinstance(raw_json, dict):
        parsed = dict(raw_json)
    else:
        raise SafetyViolationError(NOT_A_SETTINGS_FILE)

    # Any other JSON file would replace every setting with an empty one.
    if not isinstance(parsed, dict) or not {"mode", "host"} <= parsed.keys():
        raise SafetyViolationError(NOT_A_SETTINGS_FILE)

    old = existing_cfg if existing_cfg is not None else CompanionConfig()
    in_use = asdict(old)
    connection = {k: in_use.pop(k) for k in _CONNECTION_SETTINGS}
    parsed = {**in_use, **parsed}  # what the file does not mention stays as it is
    if parsed["mode"] != "local_handheld" and not parsed["host"] and not parsed.get("devices"):
        parsed.update(connection)  # saved before a handheld was set up, so keep the one in use here

    # These belong to this computer, or are a choice made on it.
    cfg = CompanionConfig(
        mobile_enabled=old.mobile_enabled,
        nxm_handler_registered=old.nxm_handler_registered,
        game_info_enabled=old.game_info_enabled,
        update_check_enabled=old.update_check_enabled,
        copy_saves_here=old.copy_saves_here,
        look_for_saves_at_start=old.look_for_saves_at_start,
        hidden_features=parsed["hidden_features"],
        enabled_features=parsed["enabled_features"],
        appearance=parsed["appearance"],
    )
    mode = str(parsed.get("mode") or "remote_ssh").strip()
    if mode not in ("remote_ssh", "local_handheld", "auto"):
        raise SafetyViolationError(NOT_A_SETTINGS_FILE)
    cfg.mode = mode

    from .config import sanitize_ssh_key_path
    from .safety import assert_safe_windows_target

    emulation = str(parsed["custom_emulation_root"] or "").strip()
    cfg.custom_emulation_root = assert_safe_windows_target(emulation) if emulation else ""

    cfg.host = sanitize_ssh_field(str(parsed.get("host") or ""), "Handheld host", allow_empty=True)
    cfg.ssh_user = sanitize_ssh_field(
        str(parsed.get("ssh_user") or ""),
        "Handheld username",
        allow_empty=True,
        allow_spaces=True,
    )
    cfg.ssh_key = sanitize_ssh_key_path(str(parsed.get("ssh_key") or ""))

    raw_port_in = parsed.get("port")
    if isinstance(raw_port_in, bool):
        raise SafetyViolationError("SSH port in imported config must be an integer.")
    try:
        port_val = int(raw_port_in if raw_port_in is not None else 22)
    except (TypeError, ValueError) as exc:
        raise SafetyViolationError("SSH port in imported config must be an integer.") from exc
    if not (1 <= port_val <= 65535):
        raise SafetyViolationError(f"SSH port must be between 1 and 65535 (got {port_val}).")
    cfg.port = port_val

    data_root = str(parsed.get("data_root") or "").strip()
    if data_root:
        if re.match(r"^[A-Za-z]:", data_root) or data_root.startswith("\\\\"):
            data_root = assert_safe_windows_target(data_root)
        elif ".." in Path(data_root).parts or "\x00" in data_root:
            raise SafetyViolationError("Path traversal blocked in data_root.")
    cfg.data_root = data_root

    xbox_client = str(parsed.get("xbox_remote_play_client") or "xbox_app").strip()
    if xbox_client not in ("xbox_app", "better_xcloud", "greenlight"):
        xbox_client = "xbox_app"
    cfg.xbox_remote_play_client = xbox_client

    cfg.pc_streaming_host = sanitize_ssh_field(
        str(parsed.get("pc_streaming_host") or ""),
        "PC streaming host",
        allow_empty=True,
    )

    raw_excl = parsed.get("excluded_games")
    if isinstance(raw_excl, list):
        cfg.excluded_games = [str(x).strip() for x in raw_excl if str(x).strip()]

    raw_targets = parsed.get("custom_mod_targets")
    if isinstance(raw_targets, list):
        for item in raw_targets:
            if isinstance(item, dict) and item.get("name") and item.get("install_dir"):
                cfg.add_custom_mod_target(
                    str(item["name"]),
                    str(item["install_dir"]),
                    adapter=str(item.get("adapter") or "generic"),
                )

    raw_devices = parsed.get("devices")
    active_id = str(parsed.get("active_device_id") or "").strip()
    if isinstance(raw_devices, list) and raw_devices:
        for dev in raw_devices:
            if isinstance(dev, dict):
                cfg.upsert_device(dev, activate=False)
        if active_id and any(str(d.get("id") or "") == active_id for d in cfg.get_devices()):
            cfg.select_device(active_id)
        elif cfg.get_devices():
            cfg.select_device(str(cfg.get_devices()[0]["id"]))

    imported_nexus = str(parsed.get("nexus_api_key") or "").strip()
    if any(ord(c) < 32 for c in imported_nexus):
        raise SafetyViolationError("Nexus API key contains invalid control characters.")
    if imported_nexus and not imported_nexus.startswith("***") and "..." not in imported_nexus:
        cfg.nexus_api_key = imported_nexus
    elif existing_cfg is not None and existing_cfg.nexus_api_key:
        cfg.nexus_api_key = existing_cfg.nexus_api_key

    return cfg
