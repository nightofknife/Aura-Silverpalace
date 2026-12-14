@echo off
setlocal
rem One-click Silver Palace SimulateClickTab hook launcher. UAC is requested when needed.
set "PS1=%~dp0tools\hook_silver_tab.ps1"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%PS1%" %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo.
    echo Hook launcher exited with code %RC%.
    pause
)
exit /b %RC%
