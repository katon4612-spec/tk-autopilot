@echo off
cd /d "%~dp0"
if not exist .ready goto setup
if not exist .venv\Scripts\pythonw.exe goto setup
goto run
:setup
call "%~dp0setup.bat"
if errorlevel 1 exit /b 1
:run
set PYTHONUTF8=1
start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0panel.py"
exit /b 0
