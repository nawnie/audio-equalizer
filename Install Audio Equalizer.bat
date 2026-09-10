@echo off
setlocal
cd /d "%~dp0"
title Audio Equalizer installer
echo Audio Equalizer installer
where py >nul 2>&1
if errorlevel 1 ( echo Python 3.13 is required: https://www.python.org/downloads/windows/ & pause & exit /b 1 )
if not exist ".venv\Scripts\python.exe" (
  echo Creating a private Python environment...
  py -3.13 -m venv .venv
  if errorlevel 1 exit /b 1
)
echo Installing locked audio dependencies...
.venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 exit /b 1
echo Starting Audio Equalizer...
start "Audio Equalizer" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0main.py"
echo Ready. You can close this window.
timeout /t 3 >nul
