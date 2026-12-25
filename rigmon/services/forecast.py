"""Earnings forecasts: how much per day, and how long until an amount.

/earnings projects only from the pool's own history, which MoneroOcean often
does not report, so it frequently says "not enough history". This works from
the first minute instead:

    XMR per day = hashrate x 86,400 / network difficulty x block reward

Your 24-hour hashrate comes from xmrig-proxy, the difficulty from your own
monerod, and the reward is Monero's fixed tail emission of 0.6 XMR. The
result is what the network pays for your hashrate on average. Pool fees and
transaction fees are left out, and both are small.

Fallbacks, in order: the pool's reported hashrate against the same
difficulty, then the pool's realised earnings rate.

Pure functions only, so the arithmetic is testable without a network.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

SECONDS_PER_DAY = 86_400
# Monero's tail emission, in force since 2022: every block pays at least this.
BLOCK_REWARD_XMR = 0.6
# Above this, an amount is almost certainly a typo, not a target.
MAX_AMOUNT_XMR = 1_000_000

SOURCE_PROXY = "proxy"
SOURCE_POOL = "pool"
SOURCE_REALISED = "realised"


def parse_amount(text: str) -> float | None:
    """Read an XMR amount as typed: "5.325", "5,325", "5.325 XMR", "5.325xmr".

    A comma is accepted as the decimal separator, since that is how many
    keyboards type it. Returns None for anything that is not a sensible
    positive amount.
    """
    cleaned = text.strip().lower().replace("xmr", "").strip().replace(",", ".")
    if not cleaned or cleaned.count(".") > 1:
        return None
    try:
        amount = float(cleaned)
    except ValueError:
        return None
    if not math.isfinite(amount) or amount <= 0 or amount > MAX_AMOUNT_XMR:
        return None
    return amount


def difficulty_from(payload: object) -> int | None:
    """A positive integer difficulty from a stats payload, or None."""
    if not isinstance(payload, dict):
        return None
    value = payload.get("difficulty")
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def hashrate_from_pool(payload: object) -> float | None:
    """The pool's view of your hashrate in H/s: pay hashrate, else raw."""
    if not isinstance(payload, dict):
        return None
    for key in ("hash2", "hash"):
        value = payload.get(key)
        if isinstance(value, bool):
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if number > 0:
            return number
    return None


def network_daily_xmr(
    hashrate_hs: float | None,
    difficulty: int | None,
    reward_xmr: float = BLOCK_REWARD_XMR,
) -> float | None:
    """Expected XMR per day for a hashrate, or None if either input is missing."""
    if not hashrate_hs or not difficulty or hashrate_hs <= 0 or difficulty <= 0:
        return None
    return hashrate_hs * SECONDS_PER_DAY / difficulty * reward_xmr


@dataclass(frozen=True, slots=True)
class Rate:
    daily_xmr: float
    source: str
    hashrate_hs: float | None = None
    difficulty: int | None = None

    @property
    def weekly_xmr(self) -> float:
        return self.daily_xmr * 7

    @property
    def monthly_xmr(self) -> float:
        return self.daily_xmr * 30

    @property
    def yearly_xmr(self) -> float:
        return self.daily_xmr * 365


def choose_rate(
    *,
    proxy_hashrate_hs: float | None,
    pool_hashrate_hs: float | None,
    difficulty: int | None,
    realised_daily_xmr: float | None,
) -> Rate | None:
    """The best available rate, preferring what this rig actually measures."""
    for hashrate, source in (
        (proxy_hashrate_hs, SOURCE_PROXY),
        (pool_hashrate_hs, SOURCE_POOL),
    ):
        daily = network_daily_xmr(hashrate, difficulty)
        if daily:
            return Rate(daily, source, hashrate, difficulty)
    if realised_daily_xmr and realised_daily_xmr > 0:
        return Rate(realised_daily_xmr, SOURCE_REALISED)
    return None


@dataclass(frozen=True, slots=True)
class Target:
    """How long an amount takes, two ways."""

    amount_xmr: float
    # Mining this amount from now, starting from zero.
    days_to_mine: float
    # Until the running total (paid + unpaid) reaches it. None if the total is
    # unknown; 0 if it is already there.
    days_to_total: float | None
    current_total_xmr: float | None


def target(amount_xmr: float, rate: Rate, current_total_xmr: float | None) -> Target:
    days_to_mine = amount_xmr / rate.daily_xmr
    if current_total_xmr is None:
        days_to_total = None
    else:
        remaining = amount_xmr - current_total_xmr
        days_to_total = max(0.0, remaining / rate.daily_xmr)
    return Target(amount_xmr, days_to_mine, days_to_total, current_total_xmr)


def eta(days: float, now: datetime | None = None) -> datetime | None:
    """The date ``days`` from now, or None when it is unreasonably far off."""
    if days > 365 * 200:
        return None
    return (now or datetime.now()) + timedelta(days=days)


def describe_duration(days: float) -> str:
    """'5 hours', '12 days', '95 days (~3 months)', '1,292 days (~3.5 years)'."""
    if days <= 0:
        return "now"
    if days < 1:
        hours = max(1, round(days * 24))
        return f"{hours} hour" + ("s" if hours != 1 else "")
    whole = round(days)
    text = f"{whole:,} day" + ("s" if whole != 1 else "")
    if days >= 365:
        text += f" (~{days / 365:.1f} years)"
    elif days >= 60:
        text += f" (~{days / 30:.0f} months)"
    return text
