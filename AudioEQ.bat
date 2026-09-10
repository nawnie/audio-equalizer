@echo off
rem ---------------------------------------------------------------------------
rem Launcher for the Audio Equalizer.
rem
rem %~dp0 expands to the folder this .bat lives in, so the whole project can be
rem moved or copied to another machine and the launcher still finds its venv.
rem
rem pythonw.exe rather than python.exe: pythonw has no attached console, so no
rem black command window flashes up behind the app or lingers while it runs.
rem ---------------------------------------------------------------------------

start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0main.py"
