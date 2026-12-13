@echo off
setlocal
cd /d "%~dp0"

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
if /i "%MODE%"=="cli" (
    echo Starting Nifty v4 3-minute CLI watcher...
    %PY_CMD% engine\nifty_watch.py %2 %3 %4 %5 %6 %7 %8 %9
    goto :done
)
if /i "%MODE%"=="once" (
    %PY_CMD% engine\nifty_watch.py --once %2 %3 %4 %5 %6 %7 %8 %9
    goto :done
)
if /i "%MODE%"=="app" (
    echo Starting NiftyBot v4 standalone Desktop App window at http://127.0.0.1:8765 ...
    %PY_CMD% engine\nifty_watch.py --app %2 %3 %4 %5 %6 %7 %8 %9
    goto :done
)
if /i "%MODE%"=="demo" (
    echo Starting NiftyBot v4 in offline Demo mode at http://127.0.0.1:8765 ...
    %PY_CMD% engine\nifty_watch.py --app --demo %2 %3 %4 %5 %6 %7 %8 %9
    goto :done
)

echo Starting NiftyBot v4 local Web App + 3-minute watcher at http://127.0.0.1:8765 ...
%PY_CMD% engine\nifty_watch.py --gui %*

:done
if errorlevel 1 pause
endlocal
