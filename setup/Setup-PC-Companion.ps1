#Requires -Version 5.1
<#
.SYNOPSIS
Generates an OpenSSH key pair on a native Windows Companion PC (no WSL required).
Saves handheld-key.pub.txt, copies the public key to the clipboard, and optionally updates ~/.ssh/config.
#>
param(
    [string]$HandheldHost = '',
    [string]$HandheldUser = '',
    [string]$SandboxRoot = '',
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

function Strip-OuterQuotes([string]$Val) {
    $c = ($Val -replace '^\s+|\s+$', '')
    if ($c.Length -ge 2 -and (($c.StartsWith('"') -and $c.EndsWith('"')) -or ($c.StartsWith("'") -and $c.EndsWith("'")))) {
        $c = $c.Substring(1, $c.Length - 2).Trim()
    }
    return $c
}

function Assert-SafeSshToken([string]$Value, [string]$Label, [switch]$AllowSpaces) {
    $clean = Strip-OuterQuotes $Value
    $badPattern = if ($AllowSpaces) { '[\r\n\t"\x27;&|`$<>\\]' } else { '[\s\r\n"\x27;&|`$<>\\]' }
    if (-not $clean -or $clean -match '^-' -or $clean -match $badPattern) {
        throw "$Label contains unsupported characters: '$Value'"
    }
    return $clean
}

$SandboxRoot = Strip-OuterQuotes $SandboxRoot
$IsSandboxed = [bool]($SandboxRoot -ne '')

$SshKeygen = if ($env:SystemRoot) { Join-Path $env:SystemRoot 'System32\OpenSSH\ssh-keygen.exe' } else { '' }
if (-not $SshKeygen -or -not (Test-Path -LiteralPath $SshKeygen)) {
    $FoundKeygen = Get-Command ssh-keygen -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source
    if ($FoundKeygen) {
        $SshKeygen = $FoundKeygen
    }
}
if ((-not $SshKeygen -or -not (Test-Path -LiteralPath $SshKeygen)) -and -not $DryRun) {
    Write-Warning "Built-in Windows OpenSSH Client was not found. Open Windows Settings -> System -> Optional features -> View features -> install 'OpenSSH Client', then run this script again."
    exit 1
}

if ($IsSandboxed) {
    $SandboxBase = [System.IO.Path]::GetFullPath($SandboxRoot)
    $SshDir = Join-Path $SandboxBase '.ssh'
    $DesktopDir = Join-Path $SandboxBase 'Desktop'
    $ExportPath = Join-Path $DesktopDir 'handheld-key.pub.txt'
} else {
    $SshDir = Join-Path $env:USERPROFILE '.ssh'
    $DesktopDir = [Environment]::GetFolderPath('Desktop')
    if (-not $DesktopDir -and $env:USERPROFILE) {
        $DesktopDir = Join-Path $env:USERPROFILE 'Desktop'
    }
    $ExportPath = if ($DesktopDir -and (Test-Path -LiteralPath $DesktopDir)) {
        Join-Path $DesktopDir 'handheld-key.pub.txt'
    } else {
        Join-Path $PSScriptRoot 'handheld-key.pub.txt'
    }
}
$KeyPath = Join-Path $SshDir 'id_ed25519_ally_companion'
$CfgPath = Join-Path $SshDir 'config'

$CleanHost = ''
$CleanUser = ''
if ($HandheldHost -and $HandheldUser) {
    $CleanHost = Assert-SafeSshToken $HandheldHost "HandheldHost"
    $CleanUser = Assert-SafeSshToken $HandheldUser "HandheldUser" -AllowSpaces
}

if ($DryRun) {
    Write-Output "[DRY-RUN] Companion SSH directory: $SshDir"
    Write-Output "[DRY-RUN] Would ensure Ed25519 pairing key at: $KeyPath"
    Write-Output "[DRY-RUN] Would export public key to: $ExportPath"
    if ($CleanHost -and $CleanUser) {
        Write-Output "[DRY-RUN] Would update 'Host ally-companion' ($CleanUser@$CleanHost) in: $CfgPath"
    }
    exit 0
}

New-Item -ItemType Directory -Path $SshDir -Force | Out-Null
if ($IsSandboxed) {
    New-Item -ItemType Directory -Path $DesktopDir -Force | Out-Null
}

if (-not (Test-Path -LiteralPath $KeyPath)) {
    $kgProc = Start-Process -FilePath $SshKeygen -ArgumentList @('-q', '-t', 'ed25519', '-N', '""', '-C', 'ally-companion-pc', '-f', "`"$KeyPath`"") -NoNewWindow -Wait -PassThru
    if ($kgProc.ExitCode -ne 0 -or -not (Test-Path -LiteralPath "$KeyPath.pub")) {
        throw "ssh-keygen failed with exit code $($kgProc.ExitCode)"
    }
    Write-Output "Created new pairing key at $KeyPath"
} else {
    Write-Output "Using existing pairing key at $KeyPath"
}

$PubKey = ([System.IO.File]::ReadAllText("$KeyPath.pub", [System.Text.Encoding]::UTF8)).Trim()
if (-not $IsSandboxed -and (Get-Command Set-Clipboard -ErrorAction SilentlyContinue)) {
    try {
        Set-Clipboard -Value $PubKey -ErrorAction Stop
    } catch {
        Write-Warning "Could not copy public key to clipboard automatically; use $ExportPath."
    }
}
[System.IO.File]::WriteAllText($ExportPath, ($PubKey + "`r`n"), (New-Object System.Text.UTF8Encoding($false)))

Write-Output ""
Write-Output "Pairing key saved to:"
Write-Output "  $ExportPath"
Write-Output ""
Write-Output "Public key:"
Write-Output "  $PubKey"
Write-Output ""

$Interactive = (-not $IsSandboxed -and -not $HandheldHost -and -not $HandheldUser -and $Host.Name -eq 'ConsoleHost')
if ($Interactive) {
    Write-Output "Optional: enter your handheld's IP address and Windows account name to save an 'ally-companion' shortcut."
    Write-Output "(Press Enter to skip and fill these in inside Ally Companion -> Setup Wizard later.)"
    $HandheldHost = (Read-Host "Handheld Wi-Fi IPv4 address (Settings -> Network & internet -> Wi-Fi -> Properties)").Trim()
    if ($HandheldHost) {
        $HandheldUser = (Read-Host "Handheld Windows account name (folder name under C:\Users\)").Trim()
    }
    if ($HandheldHost -and $HandheldUser) {
        $CleanHost = Assert-SafeSshToken $HandheldHost "HandheldHost"
        $CleanUser = Assert-SafeSshToken $HandheldUser "HandheldUser" -AllowSpaces
    }
}

if ($CleanHost -and $CleanUser) {
    if (Test-Path -LiteralPath $CfgPath) {
        $CfgBackup = "$CfgPath.bak"
        if (Test-Path -LiteralPath $CfgBackup) {
            $CfgBackup = "$CfgPath.bak.$((Get-Date).ToString('yyyyMMdd-HHmmss-fff'))"
        }
        Copy-Item -LiteralPath $CfgPath -Destination $CfgBackup
    }
    $Existing = if (Test-Path -LiteralPath $CfgPath) {
        [System.IO.File]::ReadAllText($CfgPath, [System.Text.Encoding]::UTF8)
    } else {
        ""
    }
    $NewBlock = @"
Host ally-companion
  HostName $CleanHost
  User "$CleanUser"
  IdentityFile "$KeyPath"
  IdentitiesOnly yes
  ServerAliveInterval 30
  ServerAliveCountMax 4
"@
    # Other aliases sharing a Host line keep their settings; ally-companion gets its own entry.
    $Existing = [System.Text.RegularExpressions.Regex]::Replace(
        $Existing,
        '(?im)^([ \t]*Host[ \t]+)([^\r\n]*)',
        [System.Text.RegularExpressions.MatchEvaluator]{
            param($m)
            $names = @($m.Groups[2].Value -split '\s+' | Where-Object { $_ })
            $others = @($names | Where-Object { $_ -ne 'ally-companion' })
            if ($others.Count -eq $names.Count -or $others.Count -eq 0 -or $others[0].StartsWith('#')) { return $m.Value }
            return $m.Groups[1].Value + ($others -join ' ')
        }
    )
    # The entry ends at the next Host or Match line. Comments and blank lines just above that line belong to it.
    $HostPattern = '(?ims)^[ \t]*Host[ \t]+ally-companion[ \t]*(?:#[^\r\n]*)?\r?$.*?(?=(?:^[ \t]*(?:#[^\r\n]*)?\r?\n)*(?:^[ \t]*(?:Host|Match)\b|(?:^[ \t]*#[^\r\n]*)?\z))'
    if ($Existing -match $HostPattern) {
        $Replacement = $NewBlock.TrimEnd() + "`r`n"
        $Updated = ([regex]$HostPattern).Replace(
            $Existing,
            [System.Text.RegularExpressions.MatchEvaluator]{ param($m) $Replacement },
            1
        )
        [System.IO.File]::WriteAllText($CfgPath, $Updated, (New-Object System.Text.UTF8Encoding($false)))
        Write-Output "Updated 'Host ally-companion' entry in $CfgPath (previous file saved as $CfgBackup)."
    } else {
        $Prefix = if ($Existing -and -not $Existing.EndsWith("`n")) { "`r`n`r`n" } elseif ($Existing) { "`r`n" } else { "" }
        [System.IO.File]::WriteAllText($CfgPath, ($Existing + $Prefix + $NewBlock + "`r`n"), (New-Object System.Text.UTF8Encoding($false)))
        Write-Output "Added 'Host ally-companion' entry to $CfgPath."
    }
}

Write-Output ""
Write-Output "Next step on your handheld (Administrator PowerShell inside the unzipped AllyCompanion folder):"
Write-Output "  powershell -ExecutionPolicy Bypass -File `".\setup\Setup-Handheld-Remote.ps1`" -AuthorizedPublicKey `"$PubKey`""
Write-Output "Or copy handheld-key.pub.txt to your handheld's Desktop and run:"
Write-Output "  powershell -ExecutionPolicy Bypass -File `".\setup\Setup-Handheld-Remote.ps1`" -AuthorizedKeyFile `"`$env:USERPROFILE\Desktop\handheld-key.pub.txt`""
if ($Interactive) {
    Write-Output ""
    Read-Host "Press Enter to close" | Out-Null
}
