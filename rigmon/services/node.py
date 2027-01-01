"""Starting and stopping monerod and p2pool as one unit, through a script.

For a launch script that supervises both programs: it starts monerod, waits
for the sync, starts p2pool, and shuts both down in order when either exits or
when a stop file appears. Handling the two separately fights such a script.
Killing p2pool makes it stop monerod, and starting it again while one of them
still runs is refused, so a "restart" would leave both down.

monerod is never killed here, because that can corrupt the blockchain
database. If it does not stop in time, the caller must give up.

Both functions block. They return "" on success, or a sentence saying what
went wrong.
"""

from __future__ import annotations

import logging
import subprocess
import tempfile
import time
from pathlib import Path

from rigmon.services import processes
from rigmon.settings import NodeScript

logger = logging.getLogger(__name__)

PROGRAMS = ("monerod", "p2pool")

# The script allows p2pool 30 s, the stop request about a minute and monerod
# 300 s to flush its database. Wait a little longer than all of that.
STOP_TIMEOUT_SECS = 420
START_TIMEOUT_SECS = 90
# Seen running once is not enough: a locked database ends monerod right away.
SETTLE_SECS = 5
POLL_SECS = 1
ERROR_FILENAME = "rigmon_node_error.txt"


def running() -> list[str]:
    """Which of the two are running."""
    found = processes.running_images([f"{name}.exe" for name in PROGRAMS])
    return [name for name in PROGRAMS if found[f"{name}.exe"]]


def stop(script: NodeScript) -> str:
    """Ask the script to shut both programs down, and wait until they have."""
    if not running():
        return ""

    logger.info("[node] requesting a clean stop through %s", script.stop_file)
    try:
        script.stop_file.touch()
    except OSError as exc:
        logger.error("[node] could not create %s: %s", script.stop_file, exc)
        return f"Could not create the stop file {script.stop_file}."

    deadline = time.monotonic() + STOP_TIMEOUT_SECS
    while time.monotonic() < deadline:
        # The script removes the file as its last step. Waiting for that too
        # keeps the old script from overlapping with a new one.
        if not running() and not script.stop_file.exists():
            logger.info("[node] monerod and p2pool stopped cleanly")
            return ""
        time.sleep(POLL_SECS)

    # Left behind, the request would stop the node at some later moment.
    script.stop_file.unlink(missing_ok=True)
    left = running()
    if not left:
        return ""
    logger.error("[node] still running after %d s: %s", STOP_TIMEOUT_SECS, left)
    return (
        f"{' and '.join(left)} did not stop within {STOP_TIMEOUT_SECS // 60} minutes "
        f"and was not killed, to protect the blockchain. It may still be shutting "
        f"down, or it was not started by the launch script, or the script does "
        f"not watch {script.stop_file}."
    )


def _quote(path: Path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def _command(script: NodeScript, error_file: Path) -> list[str]:
    """Load the config, pass it to the script, and exit when the script ends.

    The window must not stay open. The script's own watchdog and its
    window-close handler act on whichever node is running at that moment, so
    closing a leftover window would take down a newer one. An error is written
    to a file instead, where it can be reported.
    """
    code = (
        f"try {{ $c = Import-PowerShellDataFile -LiteralPath {_quote(script.config)}; "
        f"& {_quote(script.script)} @c }} "
        f"catch {{ $_.Exception.Message | Set-Content -LiteralPath {_quote(error_file)} "
        f"-Encoding UTF8; exit 1 }}"
    )
    return ["powershell.exe", "-NoProfile", "-Command", code]


def _read_error(error_file: Path) -> str:
    try:
        return error_file.read_text(encoding="utf-8-sig").strip()[:400]
    except OSError:
        return ""


def start(script: NodeScript) -> str:
    """Run the script and wait until monerod is up. p2pool follows by itself."""
    already = running()
    if already:
        verb = "are" if len(already) > 1 else "is"
        return f"{' and '.join(already)} {verb} already running."
    for path in (script.script, script.config):
        if not path.is_file():
            return f"{path} does not exist. Check the [p2pool] section."

    error_file = Path(tempfile.gettempdir()) / ERROR_FILENAME
    try:
        error_file.unlink(missing_ok=True)
        launched = subprocess.Popen(
            _command(script, error_file),
            cwd=str(script.script.parent),
            env=processes.powershell_env(),
            creationflags=processes.NEW_CONSOLE,
        )
    except OSError as exc:
        logger.error("[node] could not launch %s: %s", script.script, exc)
        return "PowerShell could not be started."

    deadline = time.monotonic() + START_TIMEOUT_SECS
    while time.monotonic() < deadline:
        if "monerod" in running():
            time.sleep(SETTLE_SECS)
            if "monerod" in running():
                logger.info("[node] monerod is running")
                return ""
        if launched.poll() is not None:
            reason = _read_error(error_file) or "the script ended without an error message"
            logger.error("[node] launch script failed: %s", reason)
            return f"The launch script ended: {reason}"
        time.sleep(POLL_SECS)
    logger.error("[node] monerod not seen after %d s", START_TIMEOUT_SECS)
    return f"monerod was not running after {START_TIMEOUT_SECS} seconds."
