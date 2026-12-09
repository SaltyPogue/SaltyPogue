@echo off
rem Runs the viewer straight from the Python file (no .exe). Use this if
rem BUILD_APP.bat fails, or if your antivirus blocks the built .exe.
cd /d "%~dp0"
set "PY="
py -3 --version >nul 2>&1 && set "PY=py -3"
if not defined PY python --version >nul 2>&1 && set "PY=python"
if not defined PY (
  echo Python is not installed. Run BUILD_APP.bat first - it installs it.
  pause
  exit /b 1
)
echo Getting ready...
%PY% -m pip install --disable-pip-version-check --quiet opencv-python pillow numpy
%PY% dwarf_viewer.py
