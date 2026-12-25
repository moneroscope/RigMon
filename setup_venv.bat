@echo off
REM Prepares .venv for RigMon. Called by runTgBot.bat and check.bat; you can
REM also run it on its own.
REM
REM   - No .venv yet: creates it with Python 3.10 or newer and installs
REM     requirements.txt.
REM   - .venv copied from another PC, or Python reinstalled, so it no longer
REM     runs: moves it aside to .venv.broken and builds a fresh one.
REM   - requirements.txt changed since the last install, as after unzipping a
REM     new release: installs the new requirements.
REM   - Otherwise does nothing, so a normal start costs a second, not a pip run.
REM
REM Exit code 0 means .venv\Scripts\python.exe is ready; 1 means it is not,
REM and the reason has been printed.

setlocal
cd /d "%~dp0"

set "VENV_PY=.venv\Scripts\python.exe"
set "MARKER=.venv\rigmon-installed-requirements.txt"

if not exist "%VENV_PY%" goto :create

"%VENV_PY%" -c "import sys" >nul 2>&1
if not errorlevel 1 goto :sync

echo [SETUP] .venv exists but does not run. This happens when it was copied
echo         from another PC or Python was reinstalled. Rebuilding it; the old
echo         one is kept as .venv.broken.
if exist ".venv.broken" rmdir /s /q ".venv.broken"
move ".venv" ".venv.broken" >nul
if errorlevel 1 goto :cannot_move

:create
call :find_python
if not defined BASE_PY goto :no_python
echo [SETUP] Creating .venv with: %BASE_PY%
%BASE_PY% -m venv .venv
if errorlevel 1 goto :venv_failed

:sync
if not exist "%MARKER%" goto :install
fc /b "requirements.txt" "%MARKER%" >nul 2>&1
if not errorlevel 1 goto :ready

:install
echo [SETUP] Installing requirements. Needed on first run and whenever
echo         requirements.txt changes; it can take a minute.
"%VENV_PY%" -m pip install --disable-pip-version-check --quiet -r requirements.txt
if errorlevel 1 goto :install_failed
copy /y "requirements.txt" "%MARKER%" >nul
echo [SETUP] Done.

:ready
endlocal
exit /b 0


:install_failed
REM With an earlier install in place the bot can usually still start on the
REM versions it has, and the install is retried on the next start.
if exist "%MARKER%" (
    echo [WARN] Installing the new requirements failed. Starting with the
    echo        versions already installed; this is retried on the next start.
    endlocal
    exit /b 0
)
echo [ERROR] Installing requirements failed. Check the internet connection
echo         and the messages above, then run this again.
endlocal
exit /b 1

:no_python
echo [ERROR] Python 3.10 or newer was not found.
echo         Install it from https://www.python.org/downloads/ and tick
echo         "Add python.exe to PATH" during setup, then run this again.
endlocal
exit /b 1

:venv_failed
echo [ERROR] Could not create .venv. See the messages above.
endlocal
exit /b 1

:cannot_move
echo [ERROR] Could not move the broken .venv aside. Close anything using it,
echo         such as another RigMon window, and run this again.
endlocal
exit /b 1


:find_python
REM The py launcher first: it finds a real install even when "python" on the
REM PATH is only the Microsoft Store placeholder, which prints an advert and
REM fails.
set "BASE_PY="
where py >nul 2>&1
if errorlevel 1 goto :try_python
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 goto :try_python
set "BASE_PY=py -3"
goto :eof

:try_python
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 goto :eof
set "BASE_PY=python"
goto :eof
