; Siv Mey Chat - Inno Setup Installer Script (v2.6.0)
; Bundles selectable components:
;   1. Siv Mey Chat (Agent Client App) - Default
;   2. Siv Mey Chat Admin (Server + Admin Panel) - Optional

#define MyAppName "Siv Mey Chat"
#define MyAppVersion "2.6.0"
#define MyAppPublisher "Siv Mey Chat"
#define MyAppURL "https://chat.bongpechchat.site"
#define MyAgentExe "Tool_Chat_Agent.exe"
#define MyAdminExe "Tool_Chat_Admin.exe"

[Setup]
AppId={{7A9E4B20-3F1D-4C8A-9B12-B0A6C4A72600}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
DefaultDirName={localappdata}\Programs\Siv Mey Chat
DefaultGroupName={#MyAppName}
AllowNoIcons=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=downloads
OutputBaseFilename=Siv_Mey_Chat_Setup
SetupIconFile=app_icon.ico
UninstallDisplayIcon={app}\{#MyAgentExe}
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern dynamic
DisableWelcomePage=no
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Types]
Name: "agent"; Description: "Siv Mey Chat (Client / Agent - Recommended)"
Name: "full"; Description: "Full Installation (Client / Agent + Admin Server)"
Name: "custom"; Description: "Custom Installation"; Flags: iscustom

[Components]
Name: "agent"; Description: "Siv Mey Chat (Client / Agent App)"; Types: agent full
Name: "admin"; Description: "Siv Mey Chat Admin (Local Server & Admin Panel)"; Types: full

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Dirs]
Name: "{app}"; Permissions: users-modify

[Files]
Source: "Tool_Chat_Agent.exe"; DestDir: "{app}"; Components: agent; Flags: ignoreversion
Source: "Tool_Chat_Admin.exe"; DestDir: "{app}"; Components: admin; Flags: ignoreversion
Source: "app_icon.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "agent.ico"; DestDir: "{app}"; Components: agent; Flags: ignoreversion
Source: "admin.ico"; DestDir: "{app}"; Components: admin; Flags: ignoreversion
Source: "app_icon.png"; DestDir: "{app}"; Flags: ignoreversion
Source: "Ring\*"; DestDir: "{app}\Ring"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Siv Mey Chat"; Filename: "{app}\{#MyAgentExe}"; IconFilename: "{app}\agent.ico"; Components: agent
Name: "{group}\Siv Mey Chat Admin"; Filename: "{app}\{#MyAdminExe}"; IconFilename: "{app}\admin.ico"; Components: admin
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Siv Mey Chat"; Filename: "{app}\{#MyAgentExe}"; IconFilename: "{app}\agent.ico"; Components: agent; Tasks: desktopicon
Name: "{autodesktop}\Siv Mey Chat Admin"; Filename: "{app}\{#MyAdminExe}"; IconFilename: "{app}\admin.ico"; Components: admin; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAgentExe}"; Description: "{cm:LaunchProgram,Siv Mey Chat}"; Components: agent; Flags: nowait postinstall skipifsilent
Filename: "{app}\{#MyAdminExe}"; Description: "{cm:LaunchProgram,Siv Mey Chat Admin}"; Components: admin; Flags: nowait postinstall skipifsilent unchecked
