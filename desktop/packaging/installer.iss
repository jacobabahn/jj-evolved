[Setup]
AppId=com.github.jacobabahn.jj-evolved
AppName=JJ Evolved
AppVersion={#AppVersion}
VersionInfoVersion={#FileVersion}
DefaultDirName={localappdata}\Programs\JJ Evolved
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
WizardStyle=modern
SetupIconFile={#AppIcon}
UninstallDisplayIcon={app}\jj-evolved-desktop.exe
Compression=lzma2
SolidCompression=yes

[Files]
Source: "{#Payload}\*"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{userprograms}\JJ Evolved"; Filename: "{app}\jj-evolved-desktop.exe"; WorkingDir: "{app}"

[Run]
Filename: "{app}\jj-evolved-desktop.exe"; Description: "Launch JJ Evolved"; Flags: nowait postinstall skipifsilent
