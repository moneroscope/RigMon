"""Reading sensors from HWiNFO's shared memory interface.

HWiNFO publishes every sensor it reads into a named shared memory block. That
matters here for one reason: **it uses HWiNFO's own kernel driver, not
WinRing0.**

LibreHardwareMonitor and OpenHardwareMonitor both need WinRing0, and so does
XMRig's MSR mod. Only one process gets it. The original bot won that race by
starting first and never releasing the handle — which meant XMRig could not
apply the MSR mod, costing RandomX hashrate on every run. Reading from HWiNFO
instead removes the conflict: XMRig keeps WinRing0, the bot still gets a
temperature.

No logging configuration is needed. HWiNFO must be running with
*Settings → Shared Memory Support* enabled.

Note for the free edition: shared memory support switches itself off after
about 12 hours of runtime, so on a rig that runs continuously either restart
HWiNFO periodically, use the Pro edition, or fall back to CSV logging — see
``services/hwinfo_csv.py``.

Layout is HWiNFO_SENSORS_SHARED_MEM2, documented in the HWiNFO SDK. Element
sizes come from the header rather than being hardcoded, so a future revision
that adds fields still parses.
"""

from __future__ import annotations

import logging
import mmap
import struct
import sys
from dataclasses import dataclass

logger = logging.getLogger(__name__)

SHARED_MEMORY_NAME = "Global\\HWiNFO_SENS_SM2"
FALLBACK_NAME = "HWiNFO_SENS_SM2"

# "SiWH" little-endian.
SIGNATURE = 0x53695748
# The signature HWiNFO writes while it is shutting down.
DEAD_SIGNATURE = 0x44414544

# dwSignature, dwVersion, dwRevision, (4 pad), poll_time,
# sensor offset/size/count, reading offset/size/count
_HEADER = struct.Struct("<III4xqIIIIII")

# Offsets within one reading element.
_READING_TYPE_OFFSET = 0
_READING_SENSOR_INDEX_OFFSET = 4
_READING_LABEL_ORIG_OFFSET = 12
_READING_LABEL_USER_OFFSET = 140
_READING_UNIT_OFFSET = 268
_READING_VALUE_OFFSET = 288
_LABEL_BYTES = 128

# Offsets within one sensor element.
_SENSOR_NAME_USER_OFFSET = 136
_SENSOR_NAME_BYTES = 128

# SENSOR_READING_TYPE.Temp
READING_TYPE_TEMPERATURE = 1


@dataclass(frozen=True, slots=True)
class HwinfoReading:
    """One sensor value from HWiNFO."""

    group: str
    label: str
    value: float
    unit: str
    reading_type: int

    @property
    def is_temperature(self) -> bool:
        return self.reading_type == READING_TYPE_TEMPERATURE


class HwinfoUnavailable(RuntimeError):
    """HWiNFO is not running, or shared memory support is off."""


def _decode(raw: bytes) -> str:
    return raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace").strip()


def _open_shared_memory() -> mmap.mmap:
    """Attach to HWiNFO's shared memory block."""
    if sys.platform != "win32":
        raise HwinfoUnavailable("shared memory is Windows-only")

    last_error: Exception | None = None
    for name in (SHARED_MEMORY_NAME, FALLBACK_NAME):
        try:
            return mmap.mmap(-1, 0, tagname=name, access=mmap.ACCESS_READ)
        except OSError as exc:
            last_error = exc
    raise HwinfoUnavailable(
        "could not attach to HWiNFO shared memory. Is HWiNFO running with "
        f"Settings > Shared Memory Support enabled? ({last_error})"
    )


def read_all() -> list[HwinfoReading]:
    """Read every sensor HWiNFO currently publishes.

    Raises HwinfoUnavailable when HWiNFO is not reachable.
    """
    shared = _open_shared_memory()
    try:
        header = shared[: _HEADER.size]
        if len(header) < _HEADER.size:
            raise HwinfoUnavailable("shared memory block is too small")

        (
            signature,
            version,
            _revision,
            _poll_time,
            sensor_offset,
            sensor_size,
            sensor_count,
            reading_offset,
            reading_size,
            reading_count,
        ) = _HEADER.unpack(header)

        if signature == DEAD_SIGNATURE:
            raise HwinfoUnavailable("HWiNFO is shutting down")
        if signature != SIGNATURE:
            raise HwinfoUnavailable(
                f"unexpected signature {signature:#x}; this is not HWiNFO shared memory"
            )
        if version != 2:
            logger.warning("Unexpected HWiNFO shared memory version %s", version)

        groups = _read_groups(shared, sensor_offset, sensor_size, sensor_count)
        return _read_readings(
            shared, reading_offset, reading_size, reading_count, groups
        )
    finally:
        shared.close()


def _read_groups(shared, offset: int, size: int, count: int) -> list[str]:
    """Sensor group names, e.g. 'CPU [#0]: AMD Ryzen 9'."""
    groups: list[str] = []
    for index in range(count):
        base = offset + index * size
        raw = shared[base + _SENSOR_NAME_USER_OFFSET : base + _SENSOR_NAME_USER_OFFSET + _SENSOR_NAME_BYTES]
        groups.append(_decode(raw))
    return groups


def _read_readings(
    shared, offset: int, size: int, count: int, groups: list[str]
) -> list[HwinfoReading]:
    readings: list[HwinfoReading] = []
    for index in range(count):
        base = offset + index * size
        try:
            reading_type = struct.unpack_from("<I", shared, base + _READING_TYPE_OFFSET)[0]
            sensor_index = struct.unpack_from(
                "<I", shared, base + _READING_SENSOR_INDEX_OFFSET
            )[0]
            value = struct.unpack_from("<d", shared, base + _READING_VALUE_OFFSET)[0]
        except struct.error:
            continue

        label = _decode(
            shared[
                base + _READING_LABEL_USER_OFFSET : base
                + _READING_LABEL_USER_OFFSET
                + _LABEL_BYTES
            ]
        ) or _decode(
            shared[
                base + _READING_LABEL_ORIG_OFFSET : base
                + _READING_LABEL_ORIG_OFFSET
                + _LABEL_BYTES
            ]
        )
        unit = _decode(shared[base + _READING_UNIT_OFFSET : base + _READING_UNIT_OFFSET + 16])
        group = groups[sensor_index] if 0 <= sensor_index < len(groups) else ""

        readings.append(
            HwinfoReading(
                group=group,
                label=label,
                value=float(value),
                unit=unit,
                reading_type=reading_type,
            )
        )
    return readings


def read_temperatures() -> list[HwinfoReading]:
    """Only the temperature sensors."""
    return [reading for reading in read_all() if reading.is_temperature]


def is_available() -> bool:
    """Whether HWiNFO shared memory can be read right now."""
    try:
        read_all()
        return True
    except (HwinfoUnavailable, OSError, struct.error):
        return False
