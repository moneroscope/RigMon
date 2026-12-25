"""Detecting MoneroOcean payouts.

MoneroOcean's wallet stats carry ``amtPaid``, the total ever paid in atomic
units, and ``txnCount``, the number of payout transactions. /earnings already
fetches them. When the total goes up, a payout has arrived, and the
difference is its amount. No extra endpoint, and no reliance on the shape of
the pool's payment-history response.

Pure, like the alarm state machines: it takes the previous state and a stats
payload and returns what to announce.

Rules:

* The first reading only records a baseline. Announcing your entire payout
  history as one "payout" on first start would be wrong.
* A change of wallet starts a new baseline too, for the same reason.
* A total that goes *down* — the pool reset its counters, or answered for a
  different wallet — starts a new baseline rather than reporting a negative
  payout.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass

from rigmon.constants import ATOMIC_UNITS_PER_XMR

logger = logging.getLogger(__name__)


def wallet_tag(wallet: str) -> str:
    """A short fingerprint of the wallet, so state can tell a wallet change
    apart without storing the address itself."""
    return hashlib.sha256(wallet.encode("utf-8")).hexdigest()[:12]


def _atomic(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


@dataclass
class PayoutState:
    """Last seen totals. Persisted, so a restart does not re-announce."""

    paid_atomic: int | None = None
    txn_count: int | None = None
    wallet: str = ""

    def to_dict(self) -> dict:
        return {
            "paid_atomic": self.paid_atomic,
            "txn_count": self.txn_count,
            "wallet": self.wallet,
        }

    @classmethod
    def from_dict(cls, payload: object) -> PayoutState:
        if not isinstance(payload, dict):
            return cls()
        paid = payload.get("paid_atomic")
        count = payload.get("txn_count")
        wallet = payload.get("wallet")
        return cls(
            paid_atomic=paid if isinstance(paid, int) and not isinstance(paid, bool) else None,
            txn_count=count if isinstance(count, int) and not isinstance(count, bool) else None,
            wallet=wallet if isinstance(wallet, str) else "",
        )


@dataclass(frozen=True, slots=True)
class Payout:
    """One announcement."""

    amount_xmr: float
    total_paid_xmr: float
    # How many payout transactions this covers, when the pool says. More than
    # one means several arrived between two checks.
    transactions: int | None = None
    # The running count, i.e. "payout number N".
    payout_number: int | None = None


def evaluate(state: PayoutState, stats: dict | None, wallet: str) -> Payout | None:
    """Advance the state and return a payout to announce, if there is one."""
    if not isinstance(stats, dict):
        return None
    paid = _atomic(stats.get("amtPaid"))
    if paid is None:
        return None
    count = _atomic(stats.get("txnCount"))

    if state.paid_atomic is None or state.wallet != wallet:
        if state.paid_atomic is not None:
            logger.info("[payouts] wallet changed; starting a new baseline")
        state.paid_atomic, state.txn_count, state.wallet = paid, count, wallet
        return None

    if paid < state.paid_atomic:
        logger.warning(
            "[payouts] total paid went down (%d -> %d atomic units); starting a "
            "new baseline",
            state.paid_atomic,
            paid,
        )
        state.paid_atomic, state.txn_count = paid, count
        return None

    if paid == state.paid_atomic:
        if count is not None:
            state.txn_count = count
        return None

    delta = paid - state.paid_atomic
    transactions = None
    if count is not None and state.txn_count is not None and count > state.txn_count:
        transactions = count - state.txn_count

    state.paid_atomic, state.txn_count = paid, count
    return Payout(
        amount_xmr=round(delta / ATOMIC_UNITS_PER_XMR, 6),
        total_paid_xmr=round(paid / ATOMIC_UNITS_PER_XMR, 6),
        transactions=transactions,
        payout_number=count,
    )
