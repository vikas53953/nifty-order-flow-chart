@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0..\.."

set "PID_FILE=%CD%\desk\data\desk.pid"
if exist "%PID_FILE%" (
    set "DESK_PID="
    set /p DESK_PID=<"%PID_FILE%"
    if not "!DESK_PID!"=="" (
        powershell -NoProfile -Command "$p = Get-CimInstance Win32_Process -Filter ('ProcessId=' + !DESK_PID!) -ErrorAction SilentlyContinue; if ($p -and $p.CommandLine -like '*desk.backend.main*') { exit 0 } else { exit 1 }" >nul 2>nul
        if !errorlevel! equ 0 (
            echo Stopping Vikas AI Trading Desk daemon [PID !DESK_PID!] and child MCP processes...
            taskkill /PID !DESK_PID! /T /F >nul 2>nul
        ) else (
            echo Stale PID file [PID !DESK_PID! is not desk.backend.main]; skipping taskkill.
        )
    )
    del /q "%PID_FILE%" >nul 2>nul
    echo Vikas AI Trading Desk stopped cleanly.
) else (
    echo No PID file found at %PID_FILE%. Stopping any stray desk.backend.main processes for this checkout...
    powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and $_.CommandLine.IndexOf('desk.backend.main', [System.StringComparison]::OrdinalIgnoreCase) -ge 0 -and $_.CommandLine.IndexOf($env:PID_FILE, [System.StringComparison]::OrdinalIgnoreCase) -ge 0 } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    echo Done.
)
endlocal
