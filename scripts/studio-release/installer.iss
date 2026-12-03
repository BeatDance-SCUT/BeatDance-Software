#ifndef BundleDir
  #error The bundle directory must be defined
#endif
#ifndef OutputFolder
  #error The output directory must be defined
#endif
#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{64C7C016-7FED-4FB2-9B35-9BE0D21E1A6E}
AppName=BeatDance Studio
AppVersion={#AppVersion}
AppPublisher=BeatDance
DefaultDirName={localappdata}\Programs\BeatDance Studio
DefaultGroupName=BeatDance Studio
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputFolder}
OutputBaseFilename=BeatDance-Studio-{#AppVersion}-Windows-x64-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
UninstallDisplayIcon={app}\BeatDanceStudio.exe
SetupLogging=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion createallsubdirs

[Icons]
Name: "{group}\BeatDance Studio"; Filename: "{app}\BeatDanceStudio.exe"; WorkingDir: "{app}"
Name: "{group}\Uninstall BeatDance Studio"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\BeatDanceStudio.exe"; Description: "Open BeatDance Studio"; Flags: nowait postinstall skipifsilent
