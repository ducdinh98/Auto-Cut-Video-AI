[Setup]
AppId={{D37E88A1-88F4-4BC3-9CF2-7B420C289DE1}
AppName=Auto Cut Video AI
AppVersion=0.3.6-peta
AppVerName=Auto Cut Video AI v0.3.6-peta
VersionInfoVersion=0.3.6.0
AppPublisher=AutoCut AI Team
AppPublisherURL=https://github.com/ducdinh98/Auto-Cut-Video-AI
AppSupportURL=https://github.com/ducdinh98/Auto-Cut-Video-AI/issues
DefaultDirName={autopf}\Auto Cut Video AI
DefaultGroupName=Auto Cut Video AI
DisableProgramGroupPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
OutputDir=F:\Auto Cut Video Final\release\v0.3.6-peta
OutputBaseFilename=AutoCut-AI-Setup-0.3.6-peta
SetupIconFile=F:\Auto Cut Video Final\release\Auto Cut Video - Portable\resources\icon.ico
UninstallDisplayIcon={app}\Auto Cut Video AI.exe
DiskSpanning=yes
DiskSliceSize=1800000000
SlicesPerDisk=1
Compression=lzma2/fast
SolidCompression=no
LZMANumBlockThreads=8
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Dirs]
Name: "{app}\resources\models"; Permissions: users-modify

[Files]
Source: "F:\Auto Cut Video Final\release\Auto Cut Video - Portable\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "*.backup,*.orig_bak,__pycache__\*.*,*.pyc,*.pyo"

[Icons]
Name: "{autoprograms}\Auto Cut Video AI"; Filename: "{app}\Auto Cut Video AI.exe"
Name: "{autodesktop}\Auto Cut Video AI"; Filename: "{app}\Auto Cut Video AI.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Auto Cut Video AI.exe"; Description: "{cm:LaunchProgram,Auto Cut Video AI}"; Flags: nowait postinstall skipifsilent
