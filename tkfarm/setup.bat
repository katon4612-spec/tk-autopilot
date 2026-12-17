@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
title TK Farm setup
echo ============================================
echo   TK Farm first-time setup (about 5-10 min)
echo   Do not close this window.
echo ============================================
echo.
echo [1/4] Looking for Python ...
call :findpy
if defined PY goto havepy
echo       Not found. Installing Python 3.12 ...
winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements
call :findpy
if defined PY goto havepy
echo [ERROR] Could not install Python automatically.
echo         Install Python 3.12 from https://www.python.org/downloads/ then run again.
goto err
:havepy
echo       Using %PY%
echo [2/4] Installing packages ...
if not exist .venv\Scripts\python.exe %PY% -m venv .venv
if not exist .venv\Scripts\python.exe goto err
.venv\Scripts\python.exe -m pip install -q -U pip
.venv\Scripts\python.exe -m pip install -U "camoufox[geoip]" python-socks playwright
if errorlevel 1 goto err
echo [3/4] Downloading browser engine ...
.venv\Scripts\python.exe -m camoufox fetch
if errorlevel 1 goto err
echo [4/4] Creating desktop shortcut ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$d=[Environment]::GetFolderPath('Desktop');$s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'TK Farm.lnk'));$s.TargetPath='%~dp0start.bat';$s.WorkingDirectory='%~dp0';$s.IconLocation='%~dp0tkfarm.ico';$s.WindowStyle=7;$s.Description='TK Farm';$s.Save()"
echo ok> .ready
echo.
echo [DONE] Setup finished.
exit /b 0

:findpy
set PY=
py -3 --version >nul 2>nul
if not errorlevel 1 set PY=py -3
if defined PY goto :eof
python --version >nul 2>nul
if not errorlevel 1 set PY=python
if defined PY goto :eof
if exist "%LocalAppData%\Programs\Python\Python312\python.exe" set PY="%LocalAppData%\Programs\Python\Python312\python.exe"
goto :eof

:err
echo.
echo [ERROR] Setup failed. Copy the messages above and send them to Claude.
pause
exit /b 1
