@echo off
REM RigMon launcher.
REM
REM   - Prepares .venv itself (setup_venv.bat): created on first run, rebuilt
REM     if it was copied from another PC, and updated when requirements.txt
REM     changes after unzipping a new release. No manual pip steps.
REM   - Runs the package (python -m rigmon).
REM   - Keeps the window open on failure so you can read the error.
REM
REM Temperature readings need LibreHardwareMonitor in sensors\ and PawnIO
REM installed. Run sensors\LibreHardwareMonitor.exe once as administrator and
REM accept the prompt. Verify with check.bat.
REM
REM Run this elevated: power commands and sensor reads both need it.

TITLE RigMon Bot
cd /d "%~dp0"

call "%~dp0setup_venv.bat"
if errorlevel 1 goto :setup_failed

set "PYTHON=.venv\Scripts\python.exe"

REM RIGMON_HOME tells the bot where the config files live. Defaults to this folder.
set "RIGMON_HOME=%~dp0"

"%PYTHON%" -m rigmon
set EXITCODE=%ERRORLEVEL%

if %EXITCODE% NEQ 0 (
    echo.
    echo RigMon exited with code %EXITCODE%. See bot_log.log for details.
    echo Run check.bat to verify configuration and dependencies.
    pause
)
exit /b %EXITCODE%

:setup_failed
echo.
echo RigMon cannot start until the problem above is fixed.
pause
exit /b 1
