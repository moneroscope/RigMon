@echo off
REM Verify everything the bot depends on, without starting it.
REM
REM Checks config, the sensor library and a real temperature reading, which
REM mining processes are running, the proxy and node APIs, and the Telegram
REM token. Sends no messages, so it is safe to run while the bot is polling.
REM
REM Prepares .venv first if needed (setup_venv.bat), exactly as runTgBot.bat
REM does. Pass --offline to skip every network call.

TITLE RigMon Self-Check
cd /d "%~dp0"

call "%~dp0setup_venv.bat"
if errorlevel 1 goto :setup_failed

set "PYTHON=.venv\Scripts\python.exe"
set "RIGMON_HOME=%~dp0"

"%PYTHON%" -m rigmon.selfcheck %*
echo.
echo For sensor problems specifically, run:  %PYTHON% -m rigmon.diagnose
echo.
pause
exit /b 0

:setup_failed
echo.
echo The self-check cannot run until the problem above is fixed.
pause
exit /b 1
