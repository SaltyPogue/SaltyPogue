@echo off
setlocal
title Deep Sky Dwarf - one-time setup
cd /d "%~dp0"

echo ==========================================================
echo    Deep Sky Dwarf - one-time setup
echo    This builds Deep Sky Dwarf (in the App folder) and puts a shortcut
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
rem Built as a normal folder of files (in the "App" folder), not one packed .exe: a packed .exe
rem unpacks itself into Temp at every start, which antivirus programs often interrupt
rem ("Failed to start embedded python interpreter").
taskkill /im "Deep Sky Dwarf.exe" /f >nul 2>&1
%PY% -m PyInstaller --noconfirm --clean --onedir --windowed --log-level WARN ^
    --name "Deep Sky Dwarf" --icon app_icon.ico --add-data "app_icon.ico;." --add-data "logo.png;." --add-data "messier.json;." --add-data "deepsky_icon.png;." dwarf_viewer.py
if errorlevel 1 goto :fail
if exist "App" rmdir /s /q "App"
robocopy "dist\Deep Sky Dwarf" "App" /E /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 goto :fail
if not exist "App\Deep Sky Dwarf.exe" goto :fail
rem the telescope pictures for the frame clock on the live screen (optional, kept next to the program)
if exist "camera_pictures" robocopy "camera_pictures" "App\camera_pictures" /E /NFL /NDL /NJH /NJS /NP >nul
rem a copy of the icon under a new name each build: Windows keeps old icons in its icon
rem cache by file path, so a new name makes the shortcut show the new icon straight away
for %%f in ("App\icon_*.ico") do del /q "%%f" >nul 2>&1
set "ICON=icon_%RANDOM%%RANDOM%.ico"
copy /y "app_icon.ico" "App\%ICON%" >nul
rmdir /s /q build >nul 2>&1
rmdir /s /q dist >nul 2>&1
del /q "Deep Sky Dwarf.spec" >nul 2>&1
del /q "Deep Sky Dwarf.exe" >nul 2>&1
del /q "DWARF Live Viewer.exe" >nul 2>&1
echo.

echo [3/3] Adding a shortcut to your Desktop...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$d=[Environment]::GetFolderPath('Desktop'); Remove-Item (Join-Path $d 'DWARF Live Viewer.lnk') -ErrorAction SilentlyContinue; Remove-Item (Join-Path $d 'Deep Sky Dwarf.lnk') -ErrorAction SilentlyContinue; $s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'Deep Sky Dwarf.lnk')); $s.TargetPath=(Join-Path (Get-Location) 'App\Deep Sky Dwarf.exe'); $s.WorkingDirectory=(Join-Path (Get-Location) 'App'); $s.IconLocation=(Join-Path (Get-Location) 'App\%ICON%') + ',0'; $s.Save()"
rem ask Windows to reload its icon cache (harmless if it isn't there)
ie4uinit.exe -show >nul 2>&1
echo.
echo ==========================================================
echo    Done!  Double-click "Deep Sky Dwarf" on your Desktop.
echo    The program is in the "App" folder here. To use it on
echo    another PC, copy the whole "App" folder, not just the .exe.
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
