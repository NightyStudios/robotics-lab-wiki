@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0..\support\windows\install-path.ps1"
exit /b %errorlevel%
