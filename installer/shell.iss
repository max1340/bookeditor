; Own look for the installer wizard (included from setup.iss).
; Colours mirror studio_v2/frontend/css/tokens.css; bitmaps come from installer/make_assets.py.
; Everything here is cosmetic: silent installs (/VERYSILENT) never create the wizard form,
; so none of this code runs for OTA updates.

#include "whatsnew.iss"

[CustomMessages]
russian.FinishTitle=Установка завершена
russian.FinishLead=FB2 Repair Studio установлена и готова к работе.
russian.FinishLaunch=Запустить FB2 Repair Studio
english.FinishTitle=Setup complete
english.FinishLead=FB2 Repair Studio is installed and ready to use.
english.FinishLaunch=Launch FB2 Repair Studio
russian.WelcomeLead=Бережная корректура FB2: исправляет тире, кавычки, разрывы строк и опечатки, а правки показывает наглядно.
russian.DirLead=Программа будет установлена в эту папку. Чтобы выбрать другую, нажмите «Обзор».
russian.WelcomeVersion=Версия %1
russian.BtnNext=Далее
russian.BtnInstall=Установить
russian.BtnFinish=Готово
russian.BtnBack=Назад
russian.BtnCancel=Отмена
english.WelcomeLead=Careful FB2 proofreading: fixes dashes, quotes, line breaks and typos, and shows every edit clearly.
english.DirLead=The program will be installed in this folder. To choose another one, click Browse.
english.WelcomeVersion=Version %1
english.BtnNext=Next
english.BtnInstall=Install
english.BtnFinish=Finish
english.BtnBack=Back
english.BtnCancel=Cancel

[Code]
const
  BM_CLICK = $00F5;
  UiFont = 'Segoe UI';

var
  ProgTrack, ProgFill: TPanel;
  ProgPercent: TNewStaticText;
  NextCover, NextCoverIn, BackCover, BackCoverIn, CancelCover, CancelCoverIn: TPanel;
  BrowseCover, BrowseCoverIn: TPanel;
  LaunchBoxOuter, LaunchBoxInner: TPanel;

function PostMessageW(hWnd: HWND; Msg: UINT; wParam: Longint; lParam: Longint): BOOL;
  external 'PostMessageW@user32.dll stdcall';

function Rgb(R, G, B: Integer): TColor;
begin
  Result := R + (G shl 8) + (B shl 16);
end;

function ClBg: TColor;       begin Result := Rgb($F8, $F8, $F9); end;
function ClSurface: TColor;  begin Result := Rgb($FF, $FF, $FF); end;
function ClInk: TColor;      begin Result := Rgb($11, $12, $14); end;
function ClInk2: TColor;     begin Result := Rgb($52, $57, $60); end;
function ClInk3: TColor;     begin Result := Rgb($6B, $72, $80); end;
function ClBorder: TColor;   begin Result := Rgb($E5, $E7, $EB); end;
function ClAccent: TColor;   begin Result := Rgb($18, $18, $1B); end;

procedure StyleLabel(L: TNewStaticText; Size: Integer; Bold: Boolean; Color: TColor);
begin
  L.Font.Name := UiFont;
  L.Font.Size := Size;
  if Bold then
    L.Font.Style := [fsBold]
  else
    L.Font.Style := [];
  L.Font.Color := Color;
  L.Color := ClBg;
end;

procedure CoverClick(Sender: TObject);
var
  Target: TNewButton;
begin
  case TPanel(Sender).Tag of
    1: Target := WizardForm.NextButton;
    2: Target := WizardForm.BackButton;
    4: Target := WizardForm.DirBrowseButton;
  else
    Target := WizardForm.CancelButton;
  end;
  if Target.Enabled then
    PostMessageW(Target.Handle, BM_CLICK, 0, 0);
end;

{ Flat button drawn over a stock button: the stock one still owns focus, Enter and Esc. }
procedure MakeCover(Real: TNewButton; Tag: Integer; Primary: Boolean; var Outer, Inner: TPanel);
begin
  Outer := TPanel.Create(WizardForm);
  Outer.Parent := TWinControl(Real.Parent);
  Outer.BevelOuter := bvNone;
  Outer.ParentBackground := False;
  Outer.SetBounds(Real.Left, Real.Top, Real.Width, Real.Height);
  Outer.Tag := Tag;
  Outer.Cursor := crHand;
  Outer.OnClick := @CoverClick;
  if Primary then
    Outer.Color := ClAccent
  else
    Outer.Color := ClBorder;

  Inner := TPanel.Create(WizardForm);
  Inner.Parent := Outer;
  Inner.BevelOuter := bvNone;
  Inner.ParentBackground := False;
  Inner.Font.Name := UiFont;
  Inner.Font.Size := 9;
  Inner.Tag := Tag;
  Inner.Cursor := crHand;
  Inner.OnClick := @CoverClick;
  if Primary then
  begin
    Inner.SetBounds(0, 0, Outer.Width, Outer.Height);
    Inner.Color := ClAccent;
    Inner.Font.Color := ClSurface;
    Inner.Font.Style := [fsBold];
  end
  else
  begin
    Inner.SetBounds(1, 1, Outer.Width - 2, Outer.Height - 2);
    Inner.Color := ClSurface;
    Inner.Font.Color := ClInk;
  end;
end;

{ Own flat checkbox for "Launch": the stock one is drawn by the system theme in blue.
  The stock list stays hidden and keeps the state, so Inno still launches the app on Finish. }
procedure SyncLaunchBox;
var
  On: Boolean;
begin
  On := (WizardForm.RunList.Items.Count > 0) and WizardForm.RunList.Checked[0];
  if On then
  begin
    LaunchBoxInner.Color := ClAccent;
    LaunchBoxInner.Caption := '✓';
    LaunchBoxInner.Font.Color := ClSurface;
  end
  else
  begin
    LaunchBoxInner.Color := ClSurface;
    LaunchBoxInner.Caption := '';
  end;
end;

procedure LaunchBoxClick(Sender: TObject);
begin
  if WizardForm.RunList.Items.Count = 0 then
    exit;
  WizardForm.RunList.Checked[0] := not WizardForm.RunList.Checked[0];
  SyncLaunchBox;
end;

procedure SyncCovers;
begin
  NextCover.Visible := WizardForm.NextButton.Visible;
  BackCover.Visible := WizardForm.BackButton.Visible;
  CancelCover.Visible := WizardForm.CancelButton.Visible;
  NextCoverIn.Caption := WizardForm.NextButton.Caption;
  BackCoverIn.Caption := WizardForm.BackButton.Caption;
  CancelCoverIn.Caption := WizardForm.CancelButton.Caption;
end;

procedure InitializeWizard;
var
  Title, Lead, Ver: TNewStaticText;
  Page: TNewNotebookPage;
  X, W, BrowseW: Integer;
begin
  WizardForm.Color := ClBg;
  WizardForm.Font.Name := UiFont;
  WizardForm.Bevel.Visible := False;
  WizardForm.Bevel1.Visible := False;
  WizardForm.MainPanel.Color := ClBg;
  WizardForm.PageNameLabel.Font.Name := UiFont;
  WizardForm.PageNameLabel.Font.Size := 11;
  WizardForm.PageNameLabel.AutoSize := False;
  WizardForm.PageNameLabel.SetBounds(WizardForm.PageNameLabel.Left, ScaleY(8), WizardForm.MainPanel.Width - ScaleX(32), ScaleY(22));
  WizardForm.PageDescriptionLabel.AutoSize := False;
  WizardForm.PageDescriptionLabel.SetBounds(WizardForm.PageNameLabel.Left, ScaleY(32), WizardForm.MainPanel.Width - ScaleX(32), ScaleY(18));
  WizardForm.PageNameLabel.Font.Color := ClInk;
  WizardForm.PageDescriptionLabel.Font.Name := UiFont;
  WizardForm.PageDescriptionLabel.Font.Color := ClInk3;
  WizardForm.WizardSmallBitmapImage.Visible := False;
  WizardForm.PageNameLabel.Width := WizardForm.MainPanel.Width - ScaleX(32);
  WizardForm.PageDescriptionLabel.Width := WizardForm.MainPanel.Width - ScaleX(32);
  WizardForm.InnerPage.Color := ClBg;

  { --- Welcome: own copy on the right of the dark panel --- }
  Page := WizardForm.WelcomePage;
  Page.Color := ClBg;
  WizardForm.WelcomeLabel1.Visible := False;
  WizardForm.WelcomeLabel2.Visible := False;
  X := WizardForm.WizardBitmapImage.Width + ScaleX(28);
  W := Page.Width - X - ScaleX(24);

  Title := TNewStaticText.Create(WizardForm);
  Title.Parent := Page;
  Title.SetBounds(X, ScaleY(56), W, ScaleY(40));
  Title.AutoSize := False;
  Title.Caption := '{#AppName}';
  StyleLabel(Title, 22, True, ClInk);

  Ver := TNewStaticText.Create(WizardForm);
  Ver.Parent := Page;
  Ver.SetBounds(X, ScaleY(98), W, ScaleY(20));
  Ver.AutoSize := False;
  Ver.Caption := FmtMessage(CustomMessage('WelcomeVersion'), ['{#AppVersion}']);
  StyleLabel(Ver, 9, False, ClInk3);

  Lead := TNewStaticText.Create(WizardForm);
  Lead.Parent := Page;
  Lead.SetBounds(X, ScaleY(140), W, ScaleY(72));
  Lead.AutoSize := False;
  Lead.WordWrap := True;
  Lead.Caption := CustomMessage('WelcomeLead');
  StyleLabel(Lead, 10, False, ClInk2);

  { --- Finish page: own copy next to the dark panel, what's new, flat launch checkbox --- }
  Page := WizardForm.FinishedPage;
  Page.Color := ClBg;
  WizardForm.FinishedHeadingLabel.Visible := False;
  WizardForm.FinishedLabel.Visible := False;
  X := WizardForm.WizardBitmapImage2.Width + ScaleX(28);
  W := Page.Width - X - ScaleX(24);

  Title := TNewStaticText.Create(WizardForm);
  Title.Parent := Page;
  Title.SetBounds(X, ScaleY(40), W, ScaleY(36));
  Title.AutoSize := False;
  Title.Caption := CustomMessage('FinishTitle');
  StyleLabel(Title, 18, True, ClInk);

  Lead := TNewStaticText.Create(WizardForm);
  Lead.Parent := Page;
  Lead.SetBounds(X, ScaleY(82), W, ScaleY(22));
  Lead.AutoSize := False;
  Lead.Caption := CustomMessage('FinishLead');
  StyleLabel(Lead, 10, False, ClInk2);

  if ActiveLanguage = 'russian' then
  begin
    Ver := TNewStaticText.Create(WizardForm);
    Ver.Parent := Page;
    Ver.SetBounds(X, ScaleY(126), W, ScaleY(18));
    Ver.AutoSize := False;
    Ver.Caption := CustomMessage('WhatsNewTitle');
    StyleLabel(Ver, 9, True, ClInk);

    Lead := TNewStaticText.Create(WizardForm);
    Lead.Parent := Page;
    Lead.SetBounds(X, ScaleY(148), W, ScaleY(110));
    Lead.AutoSize := False;
    Lead.WordWrap := True;
    Lead.Caption := CustomMessage('WhatsNewBody');
    StyleLabel(Lead, 9, False, ClInk2);
  end;

  WizardForm.RunList.Visible := False;
  LaunchBoxOuter := TPanel.Create(WizardForm);
  LaunchBoxOuter.Parent := Page;
  LaunchBoxOuter.BevelOuter := bvNone;
  LaunchBoxOuter.ParentBackground := False;
  LaunchBoxOuter.Color := ClInk3;
  LaunchBoxOuter.SetBounds(X, Page.Height - ScaleY(44), ScaleX(18), ScaleY(18));
  LaunchBoxOuter.Cursor := crHand;
  LaunchBoxOuter.OnClick := @LaunchBoxClick;
  LaunchBoxInner := TPanel.Create(WizardForm);
  LaunchBoxInner.Parent := LaunchBoxOuter;
  LaunchBoxInner.BevelOuter := bvNone;
  LaunchBoxInner.ParentBackground := False;
  LaunchBoxInner.SetBounds(1, 1, LaunchBoxOuter.Width - 2, LaunchBoxOuter.Height - 2);
  LaunchBoxInner.Font.Name := 'Segoe UI Symbol';
  LaunchBoxInner.Font.Size := 9;
  LaunchBoxInner.Cursor := crHand;
  LaunchBoxInner.OnClick := @LaunchBoxClick;
  Lead := TNewStaticText.Create(WizardForm);
  Lead.Parent := Page;
  Lead.SetBounds(X + ScaleX(28), Page.Height - ScaleY(44), W - ScaleX(28), ScaleY(18));
  Lead.AutoSize := False;
  Lead.Caption := CustomMessage('FinishLaunch');
  Lead.Cursor := crHand;
  Lead.OnClick := @LaunchBoxClick;
  StyleLabel(Lead, 10, False, ClInk);

  { --- Folder page: same look, no stock folder icon, flat browse button --- }
  Page := WizardForm.SelectDirPage;
  Page.Color := ClBg;
  W := Page.Width;
  WizardForm.SelectDirBitmapImage.Visible := False;
  WizardForm.SelectDirBrowseLabel.Visible := False;
  WizardForm.SelectDirLabel.AutoSize := False;
  WizardForm.SelectDirLabel.WordWrap := True;
  WizardForm.SelectDirLabel.Caption := CustomMessage('DirLead');
  WizardForm.SelectDirLabel.SetBounds(0, ScaleY(8), W, ScaleY(40));
  WizardForm.SelectDirLabel.Font.Name := UiFont;
  WizardForm.SelectDirLabel.Font.Size := 10;
  WizardForm.SelectDirLabel.Font.Color := ClInk2;
  BrowseW := ScaleX(92);
  WizardForm.DirBrowseButton.SetBounds(W - BrowseW, ScaleY(56), BrowseW, ScaleY(26));
  WizardForm.DirEdit.SetBounds(0, ScaleY(56), W - BrowseW - ScaleX(10), ScaleY(26));
  WizardForm.DirEdit.Font.Name := UiFont;
  WizardForm.DirEdit.Font.Size := 10;
  WizardForm.DiskSpaceLabel.Font.Name := UiFont;
  WizardForm.DiskSpaceLabel.Font.Size := 9;
  WizardForm.DiskSpaceLabel.Font.Color := ClInk3;
  WizardForm.DiskSpaceLabel.Color := ClBg;

  { --- Tasks and ready pages: same fonts and colours --- }
  WizardForm.SelectTasksPage.Color := ClBg;
  WizardForm.SelectTasksLabel.Font.Name := UiFont;
  WizardForm.SelectTasksLabel.Font.Color := ClInk2;
  WizardForm.TasksList.Font.Name := UiFont;
  WizardForm.ReadyPage.Color := ClBg;
  WizardForm.ReadyLabel.Font.Name := UiFont;
  WizardForm.ReadyLabel.Font.Color := ClInk2;
  WizardForm.ReadyMemo.Font.Name := UiFont;

  { --- Progress: a thin line instead of the stock green bar --- }
  WizardForm.InstallingPage.Color := ClBg;
  WizardForm.ProgressGauge.Visible := False;
  ProgTrack := TPanel.Create(WizardForm);
  ProgTrack.Parent := WizardForm.InstallingPage;
  ProgTrack.BevelOuter := bvNone;
  ProgTrack.ParentBackground := False;
  ProgTrack.Color := ClBorder;
  ProgTrack.SetBounds(WizardForm.ProgressGauge.Left, WizardForm.ProgressGauge.Top + ScaleY(8),
    WizardForm.ProgressGauge.Width - ScaleX(48), ScaleY(3));
  ProgFill := TPanel.Create(WizardForm);
  ProgFill.Parent := ProgTrack;
  ProgFill.BevelOuter := bvNone;
  ProgFill.ParentBackground := False;
  ProgFill.Color := ClAccent;
  ProgFill.SetBounds(0, 0, 0, ProgTrack.Height);
  ProgPercent := TNewStaticText.Create(WizardForm);
  ProgPercent.Parent := WizardForm.InstallingPage;
  ProgPercent.AutoSize := False;
  ProgPercent.SetBounds(ProgTrack.Left + ProgTrack.Width + ScaleX(8), WizardForm.ProgressGauge.Top,
    ScaleX(40), ScaleY(18));
  ProgPercent.Caption := '0%';
  StyleLabel(ProgPercent, 9, False, ClInk2);
  WizardForm.StatusLabel.Font.Name := UiFont;
  WizardForm.StatusLabel.Font.Color := ClInk2;
  WizardForm.FilenameLabel.Font.Name := UiFont;
  WizardForm.FilenameLabel.Font.Color := ClInk3;

  { --- Buttons --- }
  MakeCover(WizardForm.NextButton, 1, True, NextCover, NextCoverIn);
  MakeCover(WizardForm.BackButton, 2, False, BackCover, BackCoverIn);
  MakeCover(WizardForm.CancelButton, 3, False, CancelCover, CancelCoverIn);
  MakeCover(WizardForm.DirBrowseButton, 4, False, BrowseCover, BrowseCoverIn);
  BrowseCoverIn.Caption := WizardForm.DirBrowseButton.Caption;
  SyncCovers;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  SyncCovers;
  if CurPageID = wpFinished then
  begin
    { Inno re-shows the stock list when the page opens: keep it present but invisible. }
    WizardForm.RunList.Visible := False;
    WizardForm.RunList.SetBounds(0, 0, 0, 0);
    SyncLaunchBox;
  end;
end;

procedure CurInstallProgressChanged(CurProgress, MaxProgress: Integer);
begin
  if MaxProgress > 0 then
  begin
    ProgFill.Width := MulDiv(ProgTrack.Width, CurProgress, MaxProgress);
    ProgPercent.Caption := IntToStr(MulDiv(100, CurProgress, MaxProgress)) + '%';
  end;
end;
