"""External heartbeat: telling healthchecks.io (or similar) that all is well.

The bot cannot report its own death. If the PC loses power, Windows hangs,
the internet drops or the bot crashes, silence looks exactly like "all good".
A heartbeat fixes that: the bot pings an outside service on a schedule, and
the service alerts you when the pings stop.

Three signals, using healthchecks.io's URL scheme (``<url>``, ``<url>/fail``,
``<url>/start``), which Uptime Kuma push URLs also accept as plain GET/POSTs:

* **start** when the bot starts, so the service shows restarts.
* **success** every interval while things are fine.
* **fail** when mining is broken although the bot itself is running:
  xmrig-proxy unreachable, or nothing mining. Sent only after
  ``FAIL_AFTER_CHECKS`` bad checks in a row, so one dropped request does not
  page you; never during an update or restart the bot itself is doing.

Each ping carries a one-line status (rigs mining, rigs down, hashrate), which
healthchecks.io shows in its log. Never a wallet, IP address or token.

Pure, like the other state machines: the job in ``bot/handlers/heartbeat.py``
does the I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

SUCCESS = ""
FAIL = "/fail"
START = "/start"

FAIL_AFTER_CHECKS = 2


def signal_url(base: str, signal: str) -> str:
    """The address to ping for a signal."""
    return base.rstrip("/") + signal


def mask(url: str) -> str:
    """A loggable form of a heartbeat URL: host and the last four characters.

    The full URL is a secret, since anyone holding it can send fake pings.
    """
    parts = urlsplit(url)
    tail = url.rstrip("/")[-4:]
    return f"{parts.scheme}://{parts.netloc}/…{tail}"


@dataclass
class HeartbeatState:
    """Runtime only: a restart begins again with a start signal anyway."""

    bad_checks: int = 0
    last_ok_at: float | None = None
    last_signal: str | None = None
    last_message: str = ""
    last_error: str = ""
    failures_in_a_row: int = 0


@dataclass(frozen=True, slots=True)
class Decision:
    signal: str
    message: str


def evaluate(
    state: HeartbeatState,
    *,
    reachable: bool,
    up: int,
    down: int,
    hashrate_khs: float,
    in_maintenance: bool,
    report_mining: bool,
    fail_after: int = FAIL_AFTER_CHECKS,
) -> Decision:
    """Decide what to send this interval."""
    if not report_mining:
        return Decision(SUCCESS, "RigMon is running")

    problem = None
    if not reachable:
        problem = "xmrig-proxy is not answering"
    elif up == 0:
        problem = "nothing is mining"

    if problem is None:
        state.bad_checks = 0
        rigs = f"{up} rig{'s' if up != 1 else ''} mining"
        text = f"{rigs} · {down} down"
        if hashrate_khs > 0:
            text += f" · {hashrate_khs:.2f} kH/s"
        return Decision(SUCCESS, text)

    if in_maintenance:
        # An update or restart the bot itself started: expected, not a fault.
        state.bad_checks = 0
        return Decision(SUCCESS, f"maintenance in progress: {problem}")

    state.bad_checks += 1
    if state.bad_checks >= fail_after:
        return Decision(FAIL, problem)
    return Decision(SUCCESS, f"{problem} (check {state.bad_checks} of {fail_after})")
