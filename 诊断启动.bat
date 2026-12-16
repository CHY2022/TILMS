@echo off
setlocal enableextensions
title Ledger System - Diagnose
cd /d "%~dp0"

if not exist "%~dp0data" mkdir "%~dp0data" 2>nul

echo.
echo ============================================================
echo   Ledger System - Environment Check
echo ============================================================
echo.
echo Folder      : %~dp0
echo Date / Time : %DATE%  %TIME%
echo.

echo ---- [1] program files -------------------------------------
if exist "%~dp0server.py"           (echo   [ OK ] server.py) else (echo   [MISS] server.py)
if exist "%~dp0backend\api.py"      (echo   [ OK ] backend\api.py) else (echo   [MISS] backend\api.py)
if exist "%~dp0backend\database.py" (echo   [ OK ] backend\database.py) else (echo   [MISS] backend\database.py)
if exist "%~dp0web\index.html"      (echo   [ OK ] web\index.html) else (echo   [MISS] web\index.html)
if exist "%~dp0web\app.js"          (echo   [ OK ] web\app.js) else (echo   [MISS] web\app.js)
echo.

echo ---- [2] Python -------------------------------------------
where py 2>nul
py -3 --version 2>nul
python --version 2>nul
python3 --version 2>nul
echo.

echo ---- [3] ports already listening (TCP) --------------------
netstat -ano -p tcp | findstr LISTENING | findstr ":80"
echo.

echo ---- [4] files under the data folder -----------------------
dir /b "%~dp0data" 2>nul
echo.

echo ============================================================
echo   Check finished. If you need help, send this whole screen.
echo ============================================================
echo.
pause
