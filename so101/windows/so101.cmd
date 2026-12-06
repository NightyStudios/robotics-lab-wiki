@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0..\support\windows\so101-launcher.ps1" %*
exit /b %errorlevel%
