@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0..\.."

set "HOST=127.0.0.1"
set "PORT=8787"
set "PID_FILE=%CD%\desk\data\desk.pid"

set "PY_CMD="
where py >nul 2>nul
if %errorlevel%==0 (
    set "PY_CMD=py -3"
) else (
    where python >nul 2>nul
    if %errorlevel%==0 (
        set "PY_CMD=python"
    )
)

if "%PY_CMD%"=="" (
    echo [ERROR] Python 3.10+ was not found on PATH.
    echo Install Python 3 from https://www.python.org/downloads/ and check "Add Python to PATH".
    pause
    exit /b 1
)

set "MODE=%~1"
set "EXTRA_ARGS=--app --auto-loop"
if /i "%MODE%"=="demo" (
    echo Starting Vikas AI Trading Desk in OFFLINE DEMO mode at http://%HOST%:%PORT% ...
    set "EXTRA_ARGS=--app --demo"
) else (
    echo Starting Vikas AI Trading Desk [READ-ONLY] at http://%HOST%:%PORT% ...
    echo Note: Launches Edge/Chrome --app=http://%HOST%:%PORT% window with browser fallback.
)

%PY_CMD% -m desk.backend.main --host %HOST% --port %PORT% --pid-file "%PID_FILE%" %EXTRA_ARGS% %2 %3 %4 %5

if errorlevel 1 pause
endlocal
