@echo off
rem Double-click to run PMTemp on this PC (simulator / CSV replay) and open it in the browser.
rem Close this window to stop it.
cd /d "%~dp0"
set PMTEMP_PORT=8765
set PMTEMP_DATA=%~dp0data
title PMTemp simulator - http://localhost:8765
start "" cmd /c "timeout /t 2 /nobreak >nul & start http://localhost:8765"
python -m pmtemp
if errorlevel 1 (
  echo.
  echo PMTemp stopped with an error. Is Python 3 installed?
  pause
)
