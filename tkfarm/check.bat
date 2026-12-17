@echo off
call "%~dp0tk.bat" list
set /p NAME=Profile name to CHECK (e.g. US-001): 
call "%~dp0tk.bat" check %NAME%
pause
