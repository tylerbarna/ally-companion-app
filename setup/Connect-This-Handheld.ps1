#Requires -Version 5.1
<#
.SYNOPSIS
The part of "Connect to my computer" that needs an administrator. Ally Companion starts it, after Windows has asked.
It opens the pairing port for the home network, asks which code the computer shows, and runs Setup-Handheld-Remote.ps1.
The app that starts it can be changed by other programs of this user, so nothing the app says is trusted: this script makes
the random value itself, works the code out itself, and only the person at this window can let a computer in.
It writes no files itself, and takes the pairing port away again when it ends.
#>
param(
    [int]$Port = 0,
    [string]$Token = '',
    [string]$CertSha = '',
    [string]$Program = '',
    [int]$PairingPort = 8766,
    [string]$HomeNetworks = '',
    [string]$ForUser = '',
    [string]$SetupScript = '',
    [string]$SetupSha = '',
    [string]$Picture = '',
    [string]$PictureOf = 'code'
)

$ErrorActionPreference = 'Stop'
# This runs as administrator, so it only uses PowerShell modules that an administrator put there.
$env:PSModulePath = "$PSHOME\Modules;$env:SystemRoot\System32\WindowsPowerShell\v1.0\Modules;$env:ProgramFiles\WindowsPowerShell\Modules"
Add-Type -AssemblyName System.Windows.Forms, System.Drawing

$RuleName = 'AllyCompanion-Pairing'
$Alphabet = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
$ChooseSeconds = 180
$OpenMinutes = 60
$MaxRequests = 10
$MaxWrong = 3
$Me = @{ State = 'opening'; Id = ''; Commitment = ''; Nonce = ''; Error = ''; Code = ''; Requests = 0; Wrong = 0; ChooseBy = [DateTime]::MaxValue; Key = ''; Subnet = ''; Tailscale = $true; Window = $null; Work = $null; Handle = $null; Reader = $null; Writer = $null }

function Get-RandomBytes([int]$Count) {
    $bytes = New-Object byte[] $Count
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return ,$bytes
}

function ConvertTo-Hex([byte[]]$Bytes) { return ([BitConverter]::ToString($Bytes) -replace '-', '').ToLowerInvariant() }

function ConvertFrom-Hex([string]$Text) {
    if ($Text -notmatch '^([0-9a-f]{2})*$') { throw 'Not a hexadecimal value.' }
    $bytes = New-Object byte[] ($Text.Length / 2)
    for ($i = 0; $i -lt $bytes.Length; $i++) { $bytes[$i] = [Convert]::ToByte($Text.Substring(2 * $i, 2), 16) }
    return ,$bytes
}

# The same as _hash_fields in pairing_wizard.py: every part goes in with its length first.
function Get-PairHash([string]$Label, [object[]]$Parts) {
    $all = New-Object System.IO.MemoryStream
    $start = [Text.Encoding]::ASCII.GetBytes($Label)
    $all.Write($start, 0, $start.Length)
    foreach ($part in $Parts) {
        $size = [BitConverter]::GetBytes([uint32]$part.Length)
        [Array]::Reverse($size)
        $all.Write($size, 0, 4)
        $all.Write($part, 0, $part.Length)
    }
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { return ,$sha.ComputeHash($all.ToArray()) } finally { $sha.Dispose() }
}

function Get-CodeText([byte[]]$Digest) {
    $bits = [uint64]0
    foreach ($i in 0..4) { $bits = ($bits -shl 8) -bor [uint64]$Digest[$i] }
    $text = ''
    for ($shift = 35; $shift -ge 0; $shift -= 5) { $text += $Alphabet[[int](($bits -shr $shift) -band 31)] }
    return $text.Substring(0, 4) + '-' + $text.Substring(4)
}

function Get-Choices([string]$Code) {
    $choices = New-Object System.Collections.Generic.List[string]
    $choices.Add($Code)
    while ($choices.Count -lt 3) {
        $other = Get-CodeText (Get-RandomBytes 5)
        # Different from the first character on, so that a short look is enough to tell them apart.
        if (@($choices | Where-Object { $_[0] -eq $other[0] -or $_[1] -eq $other[1] }).Count -eq 0) { $choices.Add($other) }
    }
    $order = Get-RandomBytes 3
    return @(0..2 | Sort-Object { $order[$_] } | ForEach-Object { $choices[$_] })
}

# --- The window ---------------------------------------------------------------------------------------------------------

function New-Window([string]$Title, [string]$Text, [string[]]$BigButtons, [string]$SmallButton, [scriptblock]$OnAnswer, [string]$TimeLeft = '') {
    $graphics = [System.Drawing.Graphics]::FromHwnd([IntPtr]::Zero)
    $k = $graphics.DpiX / 96
    $graphics.Dispose()
    $area = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
    $width = [Math]::Min([int](620 * $k), $area.Width - 20)
    $edge = [int](28 * $k)
    $inner = $width - 2 * $edge

    $form = New-Object System.Windows.Forms.Form
    $form.Text = 'Ally Companion'
    $form.AutoScaleMode = 'None'
    $form.FormBorderStyle = 'FixedDialog'
    $form.MaximizeBox = $false
    $form.MinimizeBox = $false
    $form.ShowIcon = $false
    $form.TopMost = $true
    $form.StartPosition = 'CenterScreen'
    $form.BackColor = [System.Drawing.Color]::White
    $form.ForeColor = [System.Drawing.Color]::FromArgb(24, 32, 44)
    $form.Tag = ''

    $y = [int](24 * $k)
    foreach ($part in @(@($Title, 17, 'Bold', 'Title'), @($Text, 11.5, 'Regular', 'Text'), @($TimeLeft, 11.5, 'Bold', 'TimeLeft'))) {
        if (-not $part[0]) { continue }
        $label = New-Object System.Windows.Forms.Label
        $label.Name = $part[3]
        $label.Font = New-Object System.Drawing.Font('Segoe UI', $part[1], [System.Drawing.FontStyle]$part[2])
        $label.Text = $part[0]
        $label.UseMnemonic = $false
        $label.Location = New-Object System.Drawing.Point($edge, $y)
        $label.MaximumSize = New-Object System.Drawing.Size($inner, 0)
        $label.AutoSize = $true
        $form.Controls.Add($label)
        $y += $label.GetPreferredSize((New-Object System.Drawing.Size($inner, 0))).Height + [int](12 * $k)
    }
    $y += [int](6 * $k)
    $answer = { $f = $this.FindForm(); $f.Tag = 'answered'; $f.Hide(); & $OnAnswer "$($this.Text)" }.GetNewClosure()
    foreach ($name in $BigButtons) {
        $button = New-Object System.Windows.Forms.Button
        $button.Text = $name
        $button.UseMnemonic = $false
        $button.Font = New-Object System.Drawing.Font('Segoe UI', 18, [System.Drawing.FontStyle]::Bold)
        $button.FlatStyle = 'Flat'
        $button.BackColor = [System.Drawing.Color]::FromArgb(233, 240, 252)
        $button.FlatAppearance.BorderColor = [System.Drawing.Color]::FromArgb(38, 92, 190)
        $button.FlatAppearance.BorderSize = [int][Math]::Max(1, $k)
        $button.SetBounds($edge, $y, $inner, [int](64 * $k))
        $button.Add_Click($answer)
        $form.Controls.Add($button)
        $y += [int](76 * $k)
    }
    $button = New-Object System.Windows.Forms.Button
    $button.Text = $SmallButton
    $button.UseMnemonic = $false
    $button.Font = New-Object System.Drawing.Font('Segoe UI', 11.5)
    $button.FlatStyle = 'Flat'
    $button.FlatAppearance.BorderColor = [System.Drawing.Color]::FromArgb(140, 150, 165)
    $button.SetBounds($edge, $y + [int](4 * $k), $inner, [int](48 * $k))
    $button.Add_Click($answer)
    $form.Controls.Add($button)
    $form.ActiveControl = $button  # A key pressed by accident must never let a computer in.
    $form.ClientSize = New-Object System.Drawing.Size($width, ($y + [int](76 * $k)))
    # Closing the window is a no.
    $form.Add_FormClosing({ if ("$($this.Tag)" -eq '') { $this.Tag = 'answered'; & $OnAnswer '' } }.GetNewClosure())
    return $form
}

function Get-TimeLeft([DateTime]$Until) {
    $left = [Math]::Max(0, [int][Math]::Ceiling(($Until - [DateTime]::UtcNow).TotalSeconds))
    return 'Time left: {0}:{1:00}' -f [int][Math]::Floor($left / 60), ($left % 60)
}

function New-CodeWindow([string[]]$Choices, [scriptblock]$OnAnswer) {
    New-Window 'Which code does your computer show?' "Look at the screen of your computer and tap the same code here.`n`nTapping it lets that computer control this handheld. If your computer shows no code, or a different one, choose None of these." $Choices 'None of these' $OnAnswer (Get-TimeLeft ([DateTime]::UtcNow.AddSeconds($ChooseSeconds)))
}

function New-ReplaceWindow([scriptblock]$OnAnswer) {
    New-Window 'Replace the settings for remote access?' "Someone has already set up remote access (SSH) on this handheld and changed its settings. Ally Companion needs its own. That can change who may sign in.`n`nYour current settings are saved in a copy first. If you don't know what this is, choose Stop." @('Replace them') 'Stop' $OnAnswer
}

if ($Picture) {
    # For looking at the window without showing it on anybody's screen.
    $window = if ($PictureOf -eq 'replace') { New-ReplaceWindow { } } else { New-CodeWindow @('K7QM-3XFP', 'R2HD-9WTA', 'C5NV-E8JL') { } }
    [System.Windows.Forms.Control].GetMethod('CreateControl', [Reflection.BindingFlags]'NonPublic,Instance', $null, [Type[]]@([bool]), $null).Invoke($window, @($true)) | Out-Null
    $image = New-Object System.Drawing.Bitmap($window.Width, $window.Height)
    $window.DrawToBitmap($image, (New-Object System.Drawing.Rectangle(0, 0, $window.Width, $window.Height)))
    $image.Save($Picture)
    return
}

# --- What it does -------------------------------------------------------------------------------------------------------

function Set-HomeNetwork([int]$InterfaceIndex, [string]$Name) {
    # The person said that this is their home network. The name is checked again, because the handheld may have joined
    # another network in the meantime. A rule of an employer or school can forbid the change; the app looks afterwards.
    $net = @(Get-NetConnectionProfile -InterfaceIndex $InterfaceIndex -ErrorAction SilentlyContinue | Where-Object { $_.Name -ceq $Name })
    if ($net.Count -ne 1) { return }
    try { Set-NetConnectionProfile -InterfaceIndex $InterfaceIndex -NetworkCategory Private } catch { Write-Verbose "$_" }
}

function Remove-PairingRule { Get-NetFirewallRule -Name $RuleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule }

function Close-Window {
    if ($Me.Window) { $Me.Window.Tag = 'answered'; $Me.Window.Close(); $Me.Window.Dispose(); $Me.Window = $null }
}

function Show-Window($Form) {
    Close-Window
    $Me.Window = $Form
    # Windows hides the first window of a program that was started without one, so this shows it a second time.
    $Form.Show()
    $Form.Hide()
    $Form.Show()
    $Form.Activate()
}

function Start-Request($Ask) {
    if ("$($Ask.commitment)" -notmatch '^[0-9a-f]{64}$' -or "$($Ask.id)" -notmatch '^[0-9a-f]{8,64}$') { return }
    $Me.Id = "$($Ask.id)"
    $Me.Requests++
    if ($Me.Requests -gt $MaxRequests) { $Me.State = 'locked'; return }
    $Me.Commitment = "$($Ask.commitment)"
    $Me.Nonce = ConvertTo-Hex (Get-RandomBytes 32)
    $Me.Error = ''
    $Me.State = 'started'
}

function Open-Question($Ask) {
    $key = "$($Ask.public_key)"
    $subnet = "$($Ask.allowed_subnet)"
    $tail = [byte[]]@($(if ($Ask.include_tailscale) { 49 } else { 48 }))
    $mine = ConvertFrom-Hex $Me.Nonce
    try { $theirs = ConvertFrom-Hex "$($Ask.client_nonce)" } catch { $theirs = [byte[]]@() }
    $parts = @([Text.Encoding]::UTF8.GetBytes($key), [Text.Encoding]::UTF8.GetBytes($subnet), $tail)
    if ($theirs.Length -ne 32 -or (ConvertTo-Hex (Get-PairHash 'ally-companion-pair-commit-v1' ($parts + ,$theirs))) -ne $Me.Commitment) {
        $Me.Error = 'Something changed on the way, so nothing was installed. Try again.'
        $Me.State = 'denied'
        return
    }
    $Me.Key = $key
    $Me.Subnet = $subnet
    $Me.Tailscale = [bool]$Ask.include_tailscale
    $Me.Code = Get-CodeText (Get-PairHash 'ally-companion-pair-code-v1' (@(,(ConvertFrom-Hex $CertSha)) + $parts + ,$theirs + ,$mine))
    $Me.ChooseBy = [DateTime]::UtcNow.AddSeconds($ChooseSeconds)
    $Me.State = 'choosing'
    Show-Window (New-CodeWindow (Get-Choices $Me.Code) { param($Chosen) Receive-Choice $Chosen })
}

function Receive-Choice([string]$Chosen) {
    if ($Me.State -ne 'choosing') { return }
    if ($Chosen -ceq $Me.Code) { Start-Setup $false; return }
    $Me.State = 'denied'
    if ($Chosen -and $Chosen -ne 'None of these') {
        $Me.Wrong++
        $Me.Error = 'A different code was chosen on the handheld, so nothing was connected. Try again and compare the codes.'
        if ($Me.Wrong -ge $MaxWrong) { $Me.State = 'locked' }
    } else {
        $Me.Error = 'The request was refused on the handheld.'
    }
}

function Start-Setup([bool]$Replace) {
    $given = @{ AuthorizedPublicKey = $Me.Key }
    if ($Me.Subnet) { $given.AllowedSubnet = $Me.Subnet }
    if ($Me.Tailscale) { $given.IncludeTailscaleSubnet = $true }
    if ($Replace) { $given.ReplaceExistingConfig = $true }
    # Beside this window, so that it does not freeze while Windows downloads its remote access.
    $Me.Work = [PowerShell]::Create()
    $null = $Me.Work.AddScript($SetupText).AddParameters($given)
    $Me.Handle = $Me.Work.BeginInvoke()
    $Me.State = 'applying'
}

function Complete-Setup {
    $problem = ''
    try { $null = $Me.Work.EndInvoke($Me.Handle) } catch {
        $cause = $_.Exception
        while ($cause.InnerException) { $cause = $cause.InnerException }
        $problem = $cause.Message
    }
    $Me.Work.Dispose()
    $Me.Work = $null
    if (-not $problem) { $Me.State = 'done'; return }
    if ($problem -match '-ReplaceExistingConfig') {
        $Me.State = 'asking'
        Show-Window (New-ReplaceWindow { param($Chosen)
            if ($Chosen -eq 'Replace them') { Start-Setup $true; return }
            $Me.Error = 'This handheld keeps its own settings for remote access, so it was not connected.'
            $Me.State = 'denied'
        })
        return
    }
    $Me.Error = $problem
    $Me.State = 'failed'
}

function Invoke-Exchange {
    # One line each way: how it stands here, and what the app would like next.
    $line = @{ token = $Token; state = $Me.State; id = $Me.Id; nonce = $Me.Nonce; error = $Me.Error } | ConvertTo-Json -Compress
    $Me.Writer.WriteLine($line)
    $said = $Me.Reader.ReadLine()
    if ($null -eq $said) { throw 'The app was closed.' }
    return ($said | ConvertFrom-Json)
}

function Step {
    if ($Me.Work -and $Me.Handle.IsCompleted) { Complete-Setup }
    if ($Me.State -eq 'choosing' -and [DateTime]::UtcNow -gt $Me.ChooseBy) {
        Close-Window
        $Me.Error = 'Nobody chose a code on the handheld in time. Get a new code on the computer.'
        $Me.State = 'denied'
    }
    if ($Me.State -eq 'choosing' -and $Me.Window) {
        $clock = Get-TimeLeft $Me.ChooseBy
        if ($Me.Window.Controls['TimeLeft'].Text -ne $clock) { $Me.Window.Controls['TimeLeft'].Text = $clock }
    }
    $ask = $null
    if ($Me.Reader) {
        try { $ask = Invoke-Exchange } catch { $Me.Reader = $null }
    }
    if (-not $Me.Reader) {
        # Without the app there is nobody left to connect to. Only a setup that has begun is finished.
        if ($Me.State -ne 'applying') { [System.Windows.Forms.Application]::ExitThread() }
        return
    }
    switch ("$($ask.want)") {
        'start' { if ("$($ask.id)" -ne $Me.Id -and $Me.State -in @('open', 'started', 'denied', 'failed')) { Start-Request $ask } }
        'reveal' { if ("$($ask.id)" -eq $Me.Id -and $Me.State -eq 'started') { Open-Question $ask } }
        'cancel' {
            if ("$($ask.id)" -eq $Me.Id -and $Me.State -in @('started', 'choosing')) {
                Close-Window
                $Me.Error = 'It was cancelled on the computer.'
                $Me.State = 'denied'
            }
        }
        'close' { if ($Me.State -ne 'applying') { [System.Windows.Forms.Application]::ExitThread() } }
    }
    if ([DateTime]::UtcNow -gt $EndBy -and $Me.State -notin @('choosing', 'applying', 'asking')) { [System.Windows.Forms.Application]::ExitThread() }
}

$SetupBytes = [IO.File]::ReadAllBytes($SetupScript)
$SetupSum = [System.Security.Cryptography.SHA256]::Create()
if ((ConvertTo-Hex $SetupSum.ComputeHash($SetupBytes)) -ne $SetupSha) { throw 'The setup file was changed by another program, so nothing was done.' }
$SetupText = [Text.Encoding]::UTF8.GetString($SetupBytes).TrimStart([char]0xFEFF)

$EndBy = [DateTime]::UtcNow.AddMinutes($OpenMinutes)
$Line = New-Object System.Net.Sockets.TcpClient
$Line.Connect('127.0.0.1', $Port)
$Line.ReceiveTimeout = 15000
$Line.SendTimeout = 15000
$Plain = New-Object System.Text.UTF8Encoding($false)
$Me.Reader = New-Object System.IO.StreamReader($Line.GetStream(), $Plain)
$Me.Writer = New-Object System.IO.StreamWriter($Line.GetStream(), $Plain)
$Me.Writer.AutoFlush = $true
try {
    $null = Invoke-Exchange  # so that the app knows at once that Windows got its yes
    $self = [Security.Principal.WindowsIdentity]::GetCurrent()
    if ($ForUser -and $self.User.Value -ne $ForUser) {
        $Me.Error = "Windows used the account '$($self.Name)' for this. Sign in to Windows with an administrator account, then try again."
        $Me.State = 'failed'
        $null = Invoke-Exchange
        return
    }
    foreach ($entry in @([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($HomeNetworks)) -split "`n")) {
        if ($entry -match '^(\d{1,9}) (.+)$') { Set-HomeNetwork ([int]$Matches[1]) $Matches[2] }
    }
    Remove-PairingRule
    New-NetFirewallRule -Name $RuleName -DisplayName 'Ally Companion pairing (temporary)' -Direction Inbound -Action Allow `
        -Protocol TCP -LocalPort $PairingPort -Profile Private -RemoteAddress LocalSubnet -Program $Program | Out-Null
    $Me.State = 'open'
    [System.Windows.Forms.Application]::EnableVisualStyles()
    $timer = New-Object System.Windows.Forms.Timer
    $timer.Interval = 250
    $timer.Add_Tick({
        $this.Stop()
        try { Step } catch { $Me.Error = "$_"; if ($Me.State -ne 'applying') { $Me.State = 'failed' } }
        $this.Start()
    })
    $timer.Start()
    [System.Windows.Forms.Application]::Run()
} catch {
    $Me.Error = "$_"
    $Me.State = 'failed'
    try { $null = Invoke-Exchange } catch { Write-Verbose 'The app is closed too.' }
} finally {
    Close-Window
    Remove-PairingRule
    $Line.Close()
}
