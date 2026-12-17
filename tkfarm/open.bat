@echo off
call "%~dp0tk.bat" list
set /p NAME=Profile name to OPEN (e.g. US-001): 
call "%~dp0tk.bat" open %NAME%
pause
