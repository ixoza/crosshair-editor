@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
    python main.py
) else (
    py -3 main.py
)
if errorlevel 1 (
    echo.
    echo Crosshair Studio could not start.
    echo Confirm Python 3.10+ with Tcl/Tk is installed.
    pause
)
endlocal
