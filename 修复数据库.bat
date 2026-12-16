@echo off
setlocal enableextensions
title Ledger System - Repair Database
cd /d "%~dp0"

if not exist "%~dp0data" mkdir "%~dp0data" 2>nul

echo.
echo ============================================================
echo     Ledger System - Repair / Rescue Database
echo ============================================================
echo.
echo   Use this ONLY when the system reports errors like:
echo       database disk image is malformed
echo       file is not a database
echo   Your original file will NOT be deleted: a copy of the damaged
echo   file is kept under the data folder, and rescued data is
echo   written into a brand new database.
echo   Please CLOSE the running server window first.
echo.

if not exist "%~dp0repair_db.py" goto NOFILE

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

%PYEXE% -u "%~dp0repair_db.py"
set "RC=%errorlevel%"
echo.
pause
exit /b %RC%

:NOFILE
echo [ERROR] repair_db.py is missing. Please unzip the whole package again.
pause
exit /b 1

:NOPYTHON
echo [ERROR] Python 3 was not found. Install Python 3.8+ and tick "Add Python to PATH".
pause
exit /b 1
