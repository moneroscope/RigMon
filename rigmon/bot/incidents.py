"""Open problems, and the Telegram message that reported each one.

Every problem used to cost two messages: DOWN, then UP. An incident remembers
the message that announced a problem, so the recovery is written into that same
message and the chat shows each problem once, with its outcome.

Sound follows meaning:

* :func:`raise_alert`: something is wrong, or got worse. A new message, with
  sound. Editing would be silent, so an escalation is never only an edit.
* :func:`ease`: still open but milder. Edits the message, no sound.
* :func:`resolve`: over. Edits the message, no sound.

If the message is gone, easing and resolving send a silent message instead, so
an outcome is never lost. Persisted by ``statestore`` with the other state.
A problem that ends is also recorded for /history.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime

from rigmon.bot import clock, formatting, guards, historylog
from rigmon.services import history

INCIDENTS_KEY = "incidents"


@dataclass
class Incident:
    """One open problem."""

    text: str
    opened_at: float
    message_id: int | None = None


@dataclass
class Incidents:
    """Every open problem, by key: ``miner:rig-a``, ``proxy``, ``cpu``..."""

    open: dict[str, Incident] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            key: {
                "text": item.text,
                "opened_at": item.opened_at,
                "message_id": item.message_id,
            }
            for key, item in self.open.items()
        }

    @classmethod
    def from_dict(cls, payload: object) -> Incidents:
        """Rebuild from persisted JSON, dropping anything malformed."""
        restored = cls()
        if not isinstance(payload, dict):
            return restored
        for key, raw in payload.items():
            if not isinstance(raw, dict):
                continue
            text, opened, message_id = (
                raw.get("text"),
                raw.get("opened_at"),
                raw.get("message_id"),
            )
            if not isinstance(text, str) or not isinstance(opened, (int, float)):
                continue
            restored.open[str(key)] = Incident(
                text, float(opened), message_id if isinstance(message_id, int) else None
            )
        return restored


def get(bot_data: dict) -> Incidents:
    """The shared incidents, created on first use."""
    current = bot_data.get(INCIDENTS_KEY)
    if not isinstance(current, Incidents):
        current = Incidents()
        bot_data[INCIDENTS_KEY] = current
    return current


def ongoing(bot_data: dict) -> list[history.Event]:
    """The open problems, as /history and the weekly summary count them."""
    return [history.Event(key, item.opened_at) for key, item in get(bot_data).open.items()]


def discard(bot_data: dict, key: str) -> None:
    """Forget one incident, leaving its message as it is.

    For a problem nobody is following any more, such as an unwatched miner.
    """
    incident = get(bot_data).open.pop(key, None)
    if incident is not None:
        historylog.record(bot_data, key, start=incident.opened_at)


def discard_group(bot_data: dict, prefix: str) -> None:
    """Forget every incident whose key starts with ``prefix``."""
    for key in [key for key in get(bot_data).open if key.startswith(prefix)]:
        discard(bot_data, key)


def period(start: float, end: float) -> str:
    """'4 min · 3:12 AM-3:16 AM', with dates when it crossed midnight."""
    first, last = datetime.fromtimestamp(start), datetime.fromtimestamp(end)
    show = clock.time_of if first.date() == last.date() else clock.day_and_time
    span = formatting.short_duration(end - start)
    return f"{span} · {show(first)}\u2013{show(last)}"


async def raise_alert(
    context, chat_id: int, key: str, text: str, *, since: float | None = None, reply_markup=None
) -> bool:
    """Report a problem, with sound. A repeat for the same key is an escalation:
    the earlier message is marked as superseded and the start time is kept.

    Returns whether the message was delivered.
    """
    items = get(context.bot_data).open
    previous = items.get(key)
    message_id = await guards.notify(context.bot, chat_id, text, reply_markup=reply_markup)
    if previous is not None and previous.message_id is not None:
        await guards.edit_by_id(
            context.bot,
            chat_id,
            previous.message_id,
            f"{previous.text}\n\n<i>See the newer alert below.</i>",
        )
    opened = previous.opened_at if previous is not None else since or time.time()
    items[key] = Incident(text, opened, message_id)
    return message_id is not None


async def _rewrite(context, chat_id: int, incident: Incident | None, text: str) -> int | None:
    """Put ``text`` into the incident's message, or a silent new one."""
    if incident is not None and incident.message_id is not None:
        result = await guards.edit_by_id(context.bot, chat_id, incident.message_id, text)
        if result in (guards.EDIT_OK, guards.EDIT_UNCHANGED):
            return incident.message_id
    return await guards.notify(context.bot, chat_id, text, silent=True)


async def ease(context, chat_id: int, key: str, text: str) -> None:
    """The problem is milder but still open. Silent."""
    items = get(context.bot_data).open
    incident = items.get(key)
    message_id = await _rewrite(context, chat_id, incident, text)
    opened = incident.opened_at if incident is not None else time.time()
    items[key] = Incident(text, opened, message_id)


async def resolve(context, chat_id: int, key: str, text: str) -> None:
    """The problem is over. Silent, with how long it lasted when known."""
    incident = get(context.bot_data).open.pop(key, None)
    if incident is not None:
        historylog.record(context.bot_data, key, start=incident.opened_at)
        text += f"\n<i>{period(incident.opened_at, time.time())}</i>"
    await _rewrite(context, chat_id, incident, text)
