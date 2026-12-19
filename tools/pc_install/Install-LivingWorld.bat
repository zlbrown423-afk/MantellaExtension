@echo off
rem One-step Living World install. Run from the extracted MantellaExtension download
rem (this file is in tools\pc_install). Close Skyrim VR and the Mantella server first.
rem Extra options are passed on, e.g.:  Install-LivingWorld.bat --plan
setlocal
set "PY=D:\ModdingTools\MantellaForks\venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
set PYTHONUTF8=1
"%PY%" "%~dp0install.py" --auto %*
echo.
pause
