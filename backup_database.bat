@echo off
title SmartExam PostgreSQL Database Backup
cd /d "%~dp0"

set BACKUP_DIR=%~dp0backups
if not exist "%BACKUP_DIR%" mkdir "%BACKUP_DIR%"

for /f "tokens=2 delims==" %%I in ('wmic os get localdatetime /value') do set dt=%%I
set YYYY=%dt:~0,4%
set MM=%dt:~4,2%
set DD=%dt:~6,2%
set HH=%dt:~8,2%
set Min=%dt:~10,2%

set BACKUP_FILE=%BACKUP_DIR%\smartexam_db_%YYYY%_%MM%_%DD%_%HH%%Min%.dump

echo ======================================================================
echo SmartExam Automated Database Backup
echo Backing up PostgreSQL 'smartexam_db' to:
echo %BACKUP_FILE%
echo ======================================================================

set PGPASSWORD=abreham@12
"C:\Program Files\PostgreSQL\18\bin\pg_dump.exe" -U postgres -h localhost -p 5432 -d smartexam_db -F c -b -v -f "%BACKUP_FILE%"

if %ERRORLEVEL% equ 0 (
    echo.
    echo Backup completed successfully!
) else (
    echo.
    echo Backup encountered an error. Code: %ERRORLEVEL%
)

pause
