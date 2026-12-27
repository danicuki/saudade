; Windows installer of the desktop app (Inno Setup 6). Built by .github/workflows/release.yml:
;
;   iscc /DAppVersion=0.1.0 /DAppUrl=https://where.the/project/lives /DWebView2Setup=C:\path\MicrosoftEdgeWebview2Setup.exe packaging\windows\saudade.iss
;
; It installs for the current user only, with no administrator rights: the program goes to
; %LOCALAPPDATA%\Programs\Saudade and the user's data stays in %LOCALAPPDATA%\Saudade, which the
; uninstaller never touches.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\..\dist\Saudade"
#endif
#ifndef OutputDir
  #define OutputDir "..\..\dist"
#endif

[Setup]
AppId={{6C0F4E2A-53B7-4B0E-9D5B-2F1A7C3E8D41}
AppName=Saudade
AppVersion={#AppVersion}
AppVerName=Saudade {#AppVersion}
AppPublisher=Saudade (free software)
#ifdef AppUrl
AppPublisherURL={#AppUrl}
AppSupportURL={#AppUrl}/issues
#endif
DefaultDirName={localappdata}\Programs\Saudade
DefaultGroupName=Saudade
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir={#OutputDir}
OutputBaseFilename=Saudade-{#AppVersion}-windows-x64-setup
SetupIconFile=..\icons\saudade.ico
UninstallDisplayIcon={app}\Saudade.exe
UninstallDisplayName=Saudade
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "pt"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[CustomMessages]
en.WebView2=Installing the Microsoft Edge WebView2 component that shows Saudade's window...
pt.WebView2=Instalando o componente Microsoft Edge WebView2, que mostra a janela do Saudade...

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
#ifdef WebView2Setup
Source: "{#WebView2Setup}"; DestDir: "{tmp}"; DestName: "MicrosoftEdgeWebview2Setup.exe"; Flags: deleteafterinstall; Check: NeedsWebView2
#endif

[Icons]
Name: "{autoprograms}\Saudade"; Filename: "{app}\Saudade.exe"
Name: "{autodesktop}\Saudade"; Filename: "{app}\Saudade.exe"; Tasks: desktopicon

[Run]
#ifdef WebView2Setup
; Windows 11 already has it. Elsewhere Microsoft's own small installer fetches it (the one
; moment this setup uses the internet).
Filename: "{tmp}\MicrosoftEdgeWebview2Setup.exe"; Parameters: "/silent /install"; StatusMsg: "{cm:WebView2}"; Check: NeedsWebView2; Flags: waituntilterminated
#endif
Filename: "{app}\Saudade.exe"; Description: "{cm:LaunchProgram,Saudade}"; Flags: nowait postinstall skipifsilent

[Code]
const
  WebView2Client = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';

function HasVersion(Root: Integer; Key: String): Boolean;
var
  Version: String;
begin
  Result := RegQueryStringValue(Root, Key, 'pv', Version) and (Version <> '') and (Version <> '0.0.0.0');
end;

function NeedsWebView2: Boolean;
begin
  Result := not (HasVersion(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\' + WebView2Client)
              or HasVersion(HKLM, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\' + WebView2Client)
              or HasVersion(HKCU, 'Software\Microsoft\EdgeUpdate\Clients\' + WebView2Client));
end;
