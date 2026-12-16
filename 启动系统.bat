@echo off
setlocal enableextensions
title Ledger Management System - Launcher
cd /d "%~dp0"

rem ===== open the log file FIRST, so a crash still leaves a trace =====
if not exist "%~dp0data" mkdir "%~dp0data" 2>nul
set "LOGF=%~dp0data\startup.log"
echo. >> "%LOGF%"
echo [launcher] start %DATE% %TIME% >> "%LOGF%"

echo.
echo ============================================================
echo     Testing Institution Ledger Management System
echo ============================================================
echo.

rem ===== 1: make sure the program files are present =====
if not exist "%~dp0server.py" goto NOFILE
if not exist "%~dp0backend\api.py" goto NOFILE
if not exist "%~dp0backend\database.py" goto NOFILE
if not exist "%~dp0backend\xlsx_lite.py" goto NOFILE
if not exist "%~dp0web\index.html" goto NOFILE
if not exist "%~dp0web\app.js" goto NOFILE
if not exist "%~dp0web\style.css" goto NOFILE
echo [launcher] program files OK >> "%LOGF%"

rem ===== 2: find a usable Python 3 =====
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

echo Python : %PYEXE%
echo [launcher] python=%PYEXE% >> "%LOGF%"
%PYEXE% --version
echo.

rem ===== 3: ask how it will be used =====
echo ------------------------------------------------------------
echo   STEP 1 - WHO CAN OPEN THIS SYSTEM
echo     1. LAN   - this PC + other computers on the LAN  [default]
echo     2. LOCAL - this PC only
echo ------------------------------------------------------------
set "MODE="
set /p "MODE=  Type 1 or 2, then press Enter [1]: "
set "HOSTARG="
if "%MODE%"=="2" set "HOSTARG=--local"
echo [launcher] mode=[%MODE%] hostarg=[%HOSTARG%] >> "%LOGF%"
echo.

rem ===== 4: ask which port =====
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
echo [launcher] port=[%PORT%] >> "%LOGF%"
echo.

echo Starting the server now. Your browser will open automatically.
echo Keep THIS WINDOW OPEN. Closing it will stop the system.
echo On the FIRST run Windows may ask about the firewall -
echo please click ALLOW, or other computers cannot connect.
echo.

rem ===== 5: run the server (unbuffered, so progress shows at once) =====
%PYEXE% -u "%~dp0server.py" %HOSTARG% --port %PORT%
set "RC=%errorlevel%"
echo [launcher] server stopped, code=%RC% >> "%LOGF%"

echo.
echo ------------------------------------------------------------
echo The server has stopped. (exit code %RC%)
echo If a red error line appeared above, please KEEP THIS WINDOW
echo OPEN and send it to the developer.
echo Log file written to:  data\startup.log
echo ------------------------------------------------------------
echo.
pause
exit /b %RC%

:NOFILE
echo.
echo ============================================================
echo   [ERROR] Program files are MISSING in this folder.
echo ============================================================
echo   Please UNZIP the WHOLE package again into a normal folder,
echo   and do NOT run it directly from inside the ZIP file.
echo.
echo   Required: server.py, the backend folder and the web folder.
echo.
echo   Current folder:
echo   %~dp0
echo.
echo [launcher] ERROR: missing files >> "%LOGF%"
pause
exit /b 1

:NOPYTHON
echo.
echo ============================================================
echo   [ERROR] Python 3 was NOT found on this computer.
echo ============================================================
echo.
echo   This system needs Python 3.8 or newer (it is FREE).
echo.
echo   1. Download from:  https://www.python.org/downloads/
echo   2. Run the installer.
echo   3. IMPORTANT - on the FIRST screen, tick the checkbox
echo      "Add Python to PATH"  (it is at the bottom).
echo   4. After installing, run this start script again.
echo.
echo [launcher] ERROR: python not found >> "%LOGF%"
pause
exit /b 1
