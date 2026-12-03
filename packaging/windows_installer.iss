; 简谱助手 Windows 安装程序（Inno Setup 6）
; 输入：release_windows\JianpuAssistant\**（JianpuAssistant.exe + _internal）
; 输出：release_windows\JianpuAssistant-Setup-x64.exe
; 由 packaging\build_windows.ps1 在 PyInstaller 出包之后调用。

#define MyAppName "简谱助手"
#define MyAppVersion "1.0.0"
#define MyAppExeName "JianpuAssistant.exe"
#define LangDir "C:\Program Files (x86)\Inno Setup 6\Languages"

[Setup]
AppId={{6E1C4A52-9B3F-4D8E-9E27-2A7C51B0D3F4}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher=Jianpu Assistant
DefaultDirName={autopf}\JianpuAssistant
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=..\release_windows
OutputBaseFilename=JianpuAssistant-Setup-x64
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
PrivilegesRequired=admin
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}
CloseApplications=yes
RestartApplications=no
MinVersion=10.0

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
#if FileExists(LangDir + "\ChineseSimplified.isl")
Name: "zhcn"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
#endif

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: checkedonce

[Files]
Source: "..\release_windows\JianpuAssistant\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
  begin
    if ActiveLanguage = 'zhcn' then
      MsgBox('程序已卸载。模型与运行环境仍保留在 %LOCALAPPDATA%\JianpuAssistant，' +
             '如需彻底清理请手动删除该目录。', mbInformation, MB_OK)
    else
      MsgBox('Uninstalled. Models and runtime files are kept in ' +
             '%LOCALAPPDATA%\JianpuAssistant. Delete that folder manually to reclaim the space.',
             mbInformation, MB_OK);
  end;
end;
