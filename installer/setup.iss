; FB2 Repair Studio — per-user installer for the PyInstaller --onedir build.
; Build: ISCC.exe /DAppVersion=2.7.0 installer/setup.iss
; AppId is permanent: never change it between releases.

#ifndef AppVersion
  #define AppVersion "2.9.0"
#endif

#define AppName "FB2 Repair Studio"
#define AppExeName "FB2RepairStudio_v" + AppVersion + ".exe"
; Overridable only so a syntax/compile check can point at a stub directory.
#ifndef AppSourceDir
  #define AppSourceDir "..\studio_v2\FB2RepairStudio_v" + AppVersion
#endif

[Setup]
#ifdef Spike
; Throw-away build for looking at the wizard: its own AppId, nothing registered, no compression.
AppId={{0F6B5A71-5B63-4F7B-9A53-5E1E2B7C9D10}
Uninstallable=no
CreateUninstallRegKey=no
Compression=none
OutputDir={#SpikeOutDir}
#else
; AppId is permanent: never change it between releases.
AppId={{322E8A4C-48BC-4959-A112-C6F508C8BFB0}
Compression=lzma2/max
OutputDir=..\release-assets
#endif
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=FB2 Repair Studio
DefaultDirName={localappdata}\Programs\FB2 Repair Studio
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
; Always show the destination folder page so the user can choose where to install.
DisableDirPage=no
; Welcome page is off by default in Inno Setup; our own hero page needs it.
DisableWelcomePage=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SolidCompression=yes
; Own shell (see shell.iss): light palette from the app tokens. Plain "modern" on purpose:
; "modern dynamic" would switch the stock controls to dark mode under our light colours.
WizardStyle=modern
WizardImageFile=assets\hero-100.bmp,assets\hero-125.bmp,assets\hero-150.bmp,assets\hero-200.bmp
OutputBaseFilename=FB2-Repair-Studio-Setup-v{#AppVersion}-win64
UninstallDisplayIcon={app}\{#AppExeName}
CloseApplications=yes
CloseApplicationsFilter=*.exe,*.dll
RestartApplications=no
ShowLanguageDialog=no
LanguageDetectionMethod=uilanguage

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; The wildcard includes the root <exe>.exe.config and all of _internal.
Source: "{#AppSourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; Dependencies may move or disappear between releases: never merge _internal trees.
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExeName}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExeName}"; Tasks: desktopicon

[Run]
; Interactive installation: the standard optional launch checkbox.
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,FB2 Repair Studio}"; Flags: nowait postinstall skipifsilent
; Silent OTA: no postinstall checkbox, launch only when explicitly requested.
Filename: "{app}\{#AppExeName}"; Flags: nowait; Check: ShouldAutoStart

; Own wizard look (colours, covers, thin progress line); cosmetic only.
#include "shell.iss"

[Code]
const
  SYNCHRONIZE = $00100000;

function OpenProcess(dwDesiredAccess: DWORD; bInheritHandle: BOOL; dwProcessId: DWORD): THandle;
  external 'OpenProcess@kernel32.dll stdcall';
function WaitForSingleObject(hHandle: THandle; dwMilliseconds: DWORD): DWORD;
  external 'WaitForSingleObject@kernel32.dll stdcall';
function CloseHandle(hObject: THandle): BOOL;
  external 'CloseHandle@kernel32.dll stdcall';

procedure WaitForPreviousInstance;
var
  PidText: String;
  Pid: Integer;
  ProcessHandle: THandle;
begin
  PidText := ExpandConstant('{param:WAITPID|}');
  if PidText = '' then
    exit;
  Pid := StrToIntDef(PidText, 0);
  if Pid <= 0 then
    exit;

  ProcessHandle := OpenProcess(SYNCHRONIZE, False, Pid);
  if ProcessHandle <> 0 then
  begin
    { Wait at most ten seconds. CloseApplications handles any remaining lock. }
    WaitForSingleObject(ProcessHandle, 10000);
    CloseHandle(ProcessHandle);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  WaitForPreviousInstance;
  Result := '';
end;

function ShouldAutoStart: Boolean;
begin
  Result := ExpandConstant('{param:AUTOSTART|0}') = '1';
end;

procedure DeleteOldVersionedExes;
var
  FindRec: TFindRec;
  AppDir: String;
  Candidate: String;
begin
  { Versioned exe files from previous releases stay behind after an in-place
    update. Remove them (and their .config) once the new files are in place,
    keeping only the current executable. Locked files are skipped silently. }
  AppDir := ExpandConstant('{app}');
  if not FindFirst(AddBackslash(AppDir) + 'FB2RepairStudio_v*.exe', FindRec) then
    exit;
  try
    repeat
      if CompareText(FindRec.Name, '{#AppExeName}') <> 0 then
      begin
        Candidate := AddBackslash(AppDir) + FindRec.Name;
        DeleteFile(Candidate);
        DeleteFile(Candidate + '.config');
      end;
    until not FindNext(FindRec);
  finally
    FindClose(FindRec);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    DeleteOldVersionedExes;
end;
