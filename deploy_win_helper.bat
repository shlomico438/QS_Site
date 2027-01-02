@echo off
setlocal EnableExtensions
cd /d "%~dp0"

:: Build the Windows medical helper and upload the installer to R2.
:: Reads R2 settings from .env. Does not print secrets.
::
::   deploy_win_helper.bat
::   deploy_win_helper.bat 0.1.18
::
:: With no version: keep the project version if it is newer than the live
:: installer, otherwise bump the patch number.
:: With a version: write that version into the project, then build and upload.

echo Deploying the Windows medical helper...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\deploy_win_helper.ps1" %*
if errorlevel 1 (
    echo Error: helper deploy failed.
    exit /b 1
)

echo Helper deploy finished.
exit /b 0
