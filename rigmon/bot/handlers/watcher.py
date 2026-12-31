"""Miner monitoring: /watcher plus the recurring check.

Moved from a background thread to PTB's JobQueue. Four defects went with it:

* The old ``execute_watcher`` had its ``try`` *outside* the ``while True``, so
  the first exception killed monitoring permanently. The bot kept answering
  commands, so nothing looked wrong; notifications just stopped. ``retry()``
  re-raising after five attempts made this inevitable rather than unlikely.
* An unreachable API was indistinguishable from "every miner stopped", so a
  transient network blip fired DOWN alerts for every watched rig, then UP
  alerts when it recovered. The API client returns None for transport failure
  and a list for a real answer, and this module holds state on None.
* Each notification built a fresh ``Bot`` and called ``asyncio.run()``, creating
  a new event loop and connection pool per message. The job shares the
  application's bot.
* The thread wrote the watcher INI while handlers read it, with no lock. A
  reader could observe a truncated file mid-write. With the thread gone, the
  race goes with it.

Two more since then:

* A restarted xmrig-proxy reports an empty miner list for a few seconds while
  rigs reconnect. That is a real answer, not a transport failure, so every
  watched rig was reported DOWN and then UP. DOWN now needs
  ``DownAfterChecks`` consecutive misses, and the whole check is skipped
  during and shortly after maintenance (see ``bot/maintenance.py``).
* Remove buttons carried a list index, so a button drawn before the list
  changed removed whichever miner now sat at that index. They carry a short
  hash of the name instead.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from telegram import Update
from telegram.ext import ContextTypes

from rigmon import constants
from rigmon import settings as settings_module
from rigmon.bot import formatting, guards, incidents, jobs, keyboards, maintenance
from rigmon.bot.state import STATE_KEY
from rigmon.bot.statestore import WATCH_STATE_KEY, save_state
from rigmon.infra import ini
from rigmon.services import proxy_api

logger = logging.getLogger(__name__)

JOB_NAME = "watcher"

# Ignore synthetic names the proxy reports for difficulty rather than rigs.
_IGNORED_PREFIXES = ("x+",)


@dataclass
class WatchState:
    """Which watched miners are currently up, and since when.

    Timestamps are wall clock (``time.time``), not ``time.monotonic``. Monotonic
    is the right choice for measuring an interval within one process, but it
    resets at every boot, so it cannot survive the restart this state is
    persisted across.
    """

    online_since: dict[str, float] = field(default_factory=dict)
    # Consecutive checks a miner that was up has been missing. DOWN is only
    # reported once this reaches DownAfterChecks.
    missing: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"online_since": dict(self.online_since), "missing": dict(self.missing)}

    @classmethod
    def from_dict(cls, payload: object) -> WatchState:
        """Rebuild from persisted JSON, dropping anything malformed."""
        if not isinstance(payload, dict):
            return cls()
        raw = payload.get("online_since")
        if not isinstance(raw, dict):
            return cls()
        restored = {
            str(name): float(since)
            for name, since in raw.items()
            if isinstance(since, (int, float))
        }
        raw_missing = payload.get("missing")
        missing = (
            {
                str(name): int(count)
                for name, count in raw_missing.items()
                if isinstance(count, int) and not isinstance(count, bool) and name in restored
            }
            if isinstance(raw_missing, dict)
            else {}
        )
        return cls(online_since=restored, missing=missing)


# --- Config access ----------------------------------------------------------

def is_active() -> bool:
    return ini.read_bool(settings_module.WATCHER_CONFIG, "WatcherActive", "Active", False)


def set_active(active: bool) -> None:
    ini.set_value(settings_module.WATCHER_CONFIG, "WatcherActive", "Active", str(active))


def check_interval_secs() -> int:
    return max(
        30,
        ini.read_int(
            settings_module.WATCHER_CONFIG,
            "WatcherActive",
            "CheckIntervalSecs",
            settings_module.DEFAULT_CHECK_INTERVAL_SECS,
        ),
    )


DEFAULT_DOWN_AFTER_CHECKS = 2


def down_after_checks() -> int:
    """Consecutive misses before a miner is reported DOWN. Read live."""
    return max(
        1,
        ini.read_int(
            settings_module.WATCHER_CONFIG,
            "WatcherActive",
            "DownAfterChecks",
            DEFAULT_DOWN_AFTER_CHECKS,
        ),
    )


def find_by_key(watched: list[str], key: str) -> str | None:
    """The watched name a Remove button refers to, or None if it is gone."""
    for name in watched:
        if keyboards.watch_key(name) == key:
            return name
    return None


def watched_miners() -> list[str]:
    return ini.read_list(settings_module.WATCHER_CONFIG, "MinersToWatch", "Miners")


def add_watched(name: str) -> bool:
    return ini.append_value(
        settings_module.WATCHER_CONFIG, "MinersToWatch", "Miners", name
    )


def remove_watched(name: str) -> bool:
    return ini.remove_value(
        settings_module.WATCHER_CONFIG, "MinersToWatch", "Miners", name
    )


# --- Core logic (pure, unit-testable) ---------------------------------------

def active_names(miners: list) -> set[str]:
    """Collect user and rig_id values from active miners, filtered and deduped."""
    names: set[str] = set()
    for miner in miners:
        for candidate in (miner.user, miner.rig_id):
            if not candidate:
                continue
            if candidate.startswith(_IGNORED_PREFIXES):
                continue
            names.add(candidate)
    return names


def watched_summary(miners: list, watched: list[str]) -> tuple[int, list[str], float]:
    """(number online, names offline, kH/s online) for the watched names.

    Uses the same matching as the alerts, so /miners and a DOWN message agree
    on who is mining. Several connections of one worker share its hashrate,
    which is counted once.
    """
    # Lower-case for matching; the configured spelling is what gets shown.
    wanted = {name.lower(): name for name in watched}
    up: set[str] = set()
    hashrates: dict[str, float] = {}
    for miner in miners:
        matched = wanted.keys() & {name.lower() for name in active_names([miner])}
        if matched:
            up |= matched
            hashrates[miner.stats.name or miner.miner_id] = miner.stats.hashrate_10m
    offline = [name for key, name in wanted.items() if key not in up]
    return len(up), offline, sum(hashrates.values())


def diff(
    state: WatchState,
    watched: list[str],
    active: set[str],
    now: float,
    down_after: int = 1,
) -> tuple[list[str], list[tuple[str, float]]]:
    """Compute (came up, went down) for the watched list.

    Matching is case-insensitive, but the configured spelling is what gets
    reported. Returns down entries as (name, seconds mining).

    A miner that was up is reported DOWN only after ``down_after`` consecutive
    misses. Reappearing inside that window resets the count and says nothing,
    so a proxy restart does not produce a DOWN/UP pair per rig.

    ``now`` is a wall-clock timestamp so the state can be persisted; see
    :class:`WatchState`.
    """
    active_lower = {name.lower() for name in active}
    came_up: list[str] = []
    went_down: list[tuple[str, float]] = []
    threshold = max(1, down_after)

    for name in watched:
        is_up = name.lower() in active_lower
        was_up = name in state.online_since

        if is_up:
            state.missing.pop(name, None)
            if not was_up:
                state.online_since[name] = now
                came_up.append(name)
        elif was_up:
            misses = state.missing.get(name, 0) + 1
            if misses >= threshold:
                started = state.online_since.pop(name)
                state.missing.pop(name, None)
                went_down.append((name, now - started))
            else:
                state.missing[name] = misses

    # Drop entries for miners no longer in the watch list.
    watched_set = set(watched)
    for stale in set(state.online_since) - watched_set:
        state.online_since.pop(stale, None)
    for stale in set(state.missing) - watched_set:
        state.missing.pop(stale, None)

    return came_up, went_down


INCIDENT_PREFIX = "miner:"


def _incident_key(name: str) -> str:
    return f"{INCIDENT_PREFIX}{name}"


# --- The recurring job ------------------------------------------------------

async def tick(context: ContextTypes.DEFAULT_TYPE) -> None:
    """One monitoring pass. Exceptions are contained so the job survives."""
    try:
        if not is_active():
            return

        watched = watched_miners()
        if not watched:
            return

        rig_state = context.bot_data.get(STATE_KEY)
        if rig_state is None:
            return

        window = maintenance.get(context.bot_data)
        if window.quiet():
            # Miners drop and reconnect while processes restart. Reacting now
            # would report every rig DOWN and then UP again.
            logger.info("[watcher] maintenance in progress or just finished; holding state")
            return

        miners = await proxy_api.fetch_miners(rig_state)
        if miners is None:
            # Transport failure. Hold state rather than reporting everything down.
            logger.warning("[watcher] proxy unreachable; holding state")
            return

        state: WatchState = context.bot_data.setdefault(WATCH_STATE_KEY, WatchState())
        missing_before = dict(state.missing)
        came_up, went_down = diff(
            state, watched, active_names(miners), time.time(), down_after_checks()
        )

        chat_id = rig_state.settings.telegram_id
        open_incidents = incidents.get(context.bot_data).open
        for name in came_up:
            label = f"{constants.GREEN_CIRCLE} <b>{formatting.esc(name)}</b>"
            if _incident_key(name) in open_incidents:
                await incidents.resolve(
                    context, chat_id, _incident_key(name), f"{label} recovered"
                )
            else:
                # Seen for the first time: news, not the end of a problem.
                await guards.notify(context.bot, chat_id, f"{label} UP", silent=True)
        # A miner is only reported after several missed checks, so the outage
        # began that much earlier.
        since = time.time() - (down_after_checks() - 1) * check_interval_secs()
        for name, elapsed in went_down:
            await incidents.raise_alert(
                context,
                chat_id,
                _incident_key(name),
                f"{constants.RED_CIRCLE} <b>{formatting.esc(name)}</b> DOWN\n"
                f"<b>Was mining for:</b> {formatting.short_duration(elapsed)}",
                since=since,
            )

        # Persist only when something changed, to avoid rewriting the file
        # every interval for no reason.
        if came_up or went_down or state.missing != missing_before:
            save_state(context.bot_data)
    except Exception:
        logger.exception("[watcher] tick failed; the job continues")


def schedule(application) -> None:
    """Register the recurring job. Called from the application builder."""
    interval = check_interval_secs()
    application.job_queue.run_repeating(
        tick, interval=interval, first=15, name=JOB_NAME, job_kwargs=jobs.job_kwargs()
    )
    logger.info("Watcher job scheduled every %d seconds", interval)


# --- Command handlers -------------------------------------------------------

AWAITING_NAME_KEY = "awaiting_watch_name"


async def _menu(context: ContextTypes.DEFAULT_TYPE, note: str = ""):
    """The /watcher message and its buttons, with an optional note on top."""
    watched = watched_miners()
    miners = await proxy_api.fetch_miners(context.bot_data[STATE_KEY]) if watched else []
    if miners is None:
        states = [(name, None) for name in watched]
    else:
        _, offline, _ = watched_summary(miners, watched)
        gone = {name.lower() for name in offline}
        states = [(name, name.lower() not in gone) for name in watched]
    body = formatting.monitoring_message(
        states,
        active=is_active(),
        interval_secs=check_interval_secs(),
        down_after=down_after_checks(),
    )
    markup = keyboards.watcher_menu(currently_active=is_active(), has_miners=bool(watched))
    return (f"{note}\n\n{body}" if note else body), markup


async def watcher_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/watcher — turn monitoring on or off, add and remove miners."""
    context.user_data.pop(AWAITING_NAME_KEY, None)
    body, markup = await _menu(context)
    await guards.reply(update, context, body, reply_markup=markup)


async def on_watcher_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Turn on or off, refresh, add and remove."""
    query = update.callback_query
    if query is None or query.data is None:
        return
    in_time = await guards.acknowledge(query)

    parts = query.data.split(":")
    action = parts[1] if len(parts) > 1 else ""

    if action == keyboards.CANCEL:
        context.user_data.pop(AWAITING_NAME_KEY, None)
        await guards.edit(query, context, "Closed.")
        return

    if not in_time:
        await guards.reject_late_press(update, context)
        return

    if action == "menu":
        await _refresh(query, context)
        return

    if action == "remove":
        watched = tuple(watched_miners())
        if not watched:
            await _refresh(query, context)
            return
        await guards.edit(
            query,
            context,
            f"{formatting.title('Remove a miner')}\n\nIt is no longer monitored, and "
            "you get no alerts about it. The miner itself keeps running.",
            reply_markup=keyboards.watcher_remove_menu(watched),
        )
        return

    if action in {"enable", "disable"}:
        enable = action == "enable"
        set_active(enable)
        # Reset tracking so re-enabling does not fire DOWN for miners that
        # stopped while monitoring was off.
        context.bot_data[WATCH_STATE_KEY] = WatchState()
        incidents.discard_group(context.bot_data, INCIDENT_PREFIX)
        save_state(context.bot_data)
        await _refresh(query, context)
        return

    if action == "add":
        context.user_data[AWAITING_NAME_KEY] = True
        await guards.edit(
            query,
            context,
            f"{formatting.title('Add a miner')}\n\n"
            "Send me the name of the miner to monitor. "
            "It is matched case-insensitively against both the pool user and "
            "the rig ID reported by xmrig-proxy. Run /miners to see the exact "
            "names in use.",
            reply_markup=keyboards.watcher_add_cancel(),
        )
        return

    if action == "rm":
        key = parts[2] if len(parts) > 2 else ""
        name = find_by_key(watched_miners(), key)
        if name is None:
            # The list changed after this button was drawn. Removing by
            # position here would drop whichever miner now sits there.
            await _refresh(
                query,
                context,
                note=f"{constants.ORANGE_CIRCLE} That miner is no longer on the "
                "list. Nothing was removed.",
            )
            return
        remove_watched(name)
        incidents.discard(context.bot_data, _incident_key(name))
        state: WatchState | None = context.bot_data.get(WATCH_STATE_KEY)
        if state:
            state.online_since.pop(name, None)
            state.missing.pop(name, None)
            save_state(context.bot_data)
        await _refresh(query, context, note=f"Removed <b>{formatting.esc(name)}</b>.")
        return


async def _refresh(query, context, note: str = "") -> None:
    body, markup = await _menu(context, note)
    await guards.edit(query, context, body, reply_markup=markup)


async def on_name_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Capture the miner name typed after pressing Add.

    A plain message handler rather than a ConversationHandler: one boolean in
    user_data is enough, and it cannot leave the operator stuck in a state
    they have to /cancel out of.
    """
    if not context.user_data.get(AWAITING_NAME_KEY):
        return
    if update.message is None or not update.message.text:
        return

    context.user_data.pop(AWAITING_NAME_KEY, None)
    name = update.message.text.strip()
    if not name:
        await guards.send(update, context, "That name was empty. Nothing was added.")
        return

    added = add_watched(name)
    note = (
        f"{constants.GREEN_CIRCLE} Now monitoring <b>{formatting.esc(name)}</b>."
        if added
        else f"<b>{formatting.esc(name)}</b> was already on the list."
    )
    body, markup = await _menu(context, note)
    await guards.reply(update, context, body, reply_markup=markup)


async def watch_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/watch <name> — monitor a miner."""
    if not context.args:
        await guards.send(update, context, "Usage: /watch &lt;miner name&gt;")
        return
    name = " ".join(context.args).strip()
    added = add_watched(name)
    await guards.send(
        update,
        context,
        f"Now monitoring <b>{formatting.esc(name)}</b>."
        if added
        else f"<b>{formatting.esc(name)}</b> was already on the list.",
    )


async def watch_remove(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/unwatch <name> — stop monitoring a miner."""
    if not context.args:
        await guards.send(update, context, "Usage: /unwatch &lt;miner name&gt;")
        return
    name = " ".join(context.args).strip()
    removed = remove_watched(name)
    if removed:
        incidents.discard(context.bot_data, _incident_key(name))
        state: WatchState | None = context.bot_data.get(WATCH_STATE_KEY)
        if state:
            state.online_since.pop(name, None)
            state.missing.pop(name, None)
            save_state(context.bot_data)
    await guards.send(
        update,
        context,
        f"No longer monitoring <b>{formatting.esc(name)}</b>."
        if removed
        else f"<b>{formatting.esc(name)}</b> is not on the list.",
    )
