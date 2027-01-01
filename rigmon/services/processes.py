"""Starting and stopping mining software, and power control.

Every call here blocks, so handlers must wrap them in ``asyncio.to_thread``.

Changes from ``process_helper.py``:

* ``os.system(f"taskkill /f /im {name}")`` became ``subprocess.run`` with an
  argument list. Not exploitable as it stood, since the names came from a fixed
  set, but one refactor away from command injection.
* ``subprocess.Popen([...], shell=True)`` mixed a list argument with the shell,
  which is undefined on Windows and broke on paths containing spaces.
* ``-ExecutionPolicy Bypass`` is gone. Set the machine policy once, or sign the
  script; bypassing per-invocation means anyone who can write the INI runs code
  as administrator.
* ``kill_program`` returned None when the process was not running. Callers
  tested ``is not False``, so it worked by accident. It returns a real bool now.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

import psutil

logger = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"

# Suppress the console window that would otherwise flash on each call.
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0
NEW_CONSOLE = subprocess.CREATE_NEW_CONSOLE if IS_WINDOWS else 0


def is_elevated() -> bool | None:
    """Whether this process has administrator rights.

    Returns None where the question does not apply. Reading CPU temperature
    needs elevation: the monitoring library opens without it, but the WinRing0
    driver never attaches and every CPU sensor then reports null.
    """
    if not IS_WINDOWS:
        return None
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception as exc:
        logger.debug("Could not determine elevation: %s", exc)
        return None


def running_images(image_names) -> dict[str, bool]:
    """Which of these executables are running, from one pass over the process list.

    /proc, /health and auto-restart each ask about four programs. Checking
    them one at a time walked every process on the machine four times.
    Matching is case-insensitive; the result is keyed by the names as given.
    """
    names = list(image_names)
    wanted = {name.lower() for name in names}
    found: set[str] = set()
    for process in psutil.process_iter(attrs=["name"]):
        try:
            name = (process.info.get("name") or "").lower()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if name in wanted:
            found.add(name)
            if found == wanted:
                break
    return {name: name.lower() in found for name in names}


def is_process_running(image_name: str) -> bool:
    """True if a process with this executable name is running."""
    return running_images([image_name])[image_name]


def kill_program(image_name: str, *, timeout: int = 30) -> bool:
    """Terminate a process by executable name.

    Returns True if the process is gone afterwards, including the case where
    it was never running.
    """
    if not image_name:
        return False
    if not is_process_running(image_name):
        logger.info("[kill_program] %s is not running", image_name)
        return True

    try:
        result = subprocess.run(
            ["taskkill", "/f", "/im", image_name],
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.error("[kill_program] %s failed: %s", image_name, exc)
        return False

    if result.returncode != 0:
        logger.error(
            "[kill_program] taskkill %s returned %d: %s",
            image_name,
            result.returncode,
            result.stderr.strip(),
        )
        return False

    logger.info("[kill_program] terminated %s", image_name)
    return True


def start_program(executable: Path) -> bool:
    """Launch an executable in its own console window.

    No-ops with a warning if it is already running, matching the old
    behaviour, which relied on that to avoid double-starting miners.
    """
    if is_process_running(executable.name):
        logger.warning("[start_program] %s is already running", executable.name)
        return False
    if not executable.is_file():
        logger.error("[start_program] not found: %s", executable)
        return False

    try:
        subprocess.Popen(
            [str(executable)],
            cwd=str(executable.parent),
            creationflags=NEW_CONSOLE,
        )
    except OSError as exc:
        logger.error("[start_program] %s failed: %s", executable, exc)
        return False

    logger.info("[start_program] launched %s", executable)
    return True


def powershell_env() -> dict[str, str]:
    """The environment to start Windows PowerShell with.

    When the bot itself was started from PowerShell 7, PSModulePath lists that
    version's modules first. Windows PowerShell cannot load them, and basic
    commands such as Import-PowerShellDataFile are then missing. Without the
    variable it uses its own modules.
    """
    return {name: value for name, value in os.environ.items() if name.lower() != "psmodulepath"}


def run_powershell_script(script: Path) -> bool:
    """Run a PowerShell script in a new console window.

    The window is left open (``-NoExit``) so p2pool and monerod output stays
    visible, matching the previous behaviour.
    """
    if not script.is_file():
        logger.error("[run_powershell_script] not found: %s", script)
        return False

    try:
        subprocess.Popen(
            ["powershell.exe", "-NoExit", "-File", str(script)],
            cwd=str(script.parent),
            env=powershell_env(),
            creationflags=NEW_CONSOLE,
        )
    except OSError as exc:
        logger.error("[run_powershell_script] %s failed: %s", script, exc)
        return False

    logger.info("[run_powershell_script] launched %s", script)
    return True


def _power_command(flag: str, delay_secs: int) -> bool:
    try:
        subprocess.run(
            ["shutdown", flag, "-f", "-t", str(delay_secs)],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=_NO_WINDOW,
        )
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        logger.error("[power] shutdown %s failed: %s", flag, exc)
        return False


def restart_computer(delay_secs: int = 0) -> bool:
    """Restart the machine. Requires an elevated process."""
    logger.warning("Restarting the rig in %d seconds", delay_secs)
    return _power_command("-r", delay_secs)


def shutdown_computer(delay_secs: int = 0) -> bool:
    """Power off the machine. Requires an elevated process."""
    logger.warning("Shutting down the rig in %d seconds", delay_secs)
    return _power_command("-s", delay_secs)


def cancel_shutdown() -> bool:
    """Abort a pending shutdown or restart."""
    try:
        subprocess.run(
            ["shutdown", "-a"],
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=_NO_WINDOW,
        )
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        logger.error("[power] cancel failed: %s", exc)
        return False


# --- Convenience wrappers, kept from the original module --------------------
# start_p2pool and start_monerod are unused by the bot today; they are retained
# because the launch script may not always be the way you start these.

def kill_p2pool() -> bool:
    return kill_program("p2pool.exe")


def kill_monerod() -> bool:
    return kill_program("monerod.exe")


def kill_xmrig() -> bool:
    return kill_program("xmrig.exe")


def kill_xmrig_proxy() -> bool:
    return kill_program("xmrig-proxy.exe")
