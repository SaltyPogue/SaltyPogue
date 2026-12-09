@echo off
setlocal
title Deep Sky Dwarf - one-time setup
cd /d "%~dp0"

echo ==========================================================
echo    Deep Sky Dwarf - one-time setup
echo    This builds "Deep Sky Dwarf.exe" and puts a shortcut
echo    on your Desktop. It takes about 2-5 minutes.
echo ==========================================================
echo.

set "PY="
py -3.12 --version >nul 2>&1 && set "PY=py -3.12"
if not defined PY py -3 --version >nul 2>&1 && set "PY=py -3"
if not defined PY python --version >nul 2>&1 && set "PY=python"
if not defined PY goto :nopython

echo Found Python:
%PY% --version
echo.

echo [1/3] Installing the parts the viewer needs...
%PY% -m pip install --disable-pip-version-check --upgrade opencv-python pillow numpy pyinstaller
if errorlevel 1 goto :fail
echo.

echo [2/3] Building the app (this is the slow part)...
%PY% -m PyInstaller --noconfirm --clean --onefile --windowed --log-level WARN ^
    --name "Deep Sky Dwarf" --icon app_icon.ico --add-data "app_icon.ico;." --add-data "logo.png;." --add-data "messier.json;." --add-data "deepsky_icon.png;." dwarf_viewer.py
if errorlevel 1 goto :fail
copy /y "dist\Deep Sky Dwarf.exe" "Deep Sky Dwarf.exe" >nul
if errorlevel 1 goto :fail
rmdir /s /q build >nul 2>&1
rmdir /s /q dist >nul 2>&1
del /q "Deep Sky Dwarf.spec" >nul 2>&1
del /q "DWARF Live Viewer.exe" >nul 2>&1
echo.

echo [3/3] Adding a shortcut to your Desktop...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$d=[Environment]::GetFolderPath('Desktop'); Remove-Item (Join-Path $d 'DWARF Live Viewer.lnk') -ErrorAction SilentlyContinue; $s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'Deep Sky Dwarf.lnk')); $s.TargetPath=(Join-Path (Get-Location) 'Deep Sky Dwarf.exe'); $s.WorkingDirectory=(Get-Location).Path; $s.Save()"
echo.
echo ==========================================================
echo    Done!  Double-click "Deep Sky Dwarf" on your Desktop.
echo    The app file is also in this folder. You can copy that
echo    single .exe file to any other Windows PC - it needs
echo    nothing else installed.
echo ==========================================================
echo.
pause
exit /b 0

:nopython
echo Python is not installed on this computer. It is needed only once,
echo to build the app. Trying to install it automatically now...
echo.
winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
if errorlevel 1 (
  echo.
  echo Automatic install did not work.
  echo Please install Python from https://www.python.org/downloads/
  echo IMPORTANT: on the first installer screen, tick "Add python.exe to PATH".
  echo Then double-click BUILD_APP.bat again.
  pause
  exit /b 1
)
echo.
echo Python is installed. Close this window, then double-click
echo BUILD_APP.bat again to finish.
pause
exit /b 0

:fail
echo.
echo Something went wrong (see the messages above).
echo Check your internet connection and run BUILD_APP.bat again.
pause
exit /b 1
