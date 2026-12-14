@echo off
setlocal enabledelayedexpansion
rem Dump the decrypted image of the running client.
rem Run elevated: right-click -> "Run as administrator", or from an admin terminal.
rem Everything is written to run.log in the work directory so the result can be
rem read after the window closes.

set "HERE=%~dp0"
set "WORK=%HERE%..\.pytest_tmp\dump-silver"
set "EXE=%HERE%..\native\inject\build\bin\aurainject.exe"
set "LOG=%WORK%\run.log"

net session >nul 2>&1
if errorlevel 1 (
  echo [x] not elevated - right-click this file and choose "Run as administrator"
  pause
  exit /b 2
)
if not exist "%EXE%" (
  echo [x] loader missing: %EXE%
  echo     build it with: powershell -File native\inject\build.ps1
  pause
  exit /b 2
)
if not exist "%WORK%" mkdir "%WORK%"

> "%LOG%" echo ==== %DATE% %TIME% ====
>>"%LOG%" 2>&1 (
  echo [i] identity
  whoami
  whoami /groups | findstr /i "S-1-16-12288 S-1-16-8192 Mandatory"
  echo.
  echo [i] guard
  "%EXE%" guard
  echo.
  echo [i] access probe
  "%EXE%" probe --name SilverPalaceClient-Win64-Shipping
  echo.
  echo [i] dump
  "%EXE%" dump --name SilverPalaceClient-Win64-Shipping --workdir "%WORK%" --timeout 180
  echo dump_exit=!ERRORLEVEL!
  echo.
  echo [i] artefacts
  dir /b "%WORK%"
)

type "%LOG%"
echo.
echo log: %LOG%
pause
