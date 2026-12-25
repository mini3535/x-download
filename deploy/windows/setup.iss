[Setup]
AppId=com.mini3535.xdownload
AppName=x-download
AppPublisher=mini3535
AppVersion={#AppVersion}
VersionInfoVersion={#AppVersion}.0
DefaultDirName={localappdata}\Programs\x-download
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.19041
UninstallDisplayIcon={app}\x-download.exe
OutputDir={#OutDir}
OutputBaseFilename=x-download-windows
SetupIconFile={#AppIcon}
DisableProgramGroupPage=yes
DisableDirPage=yes
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
CloseApplications=no
AppMutex=Local\mini3535.x-download

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{userprograms}\x-download"; Filename: "{app}\x-download.exe"
Name: "{userdesktop}\x-download"; Filename: "{app}\x-download.exe"

[Run]
Filename: "{app}\x-download.exe"; Description: "Open x-download"; Flags: nowait postinstall skipifsilent
