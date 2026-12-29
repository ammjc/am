@echo off
setlocal EnableExtensions
chcp 65001 >nul

REM ============================================================
REM  MiniBox public deploy - ONE CLICK
REM  Usage: right-click this file -> Run as administrator
REM  It will: self-elevate -> install WSL2 if missing -> deploy backend + tunnel
REM  After WSL install it asks for a REBOOT; run this file again after reboot.
REM ============================================================

set "DEPLOY_WIN=C:\Users\Tim\WorkBuddy\2026-12-02-14-27-48\MiniBox\deploy"
set "DEPLOY_WSL=/mnt/c/Users/Tim/WorkBuddy/2026-12-02-14-27-48/MiniBox/deploy"

REM ---- Step 0: self-elevate to administrator ----
net session >nul 2>&1
if %errorlevel% neq 0 (
  echo [INFO] Requesting administrator privileges, please click YES on the UAC prompt...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b 0
)
echo [OK] Running as administrator.

REM ---- Step 1: check whether WSL + Ubuntu is ready ----
echo.
echo [CHECK] Detecting WSL and Ubuntu...
wsl.exe -l -q 2>nul | find /i "Ubuntu" >nul
if %errorlevel% neq 0 (
  echo [INFO] WSL/Ubuntu not found. Installing WSL2 + Ubuntu 22.04...
  echo         This may take a few minutes.
  powershell -NoProfile -ExecutionPolicy Bypass -File "%DEPLOY_WIN%\01_install_wsl2.ps1"
  echo.
  echo ============================================================
  echo  [ACTION NEEDED] Please REBOOT your computer now.
  echo  After reboot, open Ubuntu once to set username/password,
  echo  then RIGHT-CLICK this file -> Run as administrator AGAIN.
  echo ============================================================
  pause
  exit /b 0
)
echo [OK] Ubuntu detected.

REM ---- Step 2: deploy inside WSL ----
echo.
echo [DEPLOY] Starting real backend + public tunnel inside WSL...
wsl.exe -u root bash -c "cd %DEPLOY_WSL% && bash 02_wsl_deploy.sh"

echo.
echo ============================================================
echo  Finished. If successful, open PUBLIC_URL.txt in the deploy
echo  folder to get the public link. To stop: run 03_stop.sh in WSL.
echo ============================================================
pause
