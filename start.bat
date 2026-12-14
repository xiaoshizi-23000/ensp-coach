@echo off
cd /d "%~dp0"
call "%~dp0_find_python.bat"
if not defined PY pause
if not defined PY exit /b 1
%PY% doctor.py
rem The web settings page can fix missing installation paths after a failed check.
%PY% app.py
pause
