@echo off
rem Double-click to stop Internet Monitor.
setlocal
set "STOPPED="

rem Try graceful close first so SQLite WAL flushes cleanly.
tasklist /FI "WINDOWTITLE eq Internet Monitor*" 2>nul | findstr /I "python internet-monitor" >nul && (
    taskkill /FI "WINDOWTITLE eq Internet Monitor*" >nul 2>&1
    set "STOPPED=1"
    ping -n 2 127.0.0.1 >nul
)
tasklist /FI "IMAGENAME eq internet-monitor.exe" 2>nul | find /I "internet-monitor.exe" >nul && (
    taskkill /IM internet-monitor.exe /T >nul 2>&1
    set "STOPPED=1"
    ping -n 2 127.0.0.1 >nul
)

rem Force-stop any remaining `internet-monitor serve` or `python -m internet_monitor serve` processes.
powershell -NoProfile -Command "$procs = Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^(internet-monitor|pythonw?)(\.exe)?$' -and $_.CommandLine -match 'internet[_-]monitor.*\bserve\b' }; if ($procs) { $procs | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; exit 0 } else { exit 1 }" >nul 2>&1
if not errorlevel 1 set "STOPPED=1"

if defined STOPPED (
    echo Internet Monitor stopped.
) else (
    echo Internet Monitor is not running.
)
ping -n 3 127.0.0.1 >nul
