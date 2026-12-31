"""What happened on the rig over the last 30 days, for /history.

Three things are kept, in a file of their own:

* **Hashrate per day**: a running total of 10-minute averages and how many
  were added, never the single readings.
* **Events**: outages and other alerts with their start and end, automatic
  restarts, payouts.
* **When the bot was last alive.** A gap means it was not running: a crash, a
  power cut, a frozen Windows. That becomes an outage of its own.

Separate from ``rigmon_state.json`` because that one is discarded after six
hours, which is exactly when a history is interesting.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path

from rigmon.infra import persistence

HISTORY_FILENAME = "rigmon_history.json"

KEEP_DAYS = 30
# Far beyond a normal month; keeps a miner that drops every minute from
# growing the file without limit.
MAX_EVENTS = 2000

READING_INTERVAL_SECS = 600
# Shorter gaps are a normal restart of the bot, not an outage.
OFFLINE_GAP_SECS = 300

KEY_RIG = "rig"
KEY_PAYOUT = "payout"
PREFIX_MINER = "miner:"
PREFIX_RESTARTED = "restarted:"
PREFIX_START_FAILED = "start-failed:"


@dataclass(frozen=True, slots=True)
class Event:
    """One thing that happened. ``key`` is the incident key, or one from above."""

    key: str
    start: float
    end: float | None = None  # None: still going on.
    value: float | None = None  # XMR, for a payout.

    @property
    def is_outage(self) -> bool:
        """Whether something that should be mining was offline."""
        return self.key in (KEY_RIG, "proxy") or self.key.startswith(PREFIX_MINER)


@dataclass
class History:
    # ISO date -> [total kH/s, number of readings]
    days: dict[str, list[float]] = field(default_factory=dict)
    events: list[Event] = field(default_factory=list)
    since: float | None = None
    last_seen: float | None = None
    last_reading: float = 0.0

    def beat(self, now: float) -> None:
        """Note that the bot is alive, and any gap since it last was."""
        if self.since is None:
            self.since = now
        if self.last_seen is not None and now - self.last_seen >= OFFLINE_GAP_SECS:
            self.add(Event(KEY_RIG, self.last_seen, now))
        self.last_seen = now
        self.prune(now)

    def reading_due(self, now: float) -> bool:
        # A little early is fine: a check every minute never lands exactly.
        # A clock that was set back must not stop the readings.
        return not 0 <= now - self.last_reading < READING_INTERVAL_SECS - 10

    def add_reading(self, khs: float, now: float) -> None:
        day = self.days.setdefault(datetime.fromtimestamp(now).date().isoformat(), [0.0, 0])
        day[0] += khs
        day[1] += 1

    def add(self, event: Event) -> None:
        self.events.append(event)
        del self.events[:-MAX_EVENTS]

    def prune(self, now: float) -> None:
        """Drop everything older than :data:`KEEP_DAYS`, today included."""
        first = datetime.fromtimestamp(now).date() - timedelta(days=KEEP_DAYS - 1)
        for day in [day for day in self.days if day < first.isoformat()]:
            del self.days[day]
        cutoff = _midnight(first)
        self.events = [item for item in self.events if (item.end or item.start) >= cutoff]

    def to_dict(self) -> dict:
        return {
            "days": {
                day: {"total": round(total, 3), "readings": int(count)}
                for day, (total, count) in self.days.items()
            },
            "events": [[e.key, e.start, e.end, e.value] for e in self.events],
            "since": self.since,
            "last_seen": self.last_seen,
            "last_reading": self.last_reading,
        }

    @classmethod
    def from_dict(cls, payload: object) -> History:
        """Rebuild from JSON, dropping anything malformed."""
        restored = cls()
        if not isinstance(payload, dict):
            return restored
        days = payload.get("days")
        for day, raw in days.items() if isinstance(days, dict) else ():
            try:
                date.fromisoformat(day)
                total, count = float(raw["total"]), int(raw["readings"])
            except (TypeError, ValueError, KeyError):
                continue
            if count > 0:
                restored.days[day] = [total, count]
        events = payload.get("events")
        for raw in events if isinstance(events, list) else ():
            try:
                key, start, end, value = raw
                restored.events.append(
                    Event(str(key), float(start), _optional(end), _optional(value))
                )
            except (TypeError, ValueError):
                continue
        for name in ("since", "last_seen"):
            if isinstance(payload.get(name), (int, float)):
                setattr(restored, name, float(payload[name]))
        if isinstance(payload.get("last_reading"), (int, float)):
            restored.last_reading = float(payload["last_reading"])
        return restored


def _optional(value: object) -> float | None:
    return None if value is None else float(value)


def load(home: Path) -> History:
    return History.from_dict(persistence.read_json(home / HISTORY_FILENAME))


def save(home: Path, history: History) -> bool:
    return persistence.write_json(home / HISTORY_FILENAME, history.to_dict())


# --- The report -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Row:
    """One day, or one week when ``first`` and ``last`` differ."""

    first: date
    last: date
    khs: float | None
    outage_secs: float


@dataclass(frozen=True, slots=True)
class Report:
    period_days: int
    rows: list[Row]
    outage_count: int
    outage_secs: float
    ongoing: bool
    events: list[Event]  # Newest first.
    since: date | None  # Set when recording began partway through the period.


def _midnight(day: date) -> float:
    return datetime.combine(day, time.min).timestamp()


def merge_outages(events: list[Event], start: float, end: float) -> list[tuple[float, float]]:
    """Outages within a period; overlapping ones count once."""
    spans = sorted(
        (max(item.start, start), min(end if item.end is None else item.end, end))
        for item in events
        if item.is_outage
    )
    merged: list[tuple[float, float]] = []
    for first, last in spans:
        if last <= first:
            continue
        if merged and first <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], last))
        else:
            merged.append((first, last))
    return merged


def report(history: History, ongoing: list[Event], days: int, now: float) -> Report:
    """Everything /history shows. ``ongoing`` holds the problems still open."""
    today = datetime.fromtimestamp(now).date()
    first = today - timedelta(days=days - 1)
    recorded = datetime.fromtimestamp(history.since or now).date()
    begin = max(first, recorded)

    events = [*history.events, *ongoing]
    start = _midnight(first)
    outages = merge_outages(events, start, now)

    groups: dict[date, list[date]] = {}
    for offset in range((today - begin).days + 1):
        day = begin + timedelta(days=offset)
        # A line per day for a week, a line per calendar week for a month.
        group = day if days <= 7 else day - timedelta(days=day.weekday())
        groups.setdefault(group, []).append(day)

    rows = []
    for members in groups.values():
        readings = [history.days.get(day.isoformat(), (0.0, 0)) for day in members]
        count = sum(item[1] for item in readings)
        opens, closes = _midnight(members[0]), _midnight(members[-1] + timedelta(days=1))
        rows.append(
            Row(
                members[0],
                members[-1],
                sum(item[0] for item in readings) / count if count else None,
                sum(max(0.0, min(b, closes) - max(a, opens)) for a, b in outages),
            )
        )

    return Report(
        period_days=days,
        rows=rows[::-1],
        outage_count=len(outages),
        outage_secs=sum(last - begin_ for begin_, last in outages),
        ongoing=any(item.is_outage for item in ongoing),
        events=sorted(
            (item for item in events if item.end is None or item.end >= start),
            key=lambda item: item.start,
            reverse=True,
        ),
        since=recorded if recorded > first else None,
    )
