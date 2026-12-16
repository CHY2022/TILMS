@echo off
setlocal enableextensions
title Ledger System - Reset Admin Account
cd /d "%~dp0"

if not exist "%~dp0data" mkdir "%~dp0data" 2>nul

echo.
echo ============================================================
echo     Ledger System - Reset / Re-enable Admin Account
echo ============================================================
echo.
echo   Use this when the admin account cannot log in (disabled or
echo   password lost). It will re-enable an admin account and can
echo   reset its password to admin123.
echo   Your ledger data will NOT be touched.
echo   Please CLOSE the running server window first.
echo.

if not exist "%~dp0reset_admin.py" goto NOFILE

set "PYEXE="
where py >nul 2>nul
if not errorlevel 1 (
    py -3 --version >nul 2>nul
    if not errorlevel 1 set "PYEXE=py -3"
)
if not defined PYEXE (
    where python >nul 2>nul
    if not errorlevel 1 set "PYEXE=python"
)
if not defined PYEXE (
    where python3 >nul 2>nul
    if not errorlevel 1 set "PYEXE=python3"
)
if not defined PYEXE goto NOPYTHON

%PYEXE% -u "%~dp0reset_admin.py"
set "RC=%errorlevel%"
echo.
pause
exit /b %RC%

:NOFILE
echo [ERROR] reset_admin.py is missing. Please unzip the whole package again.
pause
exit /b 1

:NOPYTHON
echo [ERROR] Python 3 was not found. Install Python 3.8+ and tick "Add Python to PATH".
pause
exit /b 1
