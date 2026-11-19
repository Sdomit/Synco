#ifndef SyncoVersion
  #error Pass /DSyncoVersion from packaging/build_installer.ps1
#endif

[Setup]
AppId={{E2EF4072-80EB-4AFE-860F-42B100DAEF56}
AppName=Synco
AppVersion={#SyncoVersion}
AppPublisher=Synco contributors
DefaultDirName={autopf}\Synco
DefaultGroupName=Synco
DisableProgramGroupPage=yes
DisableWelcomePage=no
DisableDirPage=no
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
LicenseFile=..\LICENSE
SetupIconFile=..\build\synco\Synco.ico
UninstallDisplayIcon={app}\Synco.exe
WizardStyle=modern
WizardImageFile=..\build\synco\Wizard.bmp
WizardSmallImageFile=..\build\synco\WizardSmall.bmp
OutputDir=..\dist
OutputBaseFilename=Synco-{#SyncoVersion}-Setup
Compression=lzma2/fast
SolidCompression=yes

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"
Name: "plugins"; Description: "Install editor plugins after setup"

[Files]
Source: "..\dist\Synco\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Synco"; Filename: "{app}\Synco.exe"
Name: "{group}\Uninstall Synco"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Synco"; Filename: "{app}\Synco.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\synco-cli.exe"; Parameters: "plugins --install-detected"; Tasks: plugins; StatusMsg: "Installing plugins for detected editors..."; Flags: runhidden runasoriginaluser
Filename: "{app}\Synco.exe"; Description: "Launch Synco"; Flags: postinstall nowait skipifsilent

[Code]
var
  PluginsSelected, CacheSelected: Boolean;

procedure RunCleanup(const Arguments: String);
var
  ExitCode: Integer;
begin
  Log('Running synco-cli ' + Arguments);
  if not Exec(ExpandConstant('{app}\synco-cli.exe'), Arguments, ExpandConstant('{app}'),
      SW_HIDE, ewWaitUntilTerminated, ExitCode) or (ExitCode <> 0) then
    SuppressibleMsgBox('Synco could not complete ' + Arguments + ' (code ' +
      IntToStr(ExitCode) + ').', mbError, MB_OK, IDOK);
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
begin
  if Step = usUninstall then begin
    if PluginsSelected then RunCleanup('plugins --uninstall-all');
    if CacheSelected then RunCleanup('--clear-cache-settings');
  end;
end;

function InitializeUninstall: Boolean;
var
  Form: TSetupForm;
  PluginsBox, CacheBox: TNewCheckBox;
  ContinueButton, CancelButton: TNewButton;
begin
  Result := True;
  PluginsSelected := True;
  CacheSelected := False;
  if UninstallSilent then Exit;

  Form := CreateCustomForm(356, 124, True, True);
  try
    Form.Caption := 'Uninstall Synco';
    PluginsBox := TNewCheckBox.Create(Form);
    PluginsBox.Parent := Form;
    PluginsBox.SetBounds(ScaleX(16), ScaleY(16), ScaleX(326), ScaleY(24));
    PluginsBox.Caption := 'Uninstall editor plugins managed by this installation';
    PluginsBox.Checked := True;
    CacheBox := TNewCheckBox.Create(Form);
    CacheBox.Parent := Form;
    CacheBox.SetBounds(ScaleX(16), ScaleY(46), ScaleX(326), ScaleY(24));
    CacheBox.Caption := 'Remove my local Synco cache and settings';
    ContinueButton := TNewButton.Create(Form);
    ContinueButton.Parent := Form;
    ContinueButton.SetBounds(ScaleX(180), ScaleY(86), ScaleX(76), ScaleY(24));
    ContinueButton.Caption := 'Continue';
    ContinueButton.ModalResult := mrOk;
    ContinueButton.Default := True;
    CancelButton := TNewButton.Create(Form);
    CancelButton.Parent := Form;
    CancelButton.SetBounds(ScaleX(264), ScaleY(86), ScaleX(76), ScaleY(24));
    CancelButton.Caption := 'Cancel';
    CancelButton.ModalResult := mrCancel;
    CancelButton.Cancel := True;
    Result := Form.ShowModal = mrOk;
    PluginsSelected := PluginsBox.Checked;
    CacheSelected := CacheBox.Checked;
  finally
    Form.Free;
  end;
end;
