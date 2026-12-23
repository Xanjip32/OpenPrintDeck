@echo off
rem Start OpenPrintDeck in the background. It keeps running (and restarts itself) after this window closes.
rem Logs: dashboard.log. To stop it: stop.bat
cd /d "%~dp0"
call "%~dp0stop.bat" quiet
wscript.exe "%~dp0run-hidden.vbs" --open-setup
echo OpenPrintDeck is running in the background. You can close this window.
timeout /t 5 >nul
