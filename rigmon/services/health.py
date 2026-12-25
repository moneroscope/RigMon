"""Aggregated health check backing the /health command.

Answers the question you actually ask first when something feels wrong: is
everything fine? Each subsystem reports one of three states, and the worst one
becomes the overall verdict.

The checks themselves reuse existing services; nothing here talks to hardware
or the network directly, which keeps the aggregation logic pure and testable.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from enum import IntEnum

from rigmon import constants

logger = logging.getLogger(__name__)


class Status(IntEnum):
    """Severity, ordered worst-last so ``max`` gives the overall verdict.

    IntEnum rather than Enum specifically because a plain Enum is not
    orderable and ``max()`` over the checks raises TypeError.
    """

    OK = 0
    UNKNOWN = 1
    WARNING = 2
    CRITICAL = 3

    @property
    def symbol(self) -> str:
        return {
            Status.OK: constants.GREEN_CIRCLE,
            Status.UNKNOWN: constants.BLACK_CIRCLE,
            Status.WARNING: constants.ORANGE_CIRCLE,
            Status.CRITICAL: constants.RED_CIRCLE,
        }[self]


# Sections group related checks so the report reads as a structure rather than
# a flat list. Order is the order they appear.
SECTION_MINING = "Mining"
SECTION_NODE = "Node"
SECTION_SYSTEM = "System"
SECTION_SECURITY = "Security"

SECTION_ORDER = (SECTION_MINING, SECTION_NODE, SECTION_SYSTEM, SECTION_SECURITY)


@dataclass(frozen=True, slots=True)
class Check:
    """One subsystem's verdict.

    ``informational`` checks are shown but never counted as problems and never
    affect the overall verdict. VRM temperature is one: it is worth seeing, but
    a warm power stage is not a reason for the whole rig to read as unhealthy,
    and boards without the sensor should not look broken.
    """

    name: str
    status: Status
    detail: str
    section: str = SECTION_SYSTEM
    informational: bool = False


@dataclass
class HealthReport:
    checks: list[Check] = field(default_factory=list)

    def add(
        self,
        name: str,
        status: Status,
        detail: str,
        section: str = SECTION_SYSTEM,
        informational: bool = False,
    ) -> None:
        self.checks.append(Check(name, status, detail, section, informational))

    @property
    def counted(self) -> list[Check]:
        """Checks that contribute to the overall verdict."""
        return [check for check in self.checks if not check.informational]

    def by_section(self) -> list[tuple[str, list[Check]]]:
        """Checks grouped into sections, in SECTION_ORDER, skipping empties."""
        grouped: list[tuple[str, list[Check]]] = []
        for section in SECTION_ORDER:
            members = [check for check in self.checks if check.section == section]
            if members:
                grouped.append((section, members))
        # Anything with an unrecognised section still gets shown.
        known = set(SECTION_ORDER)
        leftover = [check for check in self.checks if check.section not in known]
        if leftover:
            grouped.append(("Other", leftover))
        return grouped

    @property
    def overall(self) -> Status:
        counted = self.counted
        if not counted:
            return Status.UNKNOWN
        return max(check.status for check in counted)

    @property
    def summary(self) -> str:
        counts = {status: 0 for status in Status}
        for check in self.counted:
            counts[check.status] += 1
        if self.overall is Status.OK:
            return "All systems normal."
        problems = counts[Status.CRITICAL] + counts[Status.WARNING]
        unknown = counts[Status.UNKNOWN]
        parts = []
        if problems:
            parts.append(f"{problems} problem(s)")
        if unknown:
            parts.append(f"{unknown} unknown")
        return ", ".join(parts) + "." if parts else "All systems normal."


def check_proxy(summary) -> Check:
    """Is xmrig-proxy answering, and is anything connected to it?"""
    if summary is None:
        return Check("xmrig-proxy", Status.CRITICAL, "unreachable", SECTION_MINING)
    if summary.miners_now == 0:
        return Check(
            "xmrig-proxy",
            Status.WARNING,
            "reachable, but no miners connected",
            SECTION_MINING,
        )
    return Check(
        "xmrig-proxy",
        Status.OK,
        f"{summary.miners_now} miner(s), {round(summary.hashrate_1h, 2)} kH/s over 1h",
        SECTION_MINING,
    )


def check_node(info) -> Check:
    """Is monerod up and on the chain tip?

    A desynced node means p2pool is building on a stale chain and the shares
    you submit are worthless, so this is a warning rather than informational.
    """
    if info is None:
        return Check("monerod", Status.CRITICAL, "unreachable", SECTION_NODE)
    if info.synchronized is False:
        return Check(
            "monerod",
            Status.WARNING,
            f"not synchronised (height {info.height})",
            SECTION_NODE,
        )
    if info.synchronized is None:
        return Check("monerod", Status.UNKNOWN, "sync state not reported", SECTION_NODE)
    if info.status and str(info.status).upper() != "OK":
        return Check("monerod", Status.WARNING, f"status {info.status}", SECTION_NODE)
    return Check(
        "monerod", Status.OK, f"synchronised at height {info.height}", SECTION_NODE
    )


def check_processes(statuses: dict[str, bool], configured: set[str]) -> Check:
    """Are the configured mining processes running?"""
    relevant = {name: running for name, running in statuses.items() if name in configured}
    if not relevant:
        return Check("Processes", Status.UNKNOWN, "none configured", SECTION_MINING)
    stopped = sorted(name for name, running in relevant.items() if not running)
    if not stopped:
        return Check(
            "Processes", Status.OK, f"all {len(relevant)} running", SECTION_MINING
        )
    status = Status.CRITICAL if len(stopped) == len(relevant) else Status.WARNING
    return Check(
        "Processes", status, f"stopped: {', '.join(stopped)}", SECTION_MINING
    )


def check_temperature(celsius: float | None, alerts) -> Check:
    """Is the CPU within its configured band?"""
    if celsius is None:
        return Check("CPU temperature", Status.UNKNOWN, "no sensor reading", SECTION_SYSTEM)
    reading = f"{celsius} {constants.CELSIUS}"
    if celsius >= alerts.temp_critical_c:
        return Check("CPU temperature", Status.CRITICAL, reading, SECTION_SYSTEM)
    if celsius >= alerts.temp_warn_c:
        return Check("CPU temperature", Status.WARNING, reading, SECTION_SYSTEM)
    return Check("CPU temperature", Status.OK, reading, SECTION_SYSTEM)


def check_vrm(celsius: float | None, alerts) -> Check:
    """Is the motherboard VRM within its band?

    Many boards expose no VRM sensor, so absence is UNKNOWN rather than a
    problem — it should not drag the overall verdict down.
    """
    if celsius is None:
        return Check(
            "VRM MOS",
            Status.UNKNOWN,
            "no sensor on this board",
            SECTION_SYSTEM,
            informational=True,
        )
    reading = f"{celsius} {constants.CELSIUS}"
    if celsius >= alerts.vrm_critical_c:
        status = Status.CRITICAL
    elif celsius >= alerts.vrm_warn_c:
        status = Status.WARNING
    else:
        status = Status.OK
    return Check("VRM MOS", status, reading, SECTION_SYSTEM, informational=True)


def check_disk(free_gib: float | None, threshold_gib: float) -> Check:
    """Is there room left for the blockchain to grow?"""
    if free_gib is None:
        return Check("Disk space", Status.UNKNOWN, "could not read", SECTION_SYSTEM)
    if free_gib < threshold_gib / 2:
        return Check("Disk space", Status.CRITICAL, f"{free_gib} GB free", SECTION_SYSTEM)
    if free_gib < threshold_gib:
        return Check(
            "Disk space",
            Status.WARNING,
            f"{free_gib} GB free (below {threshold_gib} GB)",
            SECTION_SYSTEM,
        )
    return Check("Disk space", Status.OK, f"{free_gib} GB free", SECTION_SYSTEM)


def check_heartbeat(
    *,
    configured: bool,
    last_ok_age_secs: float | None,
    last_error: str,
    failures_in_a_row: int,
) -> Check:
    """Is the external heartbeat getting through?

    Off is informational, not a problem: plenty of setups run without one.
    Failing pings are a warning, because then a dead rig would go unnoticed.
    """
    if not configured:
        return Check(
            "Heartbeat",
            Status.UNKNOWN,
            "off; set [Heartbeat] Url to be alerted when the rig goes silent",
            SECTION_SYSTEM,
            informational=True,
        )
    if failures_in_a_row:
        return Check(
            "Heartbeat",
            Status.WARNING,
            f"pings failing ({last_error}, {failures_in_a_row} in a row)",
            SECTION_SYSTEM,
        )
    if last_ok_age_secs is None:
        return Check(
            "Heartbeat", Status.UNKNOWN, "no ping sent yet", SECTION_SYSTEM, informational=True
        )
    minutes = int(last_ok_age_secs // 60)
    when = "just now" if minutes < 1 else f"{minutes} min ago"
    return Check("Heartbeat", Status.OK, f"last ping {when}", SECTION_SYSTEM)


def check_pool_guard(*, enabled: bool, changed: bool | None) -> Check:
    """Is xmrig-proxy still mining to the approved wallet?"""
    name = "Wallet guard"
    if not enabled:
        return Check(name, Status.UNKNOWN, "off", SECTION_SECURITY, informational=True)
    if changed is None:
        return Check(name, Status.UNKNOWN, "not checked yet", SECTION_SECURITY, informational=True)
    if changed:
        return Check(name, Status.CRITICAL, "wallet or pool changed, not approved", SECTION_SECURITY)
    return Check(name, Status.OK, "wallet and pool unchanged", SECTION_SECURITY)


def check_api_exposure(api_closed: bool, node_url: str) -> Check:
    """Flag the combination that leaks the bearer token.

    An open API over plain HTTP sends the token in cleartext on every request,
    and anyone who captures it can rewrite your pool configuration.
    """
    if api_closed:
        return Check(
            "API exposure", Status.OK, "closed (loopback only)", SECTION_SECURITY
        )
    if node_url.startswith("http://"):
        return Check(
            "API exposure",
            Status.WARNING,
            "open over plain HTTP; the bearer token is sent in cleartext",
            SECTION_SECURITY,
        )
    return Check("API exposure", Status.OK, "open over HTTPS", SECTION_SECURITY)
