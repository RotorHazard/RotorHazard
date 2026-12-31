; Inno Setup script for the RotorHazard server; compiled by 'build_installer.py', which supplies these values
#ifndef AppVer
  #error Run build_installer.py to build the installer
#endif

#define ServerPort "5000"
#define GitHubUrl "https://github.com/RotorHazard/RotorHazard"

[Setup]
AppId={{B1D7F2C4-6E0A-4B57-9C39-52A8E4D60F13}
AppName=RotorHazard Server
AppVersion={#AppVer}
AppVerName=RotorHazard Server {#AppVer}
AppPublisher=RotorHazard
AppPublisherURL=https://rotorhazard.com
AppSupportURL={#GitHubUrl}
VersionInfoVersion={#FileVer}
DefaultDirName={localappdata}\Programs\RotorHazard
DisableDirPage=yes
DefaultGroupName=RotorHazard
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
SetupIconFile={#StageDir}\src\server\static\image\favicon.ico
UninstallDisplayIcon={app}\src\server\static\image\favicon.ico
CloseApplications=no

[Tasks]
Name: desktopicon; Description: "Add the ""Open RotorHazard in Browser"" shortcut to the desktop"
Name: servertask; Description: "Run the server in the background whenever this PC is powered on, as a Windows task (needs administrator approval)"; Flags: unchecked
Name: firewall; Description: "Add a Windows Firewall rule so other devices, such as phones and other timers, can connect (needs administrator approval)"; Flags: unchecked

; created before the shortcuts, as Windows needs the folder to exist to make a folder shortcut
[Dirs]
Name: "{code:GetDataDir}"; Flags: uninsneveruninstall

; clears out the earlier version when updating, except in folders that were there before RotorHazard
[InstallDelete]
Type: filesandordirs; Name: "{app}\src"; Check: IsOwnFolder('src')
Type: filesandordirs; Name: "{app}\doc"; Check: IsOwnFolder('doc')
Type: filesandordirs; Name: "{app}\firmware"; Check: IsOwnFolder('firmware')
Type: filesandordirs; Name: "{app}\tools"; Check: IsOwnFolder('tools')
Type: filesandordirs; Name: "{app}\runtime"; Check: IsOwnFolder('runtime') and not IsPythonKept
Type: filesandordirs; Name: "{app}\runtime\packages"; Check: IsPythonKept
Type: filesandordirs; Name: "{app}\runtime\icons"; Check: IsPythonKept
Type: filesandordirs; Name: "{app}\runtime\__pycache__"; Check: IsPythonKept

[Files]
Source: "logo.png"; Flags: dontcopy
Source: "{#StageDir}\*"; DestDir: "{app}"; Excludes: "\runtime\python"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\runtime\python\*"; DestDir: "{app}\runtime\python"; Flags: ignoreversion recursesubdirs createallsubdirs; Check: not IsPythonKept

[Icons]
Name: "{group}\Run RotorHazard Server (application)"; Filename: "{app}\start_server.bat"; WorkingDir: "{app}"; IconFilename: "{app}\src\server\static\image\favicon.ico"
Name: "{group}\Open RotorHazard in Browser"; Filename: "http://localhost:{#ServerPort}"
Name: "{group}\Browse RotorHazard Data Folder"; Filename: "{code:GetDataDir}"
Name: "{group}\Show RotorHazard Server Status"; Filename: "{app}\runtime\python\pythonw.exe"; Parameters: """{app}\runtime\server_task.py"" show-status"; WorkingDir: "{app}"; IconFilename: "{app}\runtime\icons\status.ico"
Name: "{group}\Start RotorHazard Server Task"; Filename: "{app}\runtime\python\pythonw.exe"; Parameters: """{app}\runtime\server_task.py"" start"; WorkingDir: "{app}"; IconFilename: "{app}\runtime\icons\start.ico"
Name: "{group}\Stop RotorHazard Server Task"; Filename: "{app}\runtime\python\pythonw.exe"; Parameters: """{app}\runtime\server_task.py"" stop"; WorkingDir: "{app}"; IconFilename: "{app}\runtime\icons\stop.ico"
Name: "{group}\Register RotorHazard Server Task"; Filename: "{app}\runtime\python\pythonw.exe"; Parameters: """{app}\runtime\server_task.py"" register"; WorkingDir: "{app}"; IconFilename: "{app}\runtime\icons\register.ico"
Name: "{group}\Unregister RotorHazard Server Task"; Filename: "{app}\runtime\python\pythonw.exe"; Parameters: """{app}\runtime\server_task.py"" unregister"; WorkingDir: "{app}"; IconFilename: "{app}\runtime\icons\unregister.ico"
Name: "{group}\Visit RotorHazard on GitHub"; Filename: "{#GitHubUrl}"
Name: "{group}\Uninstall RotorHazard Server"; Filename: "{uninstallexe}"; IconFilename: "{app}\runtime\icons\uninstall.ico"
Name: "{userdesktop}\Open RotorHazard in Browser"; Filename: "http://localhost:{#ServerPort}"; Tasks: desktopicon

[Run]
Filename: "{app}\runtime\python\pythonw.exe"; Parameters: """{app}\runtime\server_task.py"" start"; WorkingDir: "{app}"; Description: "Start the RotorHazard server now"; Flags: postinstall nowait skipifsilent; Check: CanStartTask

[UninstallDelete]
Type: filesandordirs; Name: "{app}\src"; Check: IsOwnFolder('src')
Type: filesandordirs; Name: "{app}\runtime"; Check: IsOwnFolder('runtime')
Type: files; Name: "{app}\src\server\datapath.ini"
Type: files; Name: "{app}\kept_folders.txt"
Type: files; Name: "{app}\setup_env.log"
Type: files; Name: "{app}\existing_python.txt"
Type: files; Name: "{app}\plugin_packages.txt"
Type: files; Name: "{app}\firewall_rule.txt"
Type: files; Name: "{app}\logon_right.txt"
Type: files; Name: "{app}\task.lock"
Type: files; Name: "{app}\task.stop"
Type: files; Name: "{app}\task.log"
Type: files; Name: "{app}\task_console.log"
Type: files; Name: "{app}\task_processes.json"
Type: dirifempty; Name: "{app}"

[Code]
const
  TaskNone = 3;  { exit codes of the "status" command of 'server_task.py' }
  TaskOutdated = 2;
  EnvReplacePython = 3;  { exit codes of 'setup_env.py' }
  EnvServerRunning = 4;

var
  FoldersPage: TInputDirWizardPage;
  DataNoteLabel: TNewStaticText;
  UpgradeFlag, EnvFailedFlag: Boolean;
  KeepVenvFlag, ManualSetupFlag: Boolean;
  KeepPythonFlag: Boolean;  { whether the bundled Python of an earlier install is kept }
  KeptFolders: String;  { names of folders that also have other files in them, each as '|name|' }
  TaskStoppedFlag, TaskSelectedFlag, TasksShownFlag: Boolean;
  PrevDataDir: String;

{ Whether a directory holds an earlier install made by this installer }
function IsInstalledDir(const Dir: String): Boolean;
begin
  Result := FileExists(AddBackslash(Dir) + 'runtime\build_info.json');
end;

{ Runs a command of 'server_task.py'; returns its exit code, or -1 if it could not be run }
function RunTaskCommand(const Params: String): Integer;
var
  ScriptPath: String;
begin
  ScriptPath := ExpandConstant('{app}\runtime\server_task.py');
  Result := -1;
  if FileExists(ScriptPath) then
    if not Exec(ExpandConstant('{app}\runtime\python\python.exe'), '"' + ScriptPath + '" ' + Params, ExpandConstant('{app}'),
        SW_HIDE, ewWaitUntilTerminated, Result) then
      Result := -1;
end;

function GetTaskStatus: Integer;
begin
  Result := RunTaskCommand('status');
  if Result < 0 then
    Result := TaskNone;
end;

function IsFileInUse(const Path: String): Boolean;
var
  Stream: TFileStream;
begin
  Result := False;
  if FileExists(Path) then
  try
    Stream := TFileStream.Create(Path, fmOpenReadWrite or fmShareDenyNone);
    Stream.Free;
  except
    Result := True;
  end;
end;

{ Whether the bundled Python is in use, which keeps its files from being replaced or deleted }
function IsServerRunning(const ProgramDir: String): Boolean;
begin
  Result := IsFileInUse(AddBackslash(ProgramDir) + 'runtime\python\python.exe') or
    IsFileInUse(AddBackslash(ProgramDir) + 'runtime\python\pythonw.exe');
end;

{ Stops the background task if it is running and the user agrees; returns False if it is still running }
function CheckTaskStopped: Boolean;
var
  Count: Integer;
begin
  Result := RunTaskCommand('check-app') <> 1;
  if not Result then
    if SuppressibleMsgBox('The RotorHazard server is running as a background task and needs to be stopped. Any race in progress will be lost.' + #13#10#13#10 +
        'Stop it now?', mbConfirmation, MB_OKCANCEL, IDCANCEL) = IDOK then
    begin
      Result := RunTaskCommand('stop --quiet') = 0;
      Count := 0;
      while Result and IsServerRunning(ExpandConstant('{app}')) and (Count < 20) do
      begin
        Sleep(250);
        Count := Count + 1;
      end;
      TaskStoppedFlag := Result;
    end;
end;

{ Asks for a running server to be stopped; returns whether it was }
function CheckServerStopped(const ProgramDir: String): Boolean;
begin
  Result := not IsServerRunning(ProgramDir);
  while not Result do
  begin
    if SuppressibleMsgBox('The RotorHazard server is running as an application. Please stop it by closing its window, then click Retry.',
        mbError, MB_RETRYCANCEL, IDCANCEL) <> IDRETRY then
      Break;
    Result := not IsServerRunning(ProgramDir);
  end;
end;

function IsDirEmpty(const Dir: String): Boolean;
var
  FindRec: TFindRec;
begin
  Result := True;
  if FindFirst(AddBackslash(Dir) + '*', FindRec) then
  try
    repeat
      if (FindRec.Name <> '.') and (FindRec.Name <> '..') then
        Result := False;
    until (not Result) or (not FindNext(FindRec));
  finally
    FindClose(FindRec);
  end;
end;

{ Data directory used by an earlier install, or blank if none }
function ReadPrevDataDir(const ProgramDir: String): String;
var
  Lines: TArrayOfString;
begin
  Result := '';
  if LoadStringsFromFile(AddBackslash(ProgramDir) + 'src\server\datapath.ini', Lines) then
    if GetArrayLength(Lines) > 0 then
      Result := Trim(Lines[0]);
  if Copy(Result, 1, 1) = '~' then
    Result := GetEnv('USERPROFILE') + Copy(Result, 2, Length(Result));
  StringChangeEx(Result, '/', '\', True);
end;

{ Folder name without spaces around it or a trailing backslash, and with any forward slashes converted }
function CleanDir(const Dir: String): String;
begin
  Result := Trim(Dir);
  StringChangeEx(Result, '/', '\', True);
  Result := RemoveBackslashUnlessRoot(Result);
end;

function GetDataDir(Param: String): String;
begin
  Result := FoldersPage.Values[1];
end;

{ Whether the user can create files in a directory or, if it does not exist, in its nearest existing parent }
function IsDirWritable(const Dir: String): Boolean;
var
  CheckDir, TestFile: String;
begin
  CheckDir := RemoveBackslashUnlessRoot(Dir);
  while (not DirExists(CheckDir)) and (ExtractFileDir(CheckDir) <> CheckDir) do
    CheckDir := ExtractFileDir(CheckDir);
  TestFile := AddBackslash(CheckDir) + 'rh_setup_test.tmp';
  Result := SaveStringToFile(TestFile, 'test', False);
  if Result then
    DeleteFile(TestFile);
end;

procedure UpdateDataNote(Sender: TObject);
var
  DataDir: String;
begin
  DataDir := AddBackslash(CleanDir(FoldersPage.Values[1]));
  if UpgradeFlag and (PrevDataDir <> '') and (CompareText(DataDir, AddBackslash(PrevDataDir)) <> 0) then
    DataNoteLabel.Caption := 'This is not the data folder used until now (' + PrevDataDir + '). Existing data will not be moved.'
  else if FileExists(DataDir + 'database.db') or FileExists(DataDir + 'config.json') then
    DataNoteLabel.Caption := 'Existing RotorHazard data was found here and will be used.'
  else
    DataNoteLabel.Caption := '';
end;

{ Selects the firewall option when the task option gets selected, as Windows cannot ask about it when nobody is signed in }
procedure TasksListClick(Sender: TObject);
begin
  if WizardIsTaskSelected('servertask') and (not TaskSelectedFlag) then
    WizardSelectTasks('firewall');
  TaskSelectedFlag := WizardIsTaskSelected('servertask');
end;

{ Shows the RotorHazard logo at the top of a page; returns the height used }
function AddLogo(const PageParent: TWinControl): Integer;
var
  LogoImage: TBitmapImage;
begin
  LogoImage := TBitmapImage.Create(WizardForm);
  LogoImage.PngImage.LoadFromFile(ExpandConstant('{tmp}\logo.png'));
  LogoImage.BackColor := clNone;
  LogoImage.Stretch := True;
  LogoImage.Height := ScaleY(90);
  LogoImage.Width := LogoImage.Height * LogoImage.PngImage.Width div LogoImage.PngImage.Height;
  LogoImage.Left := (WizardForm.MainPanel.Width - LogoImage.Width) div 2;
  LogoImage.Top := ScaleY(12);
  LogoImage.Parent := PageParent;
  Result := LogoImage.Top + LogoImage.Height;
end;

{ Adds the logo to the top of all pages, moving the other items down }
procedure AddLogos;
var
  Offset: Integer;
begin
  ExtractTemporaryFile('logo.png');
  Offset := AddLogo(WizardForm.MainPanel);
  WizardForm.MainPanel.Height := WizardForm.MainPanel.Height + Offset;
  WizardForm.PageNameLabel.Top := WizardForm.PageNameLabel.Top + Offset;
  WizardForm.PageDescriptionLabel.Top := WizardForm.PageDescriptionLabel.Top + Offset;
  WizardForm.WizardSmallBitmapImage.Top := WizardForm.WizardSmallBitmapImage.Top + Offset;
  WizardForm.IncTopDecHeight(WizardForm.InnerNotebook, Offset);

  Offset := AddLogo(WizardForm.FinishedPage);
  WizardForm.WizardBitmapImage2.Visible := False;
  WizardForm.FinishedHeadingLabel.Top := WizardForm.FinishedHeadingLabel.Top + Offset;
  WizardForm.FinishedLabel.Top := WizardForm.FinishedLabel.Top + Offset;
  Offset := WizardForm.FinishedHeadingLabel.Left - WizardForm.PageNameLabel.Left;
  WizardForm.FinishedHeadingLabel.Left := WizardForm.FinishedHeadingLabel.Left - Offset;
  WizardForm.FinishedHeadingLabel.Width := WizardForm.FinishedHeadingLabel.Width + Offset;
  WizardForm.FinishedLabel.Left := WizardForm.FinishedLabel.Left - Offset;
  WizardForm.FinishedLabel.Width := WizardForm.FinishedLabel.Width + Offset;
  WizardForm.RunList.Left := WizardForm.RunList.Left - Offset;
  WizardForm.RunList.Width := WizardForm.RunList.Width + Offset;
end;

procedure InitializeWizard;
var
  DataDir: String;
begin
  UpgradeFlag := IsInstalledDir(WizardDirValue);
  if UpgradeFlag then
    PrevDataDir := ReadPrevDataDir(WizardDirValue);

  FoldersPage := CreateInputDirPage(wpWelcome, 'Choose Folders', 'Where should RotorHazard be installed?',
    'To use different folders, click Browse.', False, 'RotorHazard');
  FoldersPage.Add('Program folder:');
  FoldersPage.Add('Data folder (events, settings, logs, plugins):');
  FoldersPage.Values[0] := WizardDirValue;
  DataDir := ExpandConstant('{param:DATADIR|}');
  if DataDir = '' then
    DataDir := PrevDataDir;
  if DataDir = '' then
    DataDir := GetEnv('USERPROFILE') + '\rh-data';
  FoldersPage.Values[1] := DataDir;
  if UpgradeFlag then
  begin
    FoldersPage.SubCaptionLabel.Caption := 'An existing installation will be updated. To move the program, uninstall it first.';
    FoldersPage.Edits[0].Enabled := False;
    FoldersPage.Buttons[0].Enabled := False;
  end;

  DataNoteLabel := TNewStaticText.Create(WizardForm);
  DataNoteLabel.Parent := FoldersPage.Surface;
  DataNoteLabel.AutoSize := False;
  DataNoteLabel.WordWrap := True;
  DataNoteLabel.Left := 0;
  DataNoteLabel.Top := FoldersPage.Edits[1].Top + FoldersPage.Edits[1].Height + ScaleY(12);
  DataNoteLabel.Width := FoldersPage.SurfaceWidth;
  DataNoteLabel.Height := ScaleY(48);
  FoldersPage.Edits[1].OnChange := @UpdateDataNote;
  UpdateDataNote(nil);
  AddLogos;
  WizardForm.TasksList.OnClickCheck := @TasksListClick;
end;

function FoldersError: String;
var
  ProgramDir, DataDir: String;
begin
  Result := '';
  ProgramDir := FoldersPage.Values[0];
  DataDir := FoldersPage.Values[1];
  if not IsDirWritable(ProgramDir) then
    Result := 'The program folder needs to be one you can change without administrator rights, as plugins may add files to it.'
  else if Pos(Lowercase(AddBackslash(ProgramDir)), Lowercase(AddBackslash(DataDir))) = 1 then
    Result := 'The data folder cannot be inside the program folder.'
  else if not IsDirWritable(DataDir) then
    Result := 'The data folder needs to be one you can change without administrator rights.';
end;

{ Asks whether to use a program folder that has other files in it }
function ConfirmProgramDir(const Dir: String): Boolean;
begin
  Result := True;
  if DirExists(Dir) and (not IsInstalledDir(Dir)) and (not IsDirEmpty(Dir)) then
    Result := SuppressibleMsgBox('The program folder already has other files in it:' + #13#10 + Dir + #13#10#13#10 +
      'Files with the same names as RotorHazard files will be replaced. Other files will be left alone.' + #13#10#13#10 +
      'Do you want to install there anyway?', mbError, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES;
end;

{ Finds which folders were there before RotorHazard was first installed; these are listed in a file for later updates }
procedure FindKeptFolders;
var
  Names: TArrayOfString;
  Lines: AnsiString;
  I: Integer;
begin
  KeptFolders := '';
  if IsInstalledDir(ExpandConstant('{app}')) then
  begin
    if LoadStringFromFile(ExpandConstant('{app}\kept_folders.txt'), Lines) then
      KeptFolders := String(Lines);
  end
  else
  begin
    Names := ['doc', 'firmware', 'runtime', 'src', 'tools'];
    for I := 0 to GetArrayLength(Names) - 1 do
      if DirExists(ExpandConstant('{app}\') + Names[I]) then
        KeptFolders := KeptFolders + '|' + Names[I] + '|';
  end;
end;

{ Whether a folder has only RotorHazard files in it, so all of it can be deleted }
function IsOwnFolder(Name: String): Boolean;
begin
  Result := Pos('|' + Name + '|', KeptFolders) = 0;
end;

{ Whether the bundled Python of an earlier install works and is new enough }
function IsInstalledPythonUsable: Boolean;
var
  MinVersion: String;
  ResultCode: Integer;
begin
  MinVersion := '{#MinPython}';
  StringChangeEx(MinVersion, '.', ', ', True);
  Result := Exec(ExpandConstant('{app}\runtime\python\python.exe'),
    '-I -c "import sys, ctypes, sqlite3, ssl, venv; sys.exit(0 if sys.version_info >= (' + MinVersion + ') else 1)"',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode) and (ResultCode = 0);
end;

function IsPythonKept: Boolean;
begin
  Result := KeepPythonFlag;
end;

{ Path or version of the Python kept from an earlier setup, or blank if none }
function GetExistingPython(Index: Integer): String;
var
  Lines: TArrayOfString;
begin
  Result := '';
  if LoadStringsFromFile(ExpandConstant('{app}\existing_python.txt'), Lines) then
    if GetArrayLength(Lines) > Index then
      Result := Lines[Index];
end;

{ Text saying whether the server uses an existing Python or the one just installed }
function PythonText: String;
var
  Major, Minor, Revision, Build: Word;
  Version: String;
begin
  Version := '';
  if GetVersionComponents(ExpandConstant('{app}\runtime\python\python.exe'), Major, Minor, Revision, Build) then
    Version := Format(' %d.%d.%d', [Major, Minor, Revision div 1000]);  { such as 17150 for '.17' }
  if GetExistingPython(0) <> '' then
    Result := 'It uses the existing Python ' + GetExistingPython(2) + ':' + #13#10 + GetExistingPython(0)
  else if KeepPythonFlag then
    Result := 'It uses the existing Python' + Version + ' from the earlier install.'
  else
    Result := 'It uses the newly installed Python' + Version + '.';
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  ErrorText: String;
begin
  Result := True;
  if CurPageID = FoldersPage.ID then
  begin
    FoldersPage.Values[0] := CleanDir(FoldersPage.Values[0]);
    FoldersPage.Values[1] := CleanDir(FoldersPage.Values[1]);
    ErrorText := FoldersError;
    if ErrorText <> '' then
    begin
      SuppressibleMsgBox(ErrorText, mbError, MB_OK, IDOK);
      Result := False;
    end
    else if not ConfirmProgramDir(FoldersPage.Values[0]) then
      Result := False
    else
      WizardForm.DirEdit.Text := FoldersPage.Values[0];
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if (not CheckTaskStopped) or (not CheckServerStopped(ExpandConstant('{app}'))) then
    Result := 'The RotorHazard server needs to be stopped before it can be updated. Nothing was changed.'
  else
  begin
    KeepVenvFlag := not IsInstalledDir(ExpandConstant('{app}'));
    ManualSetupFlag := KeepVenvFlag and FileExists(ExpandConstant('{app}\src\server\server.py'));
    FindKeptFolders;
    KeepPythonFlag := (not KeepVenvFlag) and IsOwnFolder('runtime') and IsInstalledPythonUsable;
  end;
end;

function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo, MemoComponentsInfo,
  MemoGroupInfo, MemoTasksInfo: String): String;
begin
  Result := 'Program folder:' + NewLine + Space + FoldersPage.Values[0] + NewLine + NewLine +
    'Data folder:' + NewLine + Space + FoldersPage.Values[1];
  if MemoTasksInfo <> '' then
    Result := Result + NewLine + NewLine + MemoTasksInfo;
end;

{ Runs 'setup_env.py'; returns its exit code, or -1 if it could not be run }
function RunSetupEnv(const PythonDir, Params: String): Integer;
begin
  if not Exec(AddBackslash(PythonDir) + 'python.exe', '"' + ExpandConstant('{app}\runtime\setup_env.py') + '" --program-dir "' +
      ExpandConstant('{app}') + '" --data-dir "' + FoldersPage.Values[1] + '"' + Params, ExpandConstant('{app}'), SW_HIDE,
      ewWaitUntilTerminated, Result) then
    Result := -1;
end;

{ Creates or updates the Python environment }
procedure SetupEnvironment;
var
  ResultCode: Integer;
  PythonDir, Params: String;
begin
  PythonDir := ExpandConstant('{app}\runtime\python');
  WizardForm.StatusLabel.Caption := 'Installing Python libraries...';
  WizardForm.FilenameLabel.Caption := '';
  WizardForm.ProgressGauge.Style := npbstMarquee;
  try
    Params := ' --min-python {#MinPython}';
    if KeepVenvFlag then
      Params := Params + ' --keep-venv';
    if ManualSetupFlag then
      Params := Params + ' --manual-setup';
    ResultCode := RunSetupEnv(PythonDir, Params);
    while ResultCode = EnvServerRunning do
    begin
      if SuppressibleMsgBox('The RotorHazard server is running, so its Python libraries cannot be updated. Please stop the server, then click Retry.',
          mbError, MB_RETRYCANCEL, IDCANCEL) <> IDRETRY then
        Break;
      ResultCode := RunSetupEnv(PythonDir, Params);
    end;
    if ResultCode = EnvReplacePython then
    begin
      ExtractTemporaryFiles('{app}\runtime\python\*');
      if RunSetupEnv(ExpandConstant('{tmp}\{{app}\runtime\python'), ' --replace-python') = 0 then
      begin
        KeepPythonFlag := False;
        ResultCode := RunSetupEnv(PythonDir, Params);
      end;
    end;
    if ResultCode <> 0 then
    begin
      EnvFailedFlag := True;
      SuppressibleMsgBox('The Python libraries could not be set up, so the server will not run.' + #13#10#13#10 +
        'Details are in this file:' + #13#10 + ExpandConstant('{app}\setup_env.log'), mbError, MB_OK, IDOK);
    end;
  finally
    WizardForm.ProgressGauge.Style := npbstNormal;
  end;
end;

{ Exit code of the setup program if installing did not otherwise fail }
function GetCustomSetupExitCode: Integer;
begin
  Result := 0;
  if EnvFailedFlag then
    Result := 100;
end;

{ Adds or removes the task and firewall rule as selected, with at most one request for administrator approval }
procedure SetupServerTask;
var
  Status: Integer;
  Actions: String;
begin
  Status := GetTaskStatus;
  Actions := '';
  if WizardIsTaskSelected('servertask') then
  begin
    if Status >= TaskOutdated then
      Actions := Actions + ' register';
  end
  else if TasksShownFlag and (Status <> TaskNone) then
    Actions := Actions + ' unregister';
  if (WizardIsTaskSelected('firewall') and (not FileExists(ExpandConstant('{app}\firewall_rule.txt')))) or
      (RunTaskCommand('check-rule') = 1) then
    Actions := Actions + ' firewall-add';
  if Actions <> '' then
  begin
    WizardForm.StatusLabel.Caption := 'Waiting for administrator approval...';
    if WizardSilent then
      Actions := Actions + ' --quiet';
    RunTaskCommand('admin' + Actions);
  end;
  if WizardSilent and TaskStoppedFlag and (GetTaskStatus <> TaskNone) then  { otherwise offered on the last page }
  begin
    WizardForm.StatusLabel.Caption := 'Starting the server...';
    if RunTaskCommand('start --quiet') <> 0 then
      SuppressibleMsgBox('The background task could not be started again.', mbError, MB_OK, IDOK);
  end;
end;

{ Whether the background task is registered, so the last page can offer to start it }
function CanStartTask: Boolean;
begin
  Result := (not EnvFailedFlag) and (GetTaskStatus < TaskNone);
end;

procedure CurPageChanged(CurPageID: Integer);
var
  RunText: String;
begin
  if (CurPageID = wpSelectTasks) and (not TasksShownFlag) then
  begin
    TasksShownFlag := True;
    if UpgradeFlag then  { show the actual state, as it can be changed with the shortcuts }
      if GetTaskStatus <> TaskNone then
        WizardSelectTasks('servertask')
      else
        WizardSelectTasks('!servertask');
    TaskSelectedFlag := WizardIsTaskSelected('servertask');
  end
  else if CurPageID = wpFinished then
  begin
    if EnvFailedFlag then
      RunText := 'The Python libraries could not be set up, so the server will not run.'
    else if CanStartTask then
      RunText := 'The server will run whenever this PC is powered on.'
    else
      RunText := 'To run the server, use the "Run RotorHazard Server (application)" shortcut in the Start menu.';
    if not EnvFailedFlag then
      RunText := RunText + #13#10#13#10 + PythonText;
    WizardForm.FinishedLabel.Caption := 'RotorHazard Server is installed.' + #13#10#13#10 + RunText;
    WizardForm.AdjustLabelHeight(WizardForm.FinishedHeadingLabel);
    WizardForm.FinishedLabel.Top := WizardForm.FinishedHeadingLabel.Top + WizardForm.FinishedHeadingLabel.Height + ScaleY(12);
    WizardForm.AdjustLabelHeight(WizardForm.FinishedLabel);
    WizardForm.IncTopDecHeight(WizardForm.RunList,
      WizardForm.FinishedLabel.Top + WizardForm.FinishedLabel.Height + ScaleY(12) - WizardForm.RunList.Top);
  end;
end;

{ Makes the Uninstall button in Windows Settings start uninstalling without asking for confirmation again }
procedure SetUninstallCommand;
var
  KeyName: String;
begin
  KeyName := 'Software\Microsoft\Windows\CurrentVersion\Uninstall\' + ExpandConstant('{#SetupSetting("AppId")}') + '_is1';
  if RegValueExists(HKA, KeyName, 'UninstallString') then
    RegWriteStringValue(HKA, KeyName, 'UninstallString', '"' + ExpandConstant('{uninstallexe}') + '" /SILENT');
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssInstall) and (KeptFolders <> '') then
  begin
    ForceDirectories(ExpandConstant('{app}'));
    SaveStringToFile(ExpandConstant('{app}\kept_folders.txt'), AnsiString(KeptFolders), False);
  end;
  if CurStep = ssPostInstall then
  begin
    SetupEnvironment;
    if not EnvFailedFlag then
      SetupServerTask;
    SetUninstallCommand;
  end;
end;

{ Whether the uninstaller was started in a way that should show nothing at all }
function IsUninstallUnattended: Boolean;
begin
  Result := (Pos('/VERYSILENT', Uppercase(GetCmdTail)) > 0) or (Pos('/SUPPRESSMSGBOXES', Uppercase(GetCmdTail)) > 0);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Actions: String;
begin
  if CurUninstallStep = usAppMutexCheck then  { comes after the user has confirmed uninstalling }
  begin
    if (not CheckTaskStopped) or (not CheckServerStopped(ExpandConstant('{app}'))) then
      Abort;
  end
  else if CurUninstallStep = usUninstall then
  begin
    if GetExistingPython(0) = '' then  { otherwise '.venv' is not from the installer }
      DelTree(ExpandConstant('{app}\.venv'), True, True, True);
  end;
  if (CurUninstallStep = usUninstall) and (IsAdmin or (not IsUninstallUnattended)) then
  begin
    Actions := '';
    if GetTaskStatus <> TaskNone then
      Actions := Actions + ' unregister';
    if FileExists(ExpandConstant('{app}\firewall_rule.txt')) then
      Actions := Actions + ' firewall-delete';
    if Actions <> '' then
    begin
      if IsUninstallUnattended then
        Actions := Actions + ' --quiet';
      RunTaskCommand('admin' + Actions);
    end;
  end;
end;
