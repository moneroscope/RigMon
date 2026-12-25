"""Persisting alarm and watcher state across restarts.

Without this, restarting the bot means: every watched miner that is currently
up is announced as UP again, a CPU already above the warning threshold
re-alarms, the proxy failure counter resets to zero, and the peak temperature
is lost.

**Why not PTB's PicklePersistence.** It persists the whole of ``bot_data``,
which holds ``RigState`` — and that contains ``Settings``, which must come from
the config files on every boot rather than from a stale pickle. Storing a
subset would mean keeping runtime config out of ``bot_data``, which is where
PTB expects it. A small explicit store avoids the problem, and JSON has the
side benefit of being readable when you want to know why the bot thinks a rig
is up.

**Staleness.** Timestamps are wall clock, so they survive a restart — but if
the bot was down for a week, resuming would report a miner as having mined
continuously for that week. State older than :data:`MAX_STATE_AGE_SECS` is
discarded and the bot starts fresh.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

STATE_FILENAME = "rigmon_state.json"

# Discard anything older than this. A long outage makes resumed mining
# durations meaningless and re-alarming on stale readings is worse than
# starting clean.
MAX_STATE_AGE_SECS = 6 * 3600

SCHEMA_VERSION = 1


def state_path(home: Path) -> Path:
    return home / STATE_FILENAME


def save(home: Path, payload: dict[str, Any]) -> bool:
    """Write state atomically. Returns False on failure, having logged it.

    Persistence failing must never take the bot down, so this swallows errors
    rather than propagating them into a job tick.
    """
    document = {
        "schema": SCHEMA_VERSION,
        "saved_at": time.time(),
        "data": payload,
    }
    return write_json(state_path(home), document)


def write_json(target: Path, document: Any) -> bool:
    """Write one JSON file atomically. Logs and returns False on failure."""
    try:
        tmp = target.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(document, handle, indent=2, sort_keys=True)
        os.replace(tmp, target)
        return True
    except (OSError, TypeError, ValueError) as exc:
        logger.error("Could not save %s: %s", target, exc)
        return False


def read_json(source: Path) -> Any | None:
    """Read one JSON file. None if it is absent or unreadable."""
    try:
        return json.loads(source.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("Could not read %s: %s", source, exc)
        return None


def load(home: Path) -> dict[str, Any]:
    """Read persisted state. Returns an empty dict if absent, stale or corrupt."""
    target = state_path(home)
    if not target.is_file():
        logger.info("No saved state at %s; starting fresh", target)
        return {}

    try:
        with open(target, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not read state from %s (%s); starting fresh", target, exc)
        return {}

    if not isinstance(document, dict):
        logger.warning("State file %s has an unexpected shape; starting fresh", target)
        return {}

    if document.get("schema") != SCHEMA_VERSION:
        logger.info(
            "State file schema is %s, expected %s; starting fresh",
            document.get("schema"),
            SCHEMA_VERSION,
        )
        return {}

    saved_at = document.get("saved_at")
    if not isinstance(saved_at, (int, float)):
        return {}

    age = time.time() - saved_at
    if age > MAX_STATE_AGE_SECS:
        logger.info(
            "Saved state is %.1f hours old (limit %.1f); starting fresh",
            age / 3600,
            MAX_STATE_AGE_SECS / 3600,
        )
        return {}
    if age < -60:
        # Clock moved backwards, or the file came from elsewhere.
        logger.warning("Saved state is timestamped in the future; starting fresh")
        return {}

    data = document.get("data")
    if not isinstance(data, dict):
        return {}

    logger.info("Restored state saved %.0f seconds ago", age)
    return data


def clear(home: Path) -> None:
    """Delete the state file. Used by /resetstate."""
    target = state_path(home)
    try:
        target.unlink(missing_ok=True)
        logger.info("Cleared saved state at %s", target)
    except OSError as exc:
        logger.error("Could not clear state at %s: %s", target, exc)
