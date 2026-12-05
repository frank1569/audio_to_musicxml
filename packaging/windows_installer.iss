; 简谱助手 Windows 安装程序（Inno Setup 6）
; 输入：release_windows\JianpuAssistant\**（JianpuAssistant.exe + _internal）
; 输出：release_windows\JianpuAssistant-Setup-x64.exe
; 由 packaging\build_windows.ps1 在 PyInstaller 出包之后调用，
; 版本号用 /DMyAppVersion=1.1.0 传入（来源是 src\jianpu\__init__.py）。

#ifndef MyAppVersion
  #define MyAppVersion "1.1.0"
#endif

#define MyAppName "简谱助手"
#define MyAppExeName "JianpuAssistant.exe"
#define MyAppPublisher "Jianpu Assistant"
#define LangDir "C:\Program Files (x86)\Inno Setup 6\Languages"
#define RootDir ".."

[Setup]
AppId={{6E1C4A52-9B3F-4D8E-9E27-2A7C51B0D3F4}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppCopyright=SheetSage2 / MERT 权重为 CC BY-NC 4.0，仅供非商业使用
DefaultDirName={autopf}\JianpuAssistant
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=..\release_windows
OutputBaseFilename=JianpuAssistant-Setup-x64
SetupIconFile={#RootDir}\resources\icon.ico
WizardImageFile={#RootDir}\resources\win-wizard.bmp
WizardSmallImageFile={#RootDir}\resources\win-wizard-small.bmp
WizardImageStretch=yes
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
PrivilegesRequired=admin
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}
VersionInfoVersion={#MyAppVersion}
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription={#MyAppName} 安装程序
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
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
