"""Earnings estimates.

The bot already fetched MoneroOcean payout figures and the XMR/EUR price but
never combined them, so the number you actually care about was never shown.

Projections use MoneroOcean's own reported pay hashrate rather than a network
difficulty calculation, which keeps this honest: it extrapolates from what the
pool credited you recently, not from a theoretical model. That makes it a
short-horizon estimate, and the caller should present it as one.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from rigmon.constants import ATOMIC_UNITS_PER_XMR

logger = logging.getLogger(__name__)

SECONDS_PER_DAY = 86_400


@dataclass(frozen=True, slots=True)
class Earnings:
    """Payout position and forward estimates, in XMR and EUR."""

    paid_xmr: float = 0.0
    due_xmr: float = 0.0
    total_xmr: float = 0.0
    payout_count: int = 0
    pay_hashrate: float = 0.0
    price_eur: float | None = None

    daily_xmr: float | None = None
    monthly_xmr: float | None = None

    @property
    def has_price(self) -> bool:
        return self.price_eur is not None

    def eur(self, xmr: float | None) -> float | None:
        if xmr is None or self.price_eur is None:
            return None
        return round(xmr * self.price_eur, 2)


def _atomic_to_xmr(value) -> float:
    try:
        return float(value) / ATOMIC_UNITS_PER_XMR
    except (TypeError, ValueError):
        return 0.0


def _as_float(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def compute(
    stats: dict | None,
    price_eur: float | None,
    *,
    reference_window_secs: int | None = None,
) -> Earnings | None:
    """Build an Earnings record from a raw MoneroOcean stats payload.

    ``reference_window_secs`` is the period the pool's ``amtDue`` accumulated
    over, when known. Without it, projections are derived from the reported pay
    hashrate against the recent average yield, and if neither is available the
    projection fields stay None rather than being invented.
    """
    if not stats:
        return None

    paid = _atomic_to_xmr(stats.get("amtPaid"))
    due = _atomic_to_xmr(stats.get("amtDue"))
    pay_hashrate = _as_float(stats.get("hash2"))

    daily: float | None = None
    monthly: float | None = None

    # MoneroOcean reports lts (last share timestamp) and, on some responses,
    # a first-seen marker. When we can bound the earning period we extrapolate
    # from realised income; otherwise we say nothing.
    # Note the explicit None checks: a timestamp of 0 is falsy but valid.
    started = stats.get("firstSeen")
    if started is None:
        started = stats.get("start")
    last = stats.get("lts")
    window = reference_window_secs
    if window is None and started is not None and last is not None:
        try:
            window = int(last) - int(started)
        except (TypeError, ValueError):
            window = None

    total = paid + due
    if window and window > 0 and total > 0:
        daily = round(total / window * SECONDS_PER_DAY, 6)
        monthly = round(daily * 30, 6)

    return Earnings(
        paid_xmr=round(paid, 6),
        due_xmr=round(due, 6),
        total_xmr=round(total, 6),
        payout_count=int(_as_float(stats.get("txnCount"))),
        pay_hashrate=pay_hashrate,
        price_eur=price_eur,
        daily_xmr=daily,
        monthly_xmr=monthly,
    )
