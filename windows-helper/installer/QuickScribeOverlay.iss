; Inno Setup script - built by installer\build.ps1
; Installs per-user (no admin) under %LOCALAPPDATA%\QuickScribe\Overlay

#define MyAppName "QuickScribe Medical Helper"
#define MyAppVersion "0.1.3"
#define MyAppPublisher "QuickScribe"
#define MyAppExeName "QuickScribe.Overlay.exe"
#define MyAppURL "https://www.getquickscribe.com"

[Setup]
AppId={{A8F3C2E1-9B74-4D6A-8E21-7C0B5F4A2D91}}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
DefaultDirName={localappdata}\QuickScribe\Overlay
DefaultGroupName=QuickScribe
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=dist
OutputBaseFilename=QuickScribeMedicalHelper-Setup-{#MyAppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
SetupIconFile=..\QuickScribe.Overlay\Assets\favicon.ico
WizardImageFile=wizard-logo.png
WizardSmallImageFile=..\..\static\images\favicon.png
WizardImageBackColor=white
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "hebrew"; MessagesFile: "compiler:Languages\Hebrew.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional icons:"; Flags: checkedonce

[Files]
Source: "publish\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch QuickScribe"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: files; Name: "{localappdata}\QuickScribe\overlay-settings.json"
Type: files; Name: "{localappdata}\QuickScribe\overlay-debug.log"
Type: dirifempty; Name: "{localappdata}\QuickScribe"

[Code]
const
  CRED_TYPE_GENERIC = 1;

function CredDelete(TargetName: String; CredType, Flags: DWORD): LongBool;
  external 'CredDeleteW@advapi32.dll stdcall';

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  { Same target and CRED_TYPE_GENERIC (= 1) as TokenStore.Clear / AppConfig.CredentialTarget. }
  if CurUninstallStep = usUninstall then
    CredDelete('QuickScribeMedicalHelper', CRED_TYPE_GENERIC, 0);
end;









