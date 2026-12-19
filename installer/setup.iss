; Установщик без прав администратора (ставится в профиль пользователя).
#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif

[Setup]
AppId={{7D3B8C51-4E2A-4C1B-9B7E-DD0A3E6C1F21}
AppName=Делай Движ · Загрузчик
AppVersion={#AppVersion}
AppPublisher=Делай Движ
DefaultDirName={localappdata}\Programs\DelayDvizhLoader
DefaultGroupName=Делай Движ
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist
OutputBaseFilename=DelayDvizhLoader-{#AppVersion}-setup
SetupIconFile=..\resources\app.ico
UninstallDisplayIcon={app}\DelayDvizhLoader.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "Значок на рабочем столе"; Flags: unchecked

[Files]
Source: "..\dist\DelayDvizhLoader\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion

[Icons]
Name: "{group}\Делай Движ · Загрузчик"; Filename: "{app}\DelayDvizhLoader.exe"
Name: "{userdesktop}\Делай Движ · Загрузчик"; Filename: "{app}\DelayDvizhLoader.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\DelayDvizhLoader.exe"; Description: "Запустить"; Flags: nowait postinstall skipifsilent
