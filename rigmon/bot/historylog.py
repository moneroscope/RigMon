"""Writing to the history from anywhere in the bot.

The history is read from its file on first use and shared through
``bot_data``. Recording must never get in the way of the alert or restart
being recorded, so failures are logged and swallowed.
"""

from __future__ import annotations

import logging
import time

from rigmon.bot.state import STATE_KEY
from rigmon.services import history

logger = logging.getLogger(__name__)

HISTORY_KEY = "history"


def _home(bot_data: dict):
    rig_state = bot_data.get(STATE_KEY)
    return rig_state.settings.home if rig_state is not None else None


def get(bot_data: dict) -> history.History:
    """The shared history, loaded on first use."""
    current = bot_data.get(HISTORY_KEY)
    if not isinstance(current, history.History):
        home = _home(bot_data)
        current = history.load(home) if home is not None else history.History()
        bot_data[HISTORY_KEY] = current
    return current


def save(bot_data: dict) -> None:
    home = _home(bot_data)
    if home is not None:
        history.save(home, get(bot_data))


def record(
    bot_data: dict, key: str, *, start: float | None = None, value: float | None = None
) -> None:
    """Add something that ended now, or happened now when ``start`` is left out."""
    try:
        now = time.time()
        get(bot_data).add(history.Event(key, now if start is None else start, now, value))
        save(bot_data)
    except Exception:
        logger.exception("[history] could not record %s", key.partition(":")[0])
