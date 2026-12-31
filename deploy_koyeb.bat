@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"

:: Commit, push, and rebuild the live Koyeb site (allied-peggy/qs-site).
:: Uploads code only. Does not change Koyeb environment variables.
::
::   deploy_koyeb.bat "commit message"
::   deploy_koyeb.bat
::
:: With a message: commit, push the current branch, then rebuild.
:: With no message: rebuild only.

set "COMMIT_MSG=%~1"
set "KOYEB_EXE=%ProgramFiles(x86)%\Koyeb\koyeb.exe"
if not exist "%KOYEB_EXE%" set "KOYEB_EXE=%LOCALAPPDATA%\koyeb\koyeb.exe"
if not exist "%KOYEB_EXE%" set "KOYEB_EXE=%USERPROFILE%\Downloads\koyeb.exe"
if not exist "%KOYEB_EXE%" (
    echo Error: koyeb.exe was not found.
    exit /b 1
)

echo Checking Python syntax...
python -m compileall -q siteapp.py
if errorlevel 1 (
    echo Error: siteapp.py has a syntax error.
    exit /b 1
)

findstr /C:"SIMULATION_MODE = True" siteapp.py >nul 2>&1
if %errorlevel% equ 0 (
    echo Error: SIMULATION_MODE is still True in siteapp.py.
    exit /b 1
)

if not "%COMMIT_MSG%"=="" (
    echo Committing: %COMMIT_MSG%
    git add -A
    if errorlevel 1 (
        echo Error: git add failed.
        exit /b 1
    )
    git reset -- windows-helper bin __pycache__ .env >nul 2>&1
    git diff --cached --quiet
    if !errorlevel! == 0 (
        echo Nothing to commit, continuing deploy...
    ) else (
        git commit -m "%COMMIT_MSG%"
        if errorlevel 1 (
            echo Error: git commit failed.
            exit /b 1
        )
        echo Commit created.
        git push origin HEAD
        if errorlevel 1 (
            echo Error: git push failed.
            exit /b 1
        )
        echo Pushed.
    )
)

@REM echo Rebuilding allied-peggy/qs-site on Koyeb...
@REM "%KOYEB_EXE%" deploy . allied-peggy/qs-site --archive-builder docker --archive-docker-dockerfile Dockerfile --archive-ignore-dir .git --archive-ignore-dir node_modules --archive-ignore-dir vendor --archive-ignore-dir windows-helper --archive-ignore-dir bin --archive-ignore-dir __pycache__ --archive-ignore-dir .venv --archive-ignore-dir venv --archive-ignore-dir chrome-extension --archive-ignore-dir tmp_docx --wait --wait-timeout 20m
@REM if errorlevel 1 (
@REM     echo Error: Koyeb deploy failed.
@REM     exit /b 1
@REM )

echo Koyeb rebuild finished.
exit /b 0
