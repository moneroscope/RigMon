"""One lock for disruptive actions, plus a quiet window after them.

Two problems share this module.

**Concurrent actions.** Nothing stopped two ``upd:run`` callbacks — a double
tap, or a tap on an old message — from both reaching ``asyncio.to_thread`` and
running two update chains at once, each killing and copying over the other's
files. Updates, rollbacks, ``/proc`` actions and automatic restarts now all
take the same lock, and a second request is refused while one is running.

**Alarm storms after maintenance.** Restarting xmrig-proxy empties its miner
list for a few seconds while rigs reconnect. The watcher saw that as a real
answer and reported every watched rig DOWN, then UP again. While the lock is
held, and for ``quiet_secs`` afterwards, the watcher, the proxy alarm and the
auto-restart supervisor hold their state instead of reacting.

Single event loop, so checking :attr:`Maintenance.busy` and entering
:meth:`Maintenance.hold` with no ``await`` in between is atomic.
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from rigmon import constants
from rigmon.bot import formatting

logger = logging.getLogger(__name__)

MAINTENANCE_KEY = "maintenance"

DEFAULT_QUIET_SECS = 180


@dataclass
class Maintenance:
    """Runtime-only state. Deliberately not persisted: a restart ends it."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    label: str = ""
    quiet_until: float = 0.0

    @property
    def busy(self) -> bool:
        return self.lock.locked()

    def quiet(self, now: float | None = None) -> bool:
        """True while an action runs or its quiet window has not elapsed."""
        if self.busy:
            return True
        return (time.time() if now is None else now) < self.quiet_until

    def quiet_remaining(self, now: float | None = None) -> float:
        return max(0.0, self.quiet_until - (time.time() if now is None else now))

    @asynccontextmanager
    async def hold(self, label: str, quiet_secs: float = DEFAULT_QUIET_SECS):
        """Hold the lock for one action, then start the quiet window.

        Callers check :attr:`busy` first and refuse rather than queue: a queued
        second update would run the moment the first finished, which is never
        what a double tap meant.
        """
        async with self.lock:
            self.label = label
            logger.info("[maintenance] started: %s", label)
            try:
                yield self
            finally:
                self.label = ""
                self.quiet_until = time.time() + max(0.0, quiet_secs)
                logger.info(
                    "[maintenance] finished: %s; monitoring quiet for %ds",
                    label,
                    int(quiet_secs),
                )


def get(bot_data: dict) -> Maintenance:
    """The shared instance, created on first use."""
    current = bot_data.get(MAINTENANCE_KEY)
    if not isinstance(current, Maintenance):
        current = Maintenance()
        bot_data[MAINTENANCE_KEY] = current
    return current


def quiet_secs_for(settings) -> int:
    """Configured quiet window, tolerating settings objects without it."""
    return int(getattr(settings, "maintenance_quiet_secs", DEFAULT_QUIET_SECS))


def busy_message(maintenance: Maintenance) -> str:
    what = maintenance.label or "another action"
    return (
        f"{constants.ORANGE_CIRCLE} Busy: <b>{formatting.esc(what)}</b> is still "
        f"running. Nothing was started; try again when it finishes."
    )
