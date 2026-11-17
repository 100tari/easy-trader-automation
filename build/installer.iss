; Inno Setup 6 installer script for EasyTrader Race-to-Open (Windows x64).
; Build via `pwsh build/build-installer.ps1` after `pwsh build/build.ps1`.

#ifndef MyAppVersion
  #define MyAppVersion "0.1.0"
#endif

#define MyAppName "EasyTrader Race-to-Open"
#define MyAppExeName "easytrader-race-to-open.exe"

[Setup]
AppId={{B3D9D9E4-8F2E-4C1A-9A77-4E6B2D8C1F05}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=EasyTrader Automation
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
LicenseFile=..\LICENSE
OutputDir=..\dist
OutputBaseFilename=easytrader-race-to-open-setup
; PyInstaller's onefile payload is already compressed; fast non-solid
; compression keeps CI build times and RAM usage reasonable.
Compression=lzma2/fast
SolidCompression=no
WizardStyle=modern
UninstallDisplayIcon={app}\{#MyAppExeName}
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Dirs]
Name: "{localappdata}\EasyTrader"

[Files]
Source: "..\dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\.env.example"; DestDir: "{app}"; Flags: ignoreversion
; Seed an editable .env in the user-writable data directory on first install;
; never overwrite existing config on upgrade and never delete it on uninstall.
Source: "..\.env.example"; DestDir: "{localappdata}\EasyTrader"; DestName: ".env"; Flags: onlyifdoesntexist uninsneveruninstall

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{localappdata}\EasyTrader"
Name: "{autoprograms}\{#MyAppName} Data Folder"; Filename: "{localappdata}\EasyTrader"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{localappdata}\EasyTrader"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{localappdata}\EasyTrader"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
