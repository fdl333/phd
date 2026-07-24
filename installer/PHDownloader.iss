#define AppName "PH Downloader"
#define AppVersion "1.0.0"
#define AppPublisher "fdl333"
#define NativeHostName "com.phdownloader.host"
#define ExtensionId "cbdfjamideogbnajdlffnpjbjfiolnmo"

[Setup]
AppId={{D7D49BA8-3D17-4BA4-8C20-84A8254568F2}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={localappdata}\Programs\PH Downloader
DefaultGroupName=PH Downloader
DisableProgramGroupPage=yes
OutputDir=output
OutputBaseFilename=PHDownloaderSetup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
UninstallDisplayIcon={app}\PH Downloader.exe
WizardStyle=modern

[Files]
Source: "..\dist\PH Downloader\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\browser-extension\*"; DestDir: "{app}\browser-extension"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\PH Downloader"; Filename: "{app}\PH Downloader.exe"
Name: "{autodesktop}\PH Downloader"; Filename: "{app}\PH Downloader.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"; Flags: unchecked

[Registry]
Root: HKCU; Subkey: "Software\Classes\phdownloader"; ValueType: string; ValueData: "URL:PH Downloader Protocol"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Classes\phdownloader"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""; Flags: uninsdeletevalue
Root: HKCU; Subkey: "Software\Classes\phdownloader\shell\open\command"; ValueType: string; ValueData: """{app}\PH Downloader.exe"" ""%1"""; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Google\Chrome\NativeMessagingHosts\{#NativeHostName}"; ValueType: string; ValueData: "{app}\phdownloader_native_host.json"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Chromium\NativeMessagingHosts\{#NativeHostName}"; ValueType: string; ValueData: "{app}\phdownloader_native_host.json"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Opera Software\NativeMessagingHosts\{#NativeHostName}"; ValueType: string; ValueData: "{app}\phdownloader_native_host.json"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\Opera Software\Opera Stable\NativeMessagingHosts\{#NativeHostName}"; ValueType: string; ValueData: "{app}\phdownloader_native_host.json"; Flags: uninsdeletekey

[Run]
Filename: "{app}\PH Downloader.exe"; Description: "Launch PH Downloader"; Flags: nowait postinstall skipifsilent

[Code]
procedure CurStepChanged(CurStep: TSetupStep);
var
  Manifest: String;
  HostPath: String;
begin
  if CurStep = ssPostInstall then
  begin
    HostPath := ExpandConstant('{app}\PHDownloaderHost.exe');
    StringChange(HostPath, '\', '\\');

    Manifest :=
      '{' + #13#10 +
      '  "name": "{#NativeHostName}",' + #13#10 +
      '  "description": "PH Downloader native messaging host",' + #13#10 +
      '  "path": "' + HostPath + '",' + #13#10 +
      '  "type": "stdio",' + #13#10 +
      '  "allowed_origins": [' + #13#10 +
      '    "chrome-extension://{#ExtensionId}/"' + #13#10 +
      '  ]' + #13#10 +
      '}' + #13#10;

    SaveStringToFile(ExpandConstant('{app}\phdownloader_native_host.json'), Manifest, False);
  end;
end;
