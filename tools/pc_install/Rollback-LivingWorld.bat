@echo off
rem Undo the newest Living World install. Add --restore-db to also put the world databases back
rem (loses any play since the install). Close Skyrim VR and the Mantella server first.
setlocal
set "PY=D:\ModdingTools\MantellaForks\venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
set PYTHONUTF8=1
"%PY%" "%~dp0rollback.py" --latest %*
echo.
pause
