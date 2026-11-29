@echo off
rem Double-click to stop Internet Monitor.
tasklist /FI "IMAGENAME eq internet-monitor.exe" 2>nul | find /I "internet-monitor.exe" >nul
if errorlevel 1 (
    echo Internet Monitor is not running.
) else (
    taskkill /IM internet-monitor.exe /T /F >nul
    echo Internet Monitor stopped.
)
ping -n 3 127.0.0.1 >nul
