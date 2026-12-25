"""Earnings computation tests."""

from __future__ import annotations

from rigmon.constants import ATOMIC_UNITS_PER_XMR
from rigmon.services import earnings


def payload(**overrides):
    base = {
        "amtPaid": int(2.5 * ATOMIC_UNITS_PER_XMR),
        "amtDue": int(0.25 * ATOMIC_UNITS_PER_XMR),
        "txnCount": 7,
        "hash2": 15_000,
    }
    base.update(overrides)
    return base


def test_returns_none_without_stats():
    assert earnings.compute(None, 150.0) is None
    assert earnings.compute({}, 150.0) is None


def test_converts_atomic_units_to_xmr():
    record = earnings.compute(payload(), None)
    assert record.paid_xmr == 2.5
    assert record.due_xmr == 0.25
    assert record.total_xmr == 2.75


def test_eur_conversion_uses_the_supplied_price():
    record = earnings.compute(payload(), 150.0)
    assert record.has_price is True
    assert record.eur(2.0) == 300.0


def test_eur_is_none_without_a_price():
    record = earnings.compute(payload(), None)
    assert record.has_price is False
    assert record.eur(2.0) is None


def test_projections_are_omitted_without_a_time_window():
    """Better to say nothing than to invent a number."""
    record = earnings.compute(payload(), 150.0)
    assert record.daily_xmr is None
    assert record.monthly_xmr is None


def test_projections_are_derived_from_realised_earnings():
    record = earnings.compute(
        payload(amtPaid=0, amtDue=int(1.0 * ATOMIC_UNITS_PER_XMR)),
        150.0,
        reference_window_secs=earnings.SECONDS_PER_DAY * 10,
    )
    assert record.daily_xmr == 0.1
    assert record.monthly_xmr == 3.0


def test_window_is_inferred_from_pool_timestamps():
    record = earnings.compute(
        payload(amtPaid=0, amtDue=int(2.0 * ATOMIC_UNITS_PER_XMR),
                firstSeen=0, lts=earnings.SECONDS_PER_DAY * 4),
        None,
    )
    assert record.daily_xmr == 0.5


def test_garbage_values_do_not_raise():
    record = earnings.compute(
        {"amtPaid": "nonsense", "amtDue": None, "txnCount": "x", "hash2": []}, 150.0
    )
    assert record.paid_xmr == 0.0
    assert record.due_xmr == 0.0
    assert record.payout_count == 0
