; HandLink 控制台 安装包脚本（Inno Setup 7 / 6 通用）
;
; 编译：tools\pack\build_installer.ps1（它会找 ISCC 并调用本文件）
; 输入：dist\HandLink\（tools\pack\build_bundle.ps1 的产物，266 MB）
; 输出：dist\HandLink-Setup-1.0.0.exe
;
; 两条原则：
;   1. **不弹 UAC**。PrivilegesRequired=lowest + {autopf}，装到
;      %LOCALAPPDATA%\Programs\HandLink。社团机房的账号多半不是管理员，
;      要提权的安装包等于装不上。
;   2. 用户数据不放在安装目录。配置/日志/点位在 %LOCALAPPDATA%\HandLink，
;      升级、卸载都不会误删（卸载时会单独问一句）。

#define AppName "HandLink 控制台"
#define AppShort "HandLink"
#define AppVersion "1.0.0"
#define AppPublisher "HandLink"
#define AppExe "HandLink.exe"
#define SrcDir "..\..\dist\HandLink"

[Setup]
AppId={{03EF68BE-B965-45E9-92E9-1D4C5B3EC1DB}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL=https://github.com/Tiny-Nick/HandConnect
AppSupportURL=https://github.com/Tiny-Nick/HandConnect/issues
AppUpdatesURL=https://github.com/Tiny-Nick/HandConnect/releases
VersionInfoVersion={#AppVersion}
VersionInfoDescription={#AppName} 安装程序
VersionInfoProductName={#AppShort}
VersionInfoCompany={#AppPublisher}

DefaultDirName={autopf}\{#AppShort}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableWelcomePage=no
AllowNoIcons=yes

; 不要求管理员：装到当前用户目录，学生账号也能装
PrivilegesRequired=lowest

; 64 位程序（PySide6 6.12 / Python 3.13 都是 x64）
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0

LicenseFile=..\..\LICENSE

OutputDir=..\..\dist
OutputBaseFilename={#AppShort}-Setup-{#AppVersion}
SetupIconFile=..\launcher\HandLink.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}

Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ShowLanguageDialog=auto

; 装的时候如果控制台还开着，让 Restart Manager 把它关掉，别出现"文件占用"
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#SrcDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent

[Code]
{ 卸载时问一句要不要连配置/日志一起删。静默卸载不问，留给脚本自己决定。 }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: string;
begin
  if CurUninstallStep <> usPostUninstall then
    exit;
  DataDir := ExpandConstant('{localappdata}\{#AppShort}');
  if UninstallSilent then
    exit;
  if not DirExists(DataDir) then
    exit;
  if MsgBox('是否同时删除配置、日志和保存的点位？' + #13#10 + #13#10 + DataDir,
            mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
    DelTree(DataDir, True, True, True);
end;
