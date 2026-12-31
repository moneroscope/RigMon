"""How times and dates look in messages: '2:20 PM' and 'Jan 31', or '14:20'
and '31.01.'.

One setting for the whole bot, ``[MainConfig] TimeFormat``, applied at start.
The log always uses 24 hours.
"""

from __future__ import annotations

from datetime import date, datetime

# Not strftime's %b, which follows the language of Windows.
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

_twelve_hour = True


def use(*, twelve_hour: bool) -> None:
    global _twelve_hour
    _twelve_hour = twelve_hour


def clock(hour: int, minute: int, second: int | None = None) -> str:
    """'2:20 PM' or '14:20', with seconds when given."""
    rest = f"{minute:02d}" if second is None else f"{minute:02d}:{second:02d}"
    if not _twelve_hour:
        return f"{hour:02d}:{rest}"
    return f"{(hour - 1) % 12 + 1}:{rest} {'AM' if hour < 12 else 'PM'}"


def time_of(moment: datetime, *, seconds: bool = False) -> str:
    return clock(moment.hour, moment.minute, moment.second if seconds else None)


def day(moment: date) -> str:
    """'Jan 31' or '31.01.'."""
    if _twelve_hour:
        return f"{MONTHS[moment.month - 1]} {moment.day}"
    return f"{moment:%d.%m.}"


def day_and_time(moment: datetime) -> str:
    return f"{day(moment)} {time_of(moment)}"
