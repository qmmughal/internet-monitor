@echo off
rem Double-click to start Internet Monitor and open the dashboard.
setlocal
cd /d "%~dp0"
set "URL=http://127.0.0.1:8765"
set "EXE=%~dp0.venv\Scripts\internet-monitor.exe"

if not exist "%EXE%" (
    echo Internet Monitor is not installed in .venv.
    echo Run:  python -m venv .venv  ^&^&  .venv\Scripts\pip install .
    pause
    exit /b 1
)

rem Already running? Just open the dashboard.
tasklist /FI "IMAGENAME eq internet-monitor.exe" 2>nul | find /I "internet-monitor.exe" >nul
if not errorlevel 1 (
    start "" "%URL%"
    exit /b 0
)

rem Start the server in its own minimized window (close it or run stop.bat to stop).
start "Internet Monitor" /min "%EXE%" serve

rem Wait up to ~20 s for the server to answer, then open the browser.
for /L %%i in (1,1,20) do (
    curl -s -o nul "%URL%/api/v1/status" && goto :open
    ping -n 2 127.0.0.1 >nul
)
echo The server did not respond. Check the "Internet Monitor" window for errors.
pause
exit /b 1

:open
start "" "%URL%"
exit /b 0
