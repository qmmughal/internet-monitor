@echo off
rem Double-click to start Internet Monitor and open the dashboard.
rem Optional argument: pass a section name, e.g. `start.bat reports`.
setlocal
cd /d "%~dp0"
set "URL=http://127.0.0.1:8765"
set "OPEN_URL=%URL%"
if not "%~1"=="" set "OPEN_URL=%URL%/#%~1"

set "PY=%~dp0.venv\Scripts\python.exe"
set "EXE=%~dp0.venv\Scripts\internet-monitor.exe"

if not exist "%PY%" if not exist "%EXE%" (
    echo Internet Monitor is not installed in .venv.
    echo Run:  python -m venv .venv  ^&^&  .venv\Scripts\pip install -e .
    pause
    exit /b 1
)

rem Already running (via python -m, internet-monitor.exe, or background service)? Just open the dashboard.
curl -fsS -o nul "%URL%/api/v1/health" 2>nul && (
    start "" "%OPEN_URL%"
    exit /b 0
)
curl -fsS -o nul "%URL%/api/v1/status" 2>nul && (
    start "" "%OPEN_URL%"
    exit /b 0
)

rem Start from the local checkout when Python is present, otherwise fall back to the script entry point.
if exist "%PY%" (
    start "Internet Monitor" /min "%PY%" -m internet_monitor serve
) else (
    start "Internet Monitor" /min "%EXE%" serve
)

rem Wait up to ~20 s for the server to answer, then open the browser.
for /L %%i in (1,1,20) do (
    curl -fsS -o nul "%URL%/api/v1/health" 2>nul && goto :open
    curl -fsS -o nul "%URL%/api/v1/status" 2>nul && goto :open
    ping -n 2 127.0.0.1 >nul
)
echo The server did not respond. Check the "Internet Monitor" window for errors.
pause
exit /b 1

:open
start "" "%OPEN_URL%"
exit /b 0
