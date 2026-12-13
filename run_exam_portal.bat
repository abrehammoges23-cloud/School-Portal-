@echo off
title Examination Management Portal - Abresnet Software and IT Ltd
cd /d "%~dp0"

echo ======================================================================
echo   EXAMINATION MANAGEMENT PORTAL - ABRESNET SOFTWARE AND IT LTD
echo ======================================================================
echo   Checking port 8000 for any previous server instance...

for /f "tokens=5" %%a in ('netstat -aon ^| findstr :8000 ^| findstr LISTENING') do (
    echo   [INFO] Stopping previous Exam Portal process (PID: %%a)...
    taskkill /F /PID %%a >nul 2>&1
)

echo   Starting high-concurrency exam server...
echo   Connecting to PostgreSQL database (smartexam_db)...
echo.
echo   [!] The Exam Portal will open in your browser automatically in 3s...
echo   To access from other devices on the school LAN, use the LAN IP below.
echo ======================================================================

:: Find Python executable path reliably
set "PY_CMD=python"
where python >nul 2>&1
if %ERRORLEVEL% NEQ 0 (
    if exist "C:\Users\My\AppData\Local\Programs\Python\Python314\python.exe" (
        set "PY_CMD=C:\Users\My\AppData\Local\Programs\Python\Python314\python.exe"
    ) else if exist "C:\Users\My\AppData\Local\Programs\Python\Python313\python.exe" (
        set "PY_CMD=C:\Users\My\AppData\Local\Programs\Python\Python313\python.exe"
    ) else if exist "C:\Python314\python.exe" (
        set "PY_CMD=C:\Python314\python.exe"
    ) else if exist "C:\Python313\python.exe" (
        set "PY_CMD=C:\Python313\python.exe"
    )
)

:: Automatically launch default browser in background after 3 seconds
start "" cmd /c "timeout /t 3 /nobreak >nul & start http://localhost:8000"

"%PY_CMD%" main.py

if %ERRORLEVEL% NEQ 0 (
    echo.
    echo ======================================================================
    echo [ERROR] The Exam Portal server stopped with an error (Code: %ERRORLEVEL%).
    echo Please make sure PostgreSQL is running on port 5432 and Python is in PATH.
    echo ======================================================================
)
pause
