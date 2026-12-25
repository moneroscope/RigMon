"""Reading sensor values from the HWiNFO alert log.

Kept rather than removed — the ``/s`` command's call into this was commented
out, so it was dead code, but the module was still imported and it is clearly
intended for future use. Wire it back in via ``bot/formatting.py`` when you
want VRM temperatures alongside the CPU reading.

Fixes over ``temperatures.py``:

* It read the entire log into memory and reparsed every line on each call. The
  alert log grows without bound. This reads the tail only.
* ``parts[3]`` raised IndexError on any truncated or malformed line.
* ``data_cache`` was a module global that was never invalidated, so a sensor
  that stopped reporting kept returning its last value forever.
* ``return_sensor_temperatures_formatted`` called ``.items()`` on None when the
  config key was missing.

Log format: ``22.2.2024,22:50:22.823,Core Temperatures,43 °C``
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

# How much of the log tail to read. Each line is well under 100 bytes, so this
# covers several thousand recent samples.
TAIL_BYTES = 256 * 1024

LOG_TIMESTAMP_FORMAT = "%d.%m.%Y,%H:%M:%S.%f"

_STRIP_CHARS = ("%", "°C", "°F", "\u00b0", "C", "F")


@dataclass(frozen=True, slots=True)
class SensorReading:
    name: str
    value: float
    recorded_at: datetime


def _clean_value(raw: str) -> float | None:
    text = raw
    for token in _STRIP_CHARS:
        text = text.replace(token, "")
    text = text.strip()
    try:
        return float(text)
    except ValueError:
        return None


def _read_tail(path: Path, size: int = TAIL_BYTES) -> list[str]:
    """Return the last ``size`` bytes of the file as decoded lines."""
    with open(path, "rb") as handle:
        handle.seek(0, 2)
        start = max(0, handle.tell() - size)
        handle.seek(start)
        chunk = handle.read()
    text = chunk.decode("utf-8", errors="replace")
    lines = text.splitlines()
    # The first line may be truncated by the seek; drop it unless we read
    # from the very beginning of the file.
    if start > 0 and lines:
        lines = lines[1:]
    return lines


def read_latest(log_path: Path | None) -> dict[str, SensorReading]:
    """Return the most recent reading for each sensor name.

    Returns an empty dict if the log is not configured or not readable, so
    callers can treat 'no data' uniformly.
    """
    if log_path is None:
        return {}
    if not log_path.is_file():
        logger.warning("HWiNFO log not found: %s", log_path)
        return {}

    try:
        lines = _read_tail(log_path)
    except OSError as exc:
        logger.error("Could not read HWiNFO log %s: %s", log_path, exc)
        return {}

    latest: dict[str, SensorReading] = {}
    malformed = 0

    for line in lines:
        parts = line.strip().split(",")
        if len(parts) < 4:
            malformed += 1
            continue

        date_part, time_part, label = parts[0], parts[1], parts[2]
        value = _clean_value(parts[3])
        if value is None:
            malformed += 1
            continue

        try:
            recorded_at = datetime.strptime(f"{date_part},{time_part}", LOG_TIMESTAMP_FORMAT)
        except ValueError:
            malformed += 1
            continue

        existing = latest.get(label)
        if existing is None or recorded_at > existing.recorded_at:
            latest[label] = SensorReading(label, value, recorded_at)

    if malformed:
        logger.debug("Skipped %d malformed lines in %s", malformed, log_path)
    return latest
