; Inno Setup script for Emerit (https://jrsoftware.org/isinfo.php).
; Build: iscc /DAppVersion=0.2.0 installer\emerit.iss   (after build_exe.ps1 has produced dist\Emerit)
; Per-user installation without administrator rights; the data folder (%LOCALAPPDATA%\Emerit) is never touched.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppName "Emerit"
#define AppPublisher "Emerit contributors"
#define AppURL "https://allira.space/emerit"
#define SourceDir "..\dist\Emerit"

[Setup]
AppId={{8C1D5C0E-3D2B-4B6E-9C1F-EMERIT000001}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}
AppUpdatesURL={#AppURL}
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=Output
OutputBaseFilename=Emerit-{#AppVersion}-setup
LicenseFile=..\LICENSE
SetupIconFile=..\src\emerit\data\emerit.ico
UninstallDisplayIcon={app}\Emerit.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
UninstallDisplayName={#AppName}
VersionInfoVersion={#AppVersion}
VersionInfoDescription={#AppName} installer

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "french"; MessagesFile: "compiler:Languages\French.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[INI]
; The language chosen for the installer becomes the application's default language (read at first launch).
Filename: "{app}\install.ini"; Section: "install"; Key: "language"; String: "{language}"

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\Emerit.exe"
Name: "{group}\{cm:UninstallProgram,{#AppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\Emerit.exe"; Tasks: desktopicon

[Run]
; Also runs at the end of a silent install: the in-app update (emerit.update) relies on it to relaunch Emerit.
Filename: "{app}\Emerit.exe"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall

[UninstallDelete]
Type: files; Name: "{app}\install.ini"
