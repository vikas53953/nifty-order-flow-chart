@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0..\.."

set "PID_FILE=%CD%\desk\data\desk.pid"
if exist "%PID_FILE%" (
    set "DESK_PID="
    set /p DESK_PID=<"%PID_FILE%"
    if not "!DESK_PID!"=="" (
        echo Stopping Vikas AI Trading Desk daemon [PID !DESK_PID!] and child MCP processes...
        taskkill /PID !DESK_PID! /T /F >nul 2>nul
    )
    del /q "%PID_FILE%" >nul 2>nul
    echo Vikas AI Trading Desk stopped cleanly.
) else (
    echo No PID file found at %PID_FILE%. Stopping any stray desk.backend.main processes...
    powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*desk.backend.main*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    echo Done.
)
endlocal
