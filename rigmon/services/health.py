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
SECTION_SYSTEM = "Computer"
SECTION_SECURITY = "Security"

SECTION_ORDER = (SECTION_MINING, SECTION_NODE, SECTION_SYSTEM, SECTION_SECURITY)


@dataclass(frozen=True, slots=True)
class Check:
    """One subsystem's verdict.

    ``informational`` checks are shown but never counted as problems and never
    affect the overall verdict. VRM temperature is one: it is worth seeing, but
    a warm power stage is not a reason for the whole rig to read as unhealthy,
    and boards without the sensor should not look broken.

    ``detail`` is a value short enough for one line of the list. ``problem`` is
    the full sentence shown at the top when something is wrong or unknown.
    """

    name: str
    status: Status
    detail: str
    section: str = SECTION_SYSTEM
    informational: bool = False
    problem: str = ""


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

    @property
    def problems(self) -> list[Check]:
        """Everything counted that is not OK, worst first."""
        found = [check for check in self.counted if check.status is not Status.OK]
        return sorted(found, key=lambda check: check.status, reverse=True)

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
        found = self.problems
        if not self.counted:
            return "Nothing was checked"
        if not found:
            return "All systems normal"
        unknown = sum(check.status is Status.UNKNOWN for check in found)
        real = len(found) - unknown
        parts = []
        if real:
            parts.append(f"{real} problem{'s' if real != 1 else ''}")
        if unknown:
            parts.append(f"{unknown} unknown")
        return ", ".join(parts)


def _disk(free_gib: float) -> str:
    return f"{free_gib:,.{0 if free_gib >= 10 else 1}f} GB free"


def check_proxy(summary) -> Check:
    """Is xmrig-proxy answering, and is anything connected to it?"""
    if summary is None:
        return Check(
            "Proxy", Status.CRITICAL, "not answering", SECTION_MINING,
            problem="xmrig-proxy is not answering",
        )
    count = summary.miners_now
    if count == 0:
        return Check(
            "Proxy", Status.WARNING, "no miners", SECTION_MINING,
            problem="No miners are connected to xmrig-proxy",
        )
    return Check(
        "Proxy", Status.OK, f"{count} miner{'s' if count != 1 else ''}", SECTION_MINING
    )


def check_node(info) -> Check:
    """Is monerod up and on the chain tip?

    A desynced node means p2pool is building on a stale chain and the shares
    you submit are worthless, so this is as bad as a node that is down.
    """
    if info is None:
        return Check(
            "monerod", Status.CRITICAL, "not answering", SECTION_NODE,
            problem="monerod is not answering",
        )
    if info.synchronized is False:
        height = f" (height {info.height:,})" if info.height is not None else ""
        return Check(
            "monerod", Status.CRITICAL, "not synced", SECTION_NODE,
            problem=f"monerod is not synced{height}",
        )
    if info.synchronized is None:
        return Check(
            "monerod", Status.UNKNOWN, "unknown", SECTION_NODE,
            problem="monerod does not say whether it is synced",
        )
    if info.status and str(info.status).upper() != "OK":
        return Check(
            "monerod", Status.WARNING, "see above", SECTION_NODE,
            problem=f"monerod reports status {info.status}",
        )
    return Check("monerod", Status.OK, "synced", SECTION_NODE)


def check_processes(statuses: dict[str, bool], configured: set[str]) -> Check:
    """Are the configured mining processes running?"""
    relevant = {name: running for name, running in statuses.items() if name in configured}
    if not relevant:
        return Check(
            "Programs", Status.UNKNOWN, "none set up", SECTION_MINING,
            problem="No programs are set up in the config",
        )
    stopped = sorted(name for name, running in relevant.items() if not running)
    detail = f"{len(relevant) - len(stopped)} of {len(relevant)} running"
    if not stopped:
        return Check("Programs", Status.OK, detail, SECTION_MINING)
    status = Status.CRITICAL if len(stopped) == len(relevant) else Status.WARNING
    verb = "is" if len(stopped) == 1 else "are"
    names = " and ".join(filter(None, [", ".join(stopped[:-1]), stopped[-1]]))
    return Check(
        "Programs", status, detail, SECTION_MINING, problem=f"{names} {verb} stopped"
    )


def check_temperature(celsius: float | None, alerts) -> Check:
    """Is the CPU within its configured band?"""
    if celsius is None:
        return Check(
            "CPU", Status.UNKNOWN, "no reading", SECTION_SYSTEM,
            problem="The CPU temperature cannot be read; see /debug",
        )
    reading = f"{celsius} {constants.CELSIUS}"
    for status, limit in (
        (Status.CRITICAL, alerts.temp_critical_c),
        (Status.WARNING, alerts.temp_warn_c),
    ):
        if celsius >= limit:
            return Check(
                "CPU", status, reading, SECTION_SYSTEM,
                problem=f"The CPU is at {reading} (limit {limit:g} {constants.CELSIUS})",
            )
    return Check("CPU", Status.OK, reading, SECTION_SYSTEM)


def check_vrm(celsius: float | None, alerts) -> Check:
    """Is the motherboard VRM within its band?

    Many boards expose no VRM sensor, so absence is UNKNOWN rather than a
    problem — it should not drag the overall verdict down.
    """
    if celsius is None:
        return Check(
            "VRM", Status.UNKNOWN, "no sensor", SECTION_SYSTEM, informational=True
        )
    reading = f"{celsius} {constants.CELSIUS}"
    if celsius >= alerts.vrm_critical_c:
        status = Status.CRITICAL
    elif celsius >= alerts.vrm_warn_c:
        status = Status.WARNING
    else:
        status = Status.OK
    return Check("VRM", status, reading, SECTION_SYSTEM, informational=True)


def check_disk(free_gib: float | None, threshold_gib: float) -> Check:
    """Is there room left for the blockchain to grow?"""
    if free_gib is None:
        return Check(
            "Disk", Status.UNKNOWN, "no reading", SECTION_SYSTEM,
            problem="The free disk space cannot be read",
        )
    detail = _disk(free_gib)
    if free_gib >= threshold_gib:
        return Check("Disk", Status.OK, detail, SECTION_SYSTEM)
    status = Status.CRITICAL if free_gib < threshold_gib / 2 else Status.WARNING
    return Check(
        "Disk", status, detail, SECTION_SYSTEM,
        problem=f"The disk has only {detail} (limit {threshold_gib:g} GB)",
    )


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
            "off",
            SECTION_SYSTEM,
            informational=True,
        )
    if failures_in_a_row:
        return Check(
            "Heartbeat",
            Status.WARNING,
            "failing",
            SECTION_SYSTEM,
            problem=f"Heartbeat pings are failing ({last_error}, {failures_in_a_row} in a row)",
        )
    if last_ok_age_secs is None:
        return Check(
            "Heartbeat", Status.UNKNOWN, "not sent yet", SECTION_SYSTEM, informational=True
        )
    minutes = int(last_ok_age_secs // 60)
    when = "just now" if minutes < 1 else f"{minutes} min ago"
    return Check("Heartbeat", Status.OK, when, SECTION_SYSTEM)


def check_pool_guard(*, enabled: bool, changed: bool | None) -> Check:
    """Is xmrig-proxy still mining to the approved wallet?"""
    name = "Wallet"
    if not enabled:
        return Check(name, Status.UNKNOWN, "off", SECTION_SECURITY, informational=True)
    if changed is None:
        return Check(name, Status.UNKNOWN, "not checked", SECTION_SECURITY, informational=True)
    if changed:
        return Check(
            name, Status.CRITICAL, "changed", SECTION_SECURITY,
            problem="The wallet or pool in xmrig-proxy changed without your approval",
        )
    return Check(name, Status.OK, "unchanged", SECTION_SECURITY)


def check_api_exposure(api_closed: bool, node_url: str) -> Check:
    """Flag the combination that leaks the bearer token.

    An open API over plain HTTP sends the token in cleartext on every request,
    and anyone who captures it can rewrite your pool configuration.
    """
    if api_closed:
        return Check(
            "API", Status.OK, "closed", SECTION_SECURITY
        )
    if node_url.startswith("http://"):
        return Check(
            "API",
            Status.WARNING,
            "open, HTTP",
            SECTION_SECURITY,
            problem="The API is open over plain HTTP, so its token is sent in cleartext",
        )
    return Check("API", Status.OK, "open, HTTPS", SECTION_SECURITY)
