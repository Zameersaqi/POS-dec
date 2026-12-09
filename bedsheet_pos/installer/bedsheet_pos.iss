; Bedsheet POS v3.3 — Inno Setup 6 Windows 10/11 x64 Installer Script
; Binaries install read-only to {autopf}\Bedsheet POS.
; Mutable DB, backups, logs & exports live strictly in %LOCALAPPDATA%\BedsheetPOS and are NEVER touched on upgrade/uninstall.

#define MyAppName "Bedsheet POS"
#define MyAppVersion "3.3.0"
#define MyAppPublisher "Bedsheet POS Engineering"
#define MyAppExeName "BedsheetPOS.exe"

[Setup]
AppId={{8F4B9A12-3D2C-4E19-9A61-BD3300000330}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=dist
OutputBaseFilename=Bedsheet_POS_Setup_{#MyAppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
CloseApplications=yes
SetupIconFile=..\assets\logo.ico
UninstallDisplayIcon={app}\BedsheetPOS.exe

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "dist\BedsheetPOS\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent
