; Inno Setup installer script for Ally Companion (builds on PyInstaller dist\AllyCompanion output).
; Zero administrator requirement for per-user installation, Desktop & Start Menu shortcuts,
; and direct post-install launch into the Step-by-Step Setup Wizard.

#define MyAppName "Ally Companion"
; The version comes from the app itself: ISCC "/DMyAppVersion=..." with what packaging\app_version.py prints.
#ifndef MyAppVersion
  #error Pass the version with /DMyAppVersion=
#endif
#define MyAppPublisher "Ally Companion Open Source"
#define MyAppExeName "AllyCompanion.exe"

[Setup]
AppId={{8E3D5D2F-6B2C-4F18-9A74-4D6A1F0B8C21}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
DisableProgramGroupPage=yes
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
Filename: "{app}\{#MyAppExeName}"; Parameters: "web --app --setup-wizard"; Description: "Open Ally Companion Step-by-Step Setup Wizard"; Flags: nowait postinstall skipifsilent
