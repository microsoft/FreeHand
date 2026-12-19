; Electron's sandbox needs ALL APPLICATION PACKAGES (S-1-15-2-1) read access to the install folder. The default
; per-user folder inherits it, but a custom folder such as E:\apps\Freehand may not, and the app then exits with
; "Sandboxed processes cannot read ...". Grant it for the installed tree on every install/upgrade.
!macro customInstall
  nsExec::ExecToLog 'icacls "$INSTDIR" /grant "*S-1-15-2-1:(OI)(CI)(RX)" /T /C /Q'
!macroend
