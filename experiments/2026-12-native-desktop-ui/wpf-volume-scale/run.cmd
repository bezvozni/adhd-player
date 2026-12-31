@echo off
rem The prototype on your own screen: the demo on a loop (run.cmd) or the running player's real volume (run.cmd live).
rem It only reads the player's state (GET /api/volume/state) and changes nothing. Close the small window to quit.
setlocal
cd /d "%~dp0"
if not exist VolumeScale.exe call build.cmd || exit /b 1
if /i "%1"=="live" (start "" VolumeScale.exe --live) else (start "" VolumeScale.exe)
