@echo off
chcp 65001 >nul 2>nul
title Ledger Management System
cd /d "%~dp0"

echo.
echo ============================================================
echo     Testing Institution Ledger Management System
echo ============================================================
echo.

set "PYEXE="
where py >nul 2>nul
if %errorlevel%==0 set "PYEXE=py -3"
if not defined PYEXE where python >nul 2>nul
if not defined PYEXE if %errorlevel%==0 set "PYEXE=python"
if not defined PYEXE where python3 >nul 2>nul
if not defined PYEXE if %errorlevel%==0 set "PYEXE=python3"
if not defined PYEXE goto NOPYTHON

echo Python : %PYEXE%
%PYEXE% --version
echo.

echo ------------------------------------------------------------
echo   STEP 1 - WHO CAN OPEN THIS SYSTEM
echo     1) LAN   - this PC + other computers on the LAN  [default]
echo     2) LOCAL - this PC only
echo ------------------------------------------------------------
set "MODE="
set /p "MODE=  Type 1 or 2, then press Enter [1]: "
if "%MODE%"=="2" (set "HOSTARG=--local") else (set "HOSTARG=")
echo.

echo ------------------------------------------------------------
echo   STEP 2 - WHICH PORT TO LISTEN ON (default 8080)
echo     Others will open:  http://THIS-PC-IP:PORT/
echo     If the port is busy, the system uses the next free one.
echo ------------------------------------------------------------
set "PORT="
set /p "PORT=  Type a port number, then press Enter [8080]: "
if not defined PORT set "PORT=8080"
set "BAD="
for /f "delims=0123456789" %%a in ("%PORT%") do set "BAD=1"
if defined BAD set "PORT=8080"
echo.

echo Starting the server now. Your browser will open automatically.
echo Keep THIS WINDOW OPEN. Closing it will stop the system.
echo On the FIRST run Windows may ask about the firewall -
echo please click ALLOW, or other computers cannot connect.
echo.

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

%PYEXE% "%~dp0server.py" %HOSTARG% --port %PORT%
set "RC=%errorlevel%"

echo.
echo ------------------------------------------------------------
echo The server has stopped. (exit code %RC%)
echo If errors appeared above, please KEEP THIS WINDOW OPEN
echo and send the text to the developer.
echo ------------------------------------------------------------
echo.
pause
exit /b %RC%

:NOPYTHON
echo.
echo ============================================================
echo   [ERROR] Python was NOT found on this computer.
echo ============================================================
echo.
echo   This system needs Python 3.8 or newer (it is FREE).
echo.
echo   1) Download from:  https://www.python.org/downloads/
echo   2) Run the installer.
echo   3) IMPORTANT - on the FIRST screen, tick the checkbox
echo      "Add Python to PATH"  (it is at the bottom).
echo   4) After installing, run the start script again.
echo.
pause
exit /b 1
