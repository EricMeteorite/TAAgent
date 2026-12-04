@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\setup_local.ps1" -ConnectClients
set "install_result=%errorlevel%"
if not "%install_result%"=="0" echo TAAgent setup did not finish. See the message above.
pause
exit /b %install_result%
