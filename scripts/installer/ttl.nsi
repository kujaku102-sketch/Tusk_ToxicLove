; Tusk_ToxicLove の Windows インストーラー（NSIS 3、Unicode）。scripts/build_windows.py が makensis で呼ぶ。
;   makensis -DVERSION=0.1.0 -DAPPDIR=<dist/Tusk_ToxicLove> -DICON=<icon.ico> -DOUTFILE=<setup.exe> ttl.nsi
;
; ユーザーごとに入れる（管理者いらない）。入れる先は %LOCALAPPDATA%\Programs\Tusk_ToxicLove。
; ttl-core.exe の中身（Python ＋ ttl）は入れた直後に %LOCALAPPDATA%\Tusk_ToxicLove\core に展開しておく。
; 消す時はアプリと展開物だけ消す。キャラ・ルーム・設定（%APPDATA%\Tusk_ToxicLove）とワークスペースは残す。

Unicode true
ManifestDPIAware true
SetCompressor /SOLID lzma
RequestExecutionLevel user

!define APP "Tusk_ToxicLove"
!define EXE "tusk-toxiclove.exe"
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP}"
!define WEBVIEW2_GUID "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"

Name "${APP}"
OutFile "${OUTFILE}"
InstallDir "$LOCALAPPDATA\Programs\${APP}"
InstallDirRegKey HKCU "${UNINST_KEY}" "InstallLocation"
BrandingText "${APP} ${VERSION}"

VIProductVersion "${VERSION}.0"
VIAddVersionKey /LANG=1041 "ProductName" "${APP}"
VIAddVersionKey /LANG=1041 "FileDescription" "${APP} セットアップ"
VIAddVersionKey /LANG=1041 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=1041 "ProductVersion" "${VERSION}"
VIAddVersionKey /LANG=1041 "LegalCopyright" ""

!include "MUI2.nsh"

!define MUI_ICON "${ICON}"
!define MUI_UNICON "${ICON}"
!define MUI_ABORTWARNING
!define MUI_COMPONENTSPAGE_NODESC
!define MUI_FINISHPAGE_RUN "$INSTDIR\${EXE}"

!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "Japanese"

Section "本体" SecMain
  SectionIn RO
  SetOutPath "$INSTDIR"
  File "${APPDIR}\${EXE}"
  File "${APPDIR}\WebView2Loader.dll"
  File "${APPDIR}\ttl-core.exe"
  File "${APPDIR}\はじめに.txt"
  WriteUninstaller "$INSTDIR\uninstall.exe"

  DetailPrint "ttl-core を展開中…"
  nsExec::ExecToLog '"$INSTDIR\ttl-core.exe" --ttl-unpack'
  Pop $0
  StrCmp $0 "0" +2
    DetailPrint "展開は初回起動時にやる（$0）"

  CreateShortcut "$SMPROGRAMS\${APP}.lnk" "$INSTDIR\${EXE}"

  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "${APP}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\${EXE}"
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKCU "${UNINST_KEY}" "QuietUninstallString" '"$INSTDIR\uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "EstimatedSize" 120000
SectionEnd

Section "デスクトップ" SecDesktop
  CreateShortcut "$DESKTOP\${APP}.lnk" "$INSTDIR\${EXE}"
SectionEnd

Section "ターミナルで ttl-core" SecPath
  nsExec::ExecToLog '"$INSTDIR\ttl-core.exe" --ttl-path add'
  Pop $0
SectionEnd

; WebView2 が無い PC（古い Windows 10 など）だけ、入れ方のページを開く
Function .onInstSuccess
  ReadRegStr $0 HKLM "SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\${WEBVIEW2_GUID}" "pv"
  StrCmp $0 "" 0 +2
    ReadRegStr $0 HKCU "Software\Microsoft\EdgeUpdate\Clients\${WEBVIEW2_GUID}" "pv"
  StrCmp $0 "" +2 0
  StrCmp $0 "0.0.0.0" 0 done
    MessageBox MB_YESNO|MB_ICONEXCLAMATION "WebView2 が要る。入れる？" /SD IDNO IDNO done
    ExecShell "open" "https://go.microsoft.com/fwlink/p/?LinkId=2124703"
  done:
FunctionEnd

Section "Uninstall"
  nsExec::ExecToLog '"$INSTDIR\ttl-core.exe" --ttl-path remove'
  Pop $0
  Delete "$INSTDIR\${EXE}"
  Delete "$INSTDIR\WebView2Loader.dll"
  Delete "$INSTDIR\ttl-core.exe"
  Delete "$INSTDIR\はじめに.txt"
  Delete "$INSTDIR\uninstall.exe"
  RMDir "$INSTDIR"
  RMDir /r "$LOCALAPPDATA\${APP}\core"
  RMDir "$LOCALAPPDATA\${APP}"
  Delete "$SMPROGRAMS\${APP}.lnk"
  Delete "$DESKTOP\${APP}.lnk"
  DeleteRegKey HKCU "${UNINST_KEY}"
SectionEnd
