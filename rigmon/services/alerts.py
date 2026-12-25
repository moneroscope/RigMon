"""Alarm state machines for temperature and proxy availability.

The decision logic is kept pure — it takes readings and returns messages — so
the thresholds, hysteresis and debounce behaviour are testable without a bot,
a network or a thermometer. The JobQueue wrapper lives in
``bot/handlers/alerts.py``.

Two alarms:

**Temperature.** Hysteresis, not a single threshold. It fires above
``temp_warn_c`` and only clears below ``temp_clear_c``. With one threshold, a
CPU sitting at exactly the limit sends an alert and a recovery every polling
interval.

**Proxy availability.** The watcher now holds its state when the API is
unreachable, which stops the false DOWN storm the old version produced during a
network blip — but it also means a genuinely dead xmrig-proxy is silent. This
closes that gap: after ``proxy_down_after_checks`` consecutive failures it
alerts once, then alerts again on recovery. The debounce exists so a single
dropped request does not page you.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum

from rigmon import constants
from rigmon.settings import AlertSettings

logger = logging.getLogger(__name__)


# Dropping out of CRITICAL needs a margin below the threshold, exactly as
# leaving WARNING needs one. Without it, a reading sitting on the critical line
# oscillates by a fraction of a degree between checks and fires a message every
# interval. A VRM pinned at its threshold under sustained load does this
# reliably.
CRITICAL_HYSTERESIS_C = 3.0

# Grace period on the automatic critical-temperature shutdown. Matches the
# manual /power delay, so /cancel_power has the same window either way.
CRITICAL_SHUTDOWN_DELAY_SECS = 30


class TempLevel(Enum):
    """Current temperature band."""

    NORMAL = "normal"
    WARNING = "warning"
    CRITICAL = "critical"


@dataclass
class AlertState:
    """Alarm state carried between checks, and persisted across restarts.

    Without persistence, a restart while the CPU is already hot re-fires the
    warning, and an in-progress proxy outage loses its failure count.
    """

    temp_level: TempLevel = TempLevel.NORMAL
    peak_temp_c: float | None = None
    vrm_level: TempLevel = TempLevel.NORMAL
    peak_vrm_c: float | None = None
    consecutive_proxy_failures: int = 0
    proxy_reported_down: bool = False
    sensor_missing_reported: bool = False

    def to_dict(self) -> dict:
        return {
            "temp_level": self.temp_level.value,
            "peak_temp_c": self.peak_temp_c,
            "vrm_level": self.vrm_level.value,
            "peak_vrm_c": self.peak_vrm_c,
            "consecutive_proxy_failures": self.consecutive_proxy_failures,
            "proxy_reported_down": self.proxy_reported_down,
            "sensor_missing_reported": self.sensor_missing_reported,
        }

    @classmethod
    def from_dict(cls, payload: object) -> AlertState:
        """Rebuild from persisted JSON, tolerating anything unexpected."""
        if not isinstance(payload, dict):
            return cls()
        try:
            level = TempLevel(payload.get("temp_level", TempLevel.NORMAL.value))
        except ValueError:
            level = TempLevel.NORMAL
        try:
            vrm_level = TempLevel(payload.get("vrm_level", TempLevel.NORMAL.value))
        except ValueError:
            vrm_level = TempLevel.NORMAL
        peak = payload.get("peak_temp_c")
        vrm_peak = payload.get("peak_vrm_c")
        return cls(
            temp_level=level,
            peak_temp_c=float(peak) if isinstance(peak, (int, float)) else None,
            vrm_level=vrm_level,
            peak_vrm_c=float(vrm_peak) if isinstance(vrm_peak, (int, float)) else None,
            consecutive_proxy_failures=int(payload.get("consecutive_proxy_failures") or 0),
            proxy_reported_down=bool(payload.get("proxy_reported_down")),
            sensor_missing_reported=bool(payload.get("sensor_missing_reported")),
        )


# What an alert means for the problem named by its key.
PROBLEM = "problem"  # new, or worse than before: worth a sound
EASED = "eased"  # still open, but milder
RESOLVED = "resolved"

KEY_CPU = "cpu"
KEY_VRM = "vrm"
KEY_SENSOR = "cpu-sensor"
KEY_PROXY = "proxy"


@dataclass(frozen=True, slots=True)
class Alert:
    """One message, the problem it belongs to, and whether to shut down."""

    text: str
    trigger_shutdown: bool = False
    key: str = ""
    phase: str = PROBLEM


def evaluate_temperature(
    state: AlertState, celsius: float | None, config: AlertSettings
) -> list[Alert]:
    """Advance the temperature state machine and return any messages.

    ``celsius`` of None means the sensor is unreadable. That is reported once,
    then stays quiet until a reading returns, so a missing sensor does not
    produce a message every interval.
    """
    alerts: list[Alert] = []

    if celsius is None:
        if not state.sensor_missing_reported:
            state.sensor_missing_reported = True
            alerts.append(
                Alert(
                    f"{constants.ORANGE_CIRCLE} <b>CPU temperature unavailable</b>\n"
                    f"The sensor stopped responding. Run /sensors to check.",
                    key=KEY_SENSOR,
                )
            )
        return alerts

    if state.sensor_missing_reported:
        state.sensor_missing_reported = False
        alerts.append(
            Alert(
                f"{constants.GREEN_CIRCLE} CPU temperature readings have resumed.",
                key=KEY_SENSOR,
                phase=RESOLVED,
            )
        )

    state.peak_temp_c = celsius if state.peak_temp_c is None else max(state.peak_temp_c, celsius)

    previous = state.temp_level
    if celsius >= config.temp_critical_c:
        new_level = TempLevel.CRITICAL
    elif previous is TempLevel.CRITICAL and celsius > (
        config.temp_critical_c - CRITICAL_HYSTERESIS_C
    ):
        # Inside the critical band's hysteresis margin. This must be checked
        # before the warning branch, or a reading one degree under the critical
        # threshold is still above the warning threshold and downgrades
        # immediately, which is the flapping the margin exists to stop.
        new_level = TempLevel.CRITICAL
    elif celsius >= config.temp_warn_c:
        new_level = TempLevel.WARNING
    elif celsius < config.temp_clear_c:
        new_level = TempLevel.NORMAL
    else:
        # Between the clear and warn thresholds: hold whatever we had.
        new_level = previous if previous is not TempLevel.CRITICAL else TempLevel.WARNING

    if new_level is previous:
        return alerts

    state.temp_level = new_level

    if new_level is TempLevel.CRITICAL:
        shutdown = config.temp_critical_action == "shutdown"
        message = (
            f"{constants.RED_CIRCLE} <b>CPU CRITICAL: {celsius} {constants.CELSIUS}</b>\n"
            f"Threshold: {config.temp_critical_c} {constants.CELSIUS}"
        )
        message += (
            f"\n\nStopping xmrig now, and shutting the rig down in "
            f"{CRITICAL_SHUTDOWN_DELAY_SECS} seconds.\n"
            f"Send /cancel_power to keep the rig on. xmrig stays stopped until "
            f"you start it from /proc."
            if shutdown
            else "\n\nNo automatic action configured. Use /power if needed."
        )
        alerts.append(Alert(message, trigger_shutdown=shutdown, key=KEY_CPU))
    elif new_level is TempLevel.WARNING:
        direction = "rising" if previous is TempLevel.NORMAL else "falling"
        alerts.append(
            Alert(
                f"{constants.ORANGE_CIRCLE} <b>CPU {direction}: {celsius} "
                f"{constants.CELSIUS}</b>\nWarning threshold: {config.temp_warn_c} "
                f"{constants.CELSIUS}",
                key=KEY_CPU,
                phase=PROBLEM if previous is TempLevel.NORMAL else EASED,
            )
        )
    else:
        alerts.append(
            Alert(
                f"{constants.GREEN_CIRCLE} <b>CPU back to normal: {celsius} "
                f"{constants.CELSIUS}</b>\nCleared below {config.temp_clear_c} "
                f"{constants.CELSIUS}",
                key=KEY_CPU,
                phase=RESOLVED,
            )
        )

    return alerts


def evaluate_vrm(
    state: AlertState, celsius: float | None, config: AlertSettings
) -> list[Alert]:
    """Advance the VRM state machine. Same hysteresis shape as the CPU one.

    A board with no VRM sensor reports None, which is silent: absence is normal
    on plenty of hardware and is not worth a message.

    VRM never triggers an automatic shutdown. The CPU protects itself by
    throttling; a hot VRM is something you want to know about and act on, not
    something to power the rig off over.
    """
    if celsius is None:
        return []

    state.peak_vrm_c = celsius if state.peak_vrm_c is None else max(state.peak_vrm_c, celsius)

    previous = state.vrm_level
    if celsius >= config.vrm_critical_c:
        new_level = TempLevel.CRITICAL
    elif previous is TempLevel.CRITICAL and celsius > (
        config.vrm_critical_c - CRITICAL_HYSTERESIS_C
    ):
        # Checked before the warning branch; see evaluate_temperature.
        new_level = TempLevel.CRITICAL
    elif celsius >= config.vrm_warn_c:
        new_level = TempLevel.WARNING
    elif celsius < config.vrm_clear_c:
        new_level = TempLevel.NORMAL
    else:
        new_level = previous if previous is not TempLevel.CRITICAL else TempLevel.WARNING

    if new_level is previous:
        return []

    state.vrm_level = new_level

    if new_level is TempLevel.CRITICAL:
        return [
            Alert(
                f"{constants.RED_CIRCLE} <b>VRM CRITICAL: {celsius} "
                f"{constants.CELSIUS}</b>\nThreshold: {config.vrm_critical_c} "
                f"{constants.CELSIUS}\n\nCheck airflow over the VRM heatsink. "
                f"Sustained heat here degrades the power stages.",
                key=KEY_VRM,
            )
        ]
    if new_level is TempLevel.WARNING:
        direction = "rising" if previous is TempLevel.NORMAL else "falling"
        return [
            Alert(
                f"{constants.ORANGE_CIRCLE} <b>VRM {direction}: {celsius} "
                f"{constants.CELSIUS}</b>\nWarning threshold: {config.vrm_warn_c} "
                f"{constants.CELSIUS}",
                key=KEY_VRM,
                phase=PROBLEM if previous is TempLevel.NORMAL else EASED,
            )
        ]
    return [
        Alert(
            f"{constants.GREEN_CIRCLE} <b>VRM back to normal: {celsius} "
            f"{constants.CELSIUS}</b>\nCleared below {config.vrm_clear_c} "
            f"{constants.CELSIUS}",
            key=KEY_VRM,
            phase=RESOLVED,
        )
    ]


def evaluate_proxy(
    state: AlertState, reachable: bool, config: AlertSettings
) -> list[Alert]:
    """Advance the proxy-availability state machine and return any messages.

    Alerts once after ``proxy_down_after_checks`` consecutive failures, and
    once again when it comes back. Never repeats while it stays down.
    """
    if reachable:
        if state.proxy_reported_down:
            failures = state.consecutive_proxy_failures
            state.consecutive_proxy_failures = 0
            state.proxy_reported_down = False
            return [
                Alert(
                    f"{constants.GREEN_CIRCLE} <b>xmrig-proxy is back</b>\n"
                    f"It missed {failures} checks in a row.",
                    key=KEY_PROXY,
                    phase=RESOLVED,
                )
            ]
        state.consecutive_proxy_failures = 0
        return []

    state.consecutive_proxy_failures += 1
    if (
        state.consecutive_proxy_failures >= config.proxy_down_after_checks
        and not state.proxy_reported_down
    ):
        state.proxy_reported_down = True
        failures = state.consecutive_proxy_failures
        span = _about(failures * config.check_interval_secs)
        return [
            Alert(
                f"{constants.RED_CIRCLE} <b>xmrig-proxy is unreachable</b>\n"
                f"Not answering for {span} ({failures} checks in a row).\n"
                f"Mining is probably stopped. Check /proc.",
                key=KEY_PROXY,
            )
        ]
    return []


def _about(seconds: int) -> str:
    """'about 6 min', 'about 2 h 10 min' — how long, not how many checks."""
    minutes = max(0, int(seconds)) // 60
    if minutes < 1:
        return "under a minute"
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"about {hours} h {minutes} min" if minutes else f"about {hours} h"
    return f"about {minutes} min"
