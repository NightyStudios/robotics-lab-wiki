@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0so101.ps1" %*
exit /b %errorlevel%
