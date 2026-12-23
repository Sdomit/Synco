#ifndef SyncoVersion
  #error Pass /DSyncoVersion from packaging/build_installer.ps1
#endif

#ifndef SyncoId
  #define SyncoId "{E2EF4072-80EB-4AFE-860F-42B100DAEF56}"
#endif

[Setup]
AppId={{#SyncoId}
CloseApplications=yes
RestartApplications=no
UsePreviousAppDir=yes
UsePreviousPrivileges=yes
AppName=Synco
AppVersion={#SyncoVersion}
AppPublisher=Sarmad Domit
AppPublisherURL=https://www.sarmaddomit.com/
AppSupportURL=https://github.com/Sdomit/Synco/issues
AppUpdatesURL=https://github.com/Sdomit/Synco/releases
AppContact=https://www.sarmaddomit.com/
VersionInfoCompany=Sarmad Domit
VersionInfoCopyright=Copyright (C) 2026 Sarmad Domit. GPL-3.0-or-later.
DefaultDirName={autopf}\Synco
DefaultGroupName=Synco
DisableProgramGroupPage=yes
DisableWelcomePage=no
DisableDirPage=no
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
; Qt 6 needs Windows 10 1809 or later.
MinVersion=10.0.17763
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
Name: "plugins"; Description: "Install plugins for newly detected editors"; Flags: unchecked checkedonce

[Files]
Source: "..\dist\Synco\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
#include "..\build\synco\obsolete.iss"

[Icons]
Name: "{group}\Synco"; Filename: "{app}\Synco.exe"
Name: "{group}\Uninstall Synco"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Synco"; Filename: "{app}\Synco.exe"; Tasks: desktopicon

[Messages]
FinishedLabel=Setup has finished installing [name] on your computer. Restart any open editors to load updated Synco plugins.
FinishedLabelNoIcons=Setup has finished installing [name] on your computer. Restart any open editors to load updated Synco plugins.

[Run]
Filename: "{app}\synco-cli.exe"; Parameters: "plugins --update-installed"; Check: Upgrading; StatusMsg: "Updating installed editor plugins..."; Flags: runhidden runasoriginaluser
Filename: "{app}\synco-cli.exe"; Parameters: "plugins --install-detected"; Tasks: plugins; StatusMsg: "Installing plugins for detected editors..."; Flags: runhidden runasoriginaluser
Filename: "{app}\Synco.exe"; Description: "Launch Synco"; Flags: postinstall nowait skipifsilent

[Code]
var
  PluginsSelected, CacheSelected, PreviousInstall: Boolean;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  PreviousDir: String;
begin
  PreviousInstall := RegQueryStringValue(HKA,
    'Software\Microsoft\Windows\CurrentVersion\Uninstall\{#SyncoId}_is1',
    'InstallLocation', PreviousDir) and
    (CompareText(AddBackslash(PreviousDir), AddBackslash(WizardDirValue)) = 0);
  Result := '';
end;

function Upgrading: Boolean;
begin
  Result := PreviousInstall;
end;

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
