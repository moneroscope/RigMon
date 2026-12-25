"""Reading CPU and VRM temperatures via LibreHardwareMonitor.

LibreHardwareMonitor is the only source. It reads through PawnIO, while XMRig's
MSR mod uses WinRing0 — separate drivers, so the bot and XMRig can run at the
same time in any order.

Sensor selection reuses the vendor-neutral scoring in ``services.sensors``, so
neither reading depends on knowing your CPU or motherboard model.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from rigmon.services import sensors

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Reading:
    """A temperature and the sensor it came from."""

    celsius: float
    sensor: str

    def __str__(self) -> str:
        return f"{self.celsius}C via {self.sensor}"


@dataclass(frozen=True, slots=True)
class Temperatures:
    """Everything the bot reads in one pass.

    One sample of the hardware serves both readings; polling twice would
    double the driver round trips for no benefit.
    """

    cpu: Reading | None = None
    vrm: Reading | None = None

    @property
    def cpu_celsius(self) -> float | None:
        return self.cpu.celsius if self.cpu else None

    @property
    def vrm_celsius(self) -> float | None:
        return self.vrm.celsius if self.vrm else None


def read_all(settings) -> Temperatures:
    """Read CPU and VRM in a single hardware sample.

    Blocking. Call from a worker thread, not the event loop.
    """
    samples = sensors.sample_all()
    if not samples:
        return Temperatures()

    cpu = sensors.select_temperature(samples, overrides=tuple(settings.cpu_sensor_names))
    vrm = sensors.select_vrm(samples, overrides=tuple(settings.vrm_sensor_names))

    return Temperatures(
        cpu=Reading(celsius=round(cpu[0], 1), sensor=cpu[1]) if cpu else None,
        vrm=Reading(celsius=round(vrm[0], 1), sensor=vrm[1]) if vrm else None,
    )


def read(settings) -> Reading | None:
    """CPU temperature only. Kept for callers that need just the one value."""
    return read_all(settings).cpu
