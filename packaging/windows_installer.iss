; Inno Setup installer script for Ally Companion (builds on PyInstaller dist\AllyCompanion output).
; The same installer is for the computer and for the handheld. The app's Setup Wizard then asks which one it is.

#define MyAppName "Ally Companion"
; The version comes from the app itself: ISCC "/DMyAppVersion=..." with what packaging\app_version.py prints.
#ifndef MyAppVersion
  #error Pass the version with /DMyAppVersion=
#endif
#define MyAppPublisher "Ally Companion Open Source"
#define MyAppExeName "AllyCompanion.exe"
#define MyAppURL "https://github.com/tylerbarna/ally-companion-app"
; Windows wants four plain numbers in a file's details. Only a test version has more than three parts, such as 1.1.0.dev1.
#define MyFileVersion Pos(".dev", MyAppVersion) > 0 ? Copy(MyAppVersion, 1, Pos(".dev", MyAppVersion) - 1) : MyAppVersion

[Setup]
AppId={{8E3D5D2F-6B2C-4F18-9A74-4D6A1F0B8C21}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases/latest
; Signing refuses a file whose details do not name the product and the version.
VersionInfoVersion={#MyFileVersion}
VersionInfoProductName={#MyAppName}
VersionInfoProductTextVersion={#MyAppVersion}
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription={#MyAppName} Setup
VersionInfoCopyright=MIT License
InfoBeforeFile=before_installing.txt
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
; Only what a person has to read or choose is shown. Someone who needs more can still use /ALLUSERS and /DIR=.
PrivilegesRequiredOverridesAllowed=commandline
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
OutputDir=..\dist\installer
OutputBaseFilename=Ally-Companion-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Messages]
WelcomeLabel2=This installs [name/ver] on your Windows PC or gaming handheld.%n%nSafety note: Ally Companion runs on demand only (zero background services), binds strictly to 127.0.0.1, and never modifies graphics, Wi-Fi, chipset, or controller drivers, BIOS firmware, or Windows Defender.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "updatecheck"; Description: "Ask GitHub once a day whether there is a new version"; GroupDescription: "Updates:"

; Parts an older version had and this one does not must not stay behind.
[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal"

; An old version that an update has replaced, when the app was closed before it could remove it.
[UninstallDelete]
Type: filesandordirs; Name: "{app}\.ally-companion-update-old-*"

[Files]
Source: "..\dist\AllyCompanion\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Parameters: "web --app"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Parameters: "web --app"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Parameters: "update-check off"; Flags: runasoriginaluser waituntilterminated; Check: TurnUpdateCheckOff
Filename: "{app}\{#MyAppExeName}"; Parameters: "update-check on"; Flags: runasoriginaluser waituntilterminated; Check: TurnUpdateCheckOn
Filename: "{app}\{#MyAppExeName}"; Parameters: "web --app --setup-wizard"; Description: "Open Ally Companion now"; Flags: nowait postinstall skipifsilent

[Code]
var
  BoxIsSet: Boolean;

{ What the app's own settings say now: 'on', 'off', or nothing when the app was never used here. }
function UpdateCheckNow: String;
var
  Settings: AnsiString;
begin
  Result := '';
  if LoadStringFromFile(ExpandConstant('{%USERPROFILE}\.ally-companion\config.json'), Settings) then
  begin
    if Pos('"update_check_enabled": false', String(Settings)) > 0 then
      Result := 'off'
    else if Pos('"update_check_enabled": true', String(Settings)) > 0 then
      Result := 'on';
  end;
end;

{ A copy for everyone on this PC, which earlier versions offered. A second one next to it would only confuse. }
function InitializeSetup: Boolean;
begin
  Result := WizardSilent or IsAdminInstallMode
    or not RegKeyExists(HKLM64, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{8E3D5D2F-6B2C-4F18-9A74-4D6A1F0B8C21}_is1');
  if not Result then
    MsgBox('Ally Companion is already installed for everyone who uses this PC.' + #13#10 + #13#10
      + 'To put this version there, remove the old one first: open Settings, Apps, Installed apps, and choose Uninstall next to Ally Companion. Then open this file again. Your settings and backups stay.',
      mbInformation, MB_OK);
end;

{ Setup remembers the ticks of last time, but the person may have changed this one in the app since then. }
procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpSelectTasks) and not BoxIsSet then
  begin
    BoxIsSet := True;
    if UpdateCheckNow = 'off' then
      WizardSelectTasks('!updatecheck')
    else if UpdateCheckNow = 'on' then
      WizardSelectTasks('updatecheck');
  end;
  { With the page before installing left out, Setup does not name this button by itself. }
  if CurPageID = wpSelectTasks then
    WizardForm.NextButton.Caption := SetupMessage(msgButtonInstall)
  else if CurPageID = wpFinished then
    WizardForm.NextButton.Caption := SetupMessage(msgButtonFinish)
  else
    WizardForm.NextButton.Caption := SetupMessage(msgButtonNext);
end;

{ Get Updates runs this installer without its pages. Then it must leave the choice in the app alone. }
function TurnUpdateCheckOff: Boolean;
begin
  if WizardSilent then
    Result := Pos('!updatecheck', Lowercase(ExpandConstant('{param:MERGETASKS|}'))) > 0
  else
    Result := not WizardIsTaskSelected('updatecheck');
end;

function TurnUpdateCheckOn: Boolean;
begin
  Result := (not WizardSilent) and WizardIsTaskSelected('updatecheck') and (UpdateCheckNow = 'off');
end;
