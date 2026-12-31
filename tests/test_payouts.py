"""Payout detection and the payout job."""

from __future__ import annotations

import pytest

from rigmon.bot import formatting, statestore
from rigmon.bot.handlers import payouts as payout_handler
from rigmon.services import payouts
from rigmon.services.payouts import PayoutState
from tests.fakes import FakeContext, make_settings

XMR = 1_000_000_000_000
WALLET = payouts.wallet_tag("4" + "A" * 94)


def stats(paid_xmr: float, count: int | None = None) -> dict:
    payload = {"amtPaid": int(paid_xmr * XMR)}
    if count is not None:
        payload["txnCount"] = count
    return payload


@pytest.fixture
def state():
    return PayoutState()


# --- Detection ---------------------------------------------------------------

def test_the_first_reading_is_only_a_baseline(state):
    """Never announce the whole payout history as one payout."""
    assert payouts.evaluate(state, stats(1.5, 10), WALLET) is None
    assert state.paid_atomic == int(1.5 * XMR)


def test_an_increase_is_a_payout_of_the_difference(state):
    payouts.evaluate(state, stats(1.5, 10), WALLET)
    payout = payouts.evaluate(state, stats(1.5123, 11), WALLET)
    assert payout is not None
    assert payout.amount_xmr == pytest.approx(0.0123)
    assert payout.total_paid_xmr == pytest.approx(1.5123)
    assert payout.transactions == 1
    assert payout.payout_number == 11


def test_no_change_is_silent(state):
    payouts.evaluate(state, stats(1.5, 10), WALLET)
    assert payouts.evaluate(state, stats(1.5, 10), WALLET) is None


def test_it_is_announced_once(state):
    payouts.evaluate(state, stats(1.0, 1), WALLET)
    assert payouts.evaluate(state, stats(2.0, 2), WALLET) is not None
    assert payouts.evaluate(state, stats(2.0, 2), WALLET) is None


def test_several_payments_between_checks_are_summed(state):
    payouts.evaluate(state, stats(1.0, 1), WALLET)
    payout = payouts.evaluate(state, stats(1.3, 4), WALLET)
    assert payout.amount_xmr == pytest.approx(0.3)
    assert payout.transactions == 3


def test_a_wallet_change_starts_a_new_baseline(state):
    payouts.evaluate(state, stats(1.0, 1), WALLET)
    other = payouts.wallet_tag("4" + "B" * 94)
    assert payouts.evaluate(state, stats(50.0, 99), other) is None
    assert state.wallet == other


def test_a_total_that_goes_down_starts_a_new_baseline(state):
    payouts.evaluate(state, stats(5.0, 5), WALLET)
    assert payouts.evaluate(state, stats(1.0, 1), WALLET) is None
    assert payouts.evaluate(state, stats(1.2, 2), WALLET).amount_xmr == pytest.approx(0.2)


@pytest.mark.parametrize("payload", [None, {}, {"amtPaid": "lots"}, {"amtPaid": True}, []])
def test_unusable_payloads_change_nothing(state, payload):
    payouts.evaluate(state, stats(1.0, 1), WALLET)
    before = state.to_dict()
    assert payouts.evaluate(state, payload, WALLET) is None
    assert state.to_dict() == before


def test_a_missing_transaction_count_still_reports_the_amount(state):
    payouts.evaluate(state, stats(1.0), WALLET)
    payout = payouts.evaluate(state, stats(1.1), WALLET)
    assert payout.amount_xmr == pytest.approx(0.1)
    assert payout.transactions is None


def test_state_round_trips(state):
    payouts.evaluate(state, stats(1.0, 3), WALLET)
    assert PayoutState.from_dict(state.to_dict()) == state


@pytest.mark.parametrize("payload", [None, "x", {"paid_atomic": "1"}, {"txn_count": True}])
def test_malformed_state_is_tolerated(payload):
    assert isinstance(PayoutState.from_dict(payload), PayoutState)


def test_the_wallet_is_not_stored_in_clear():
    address = "4" + "A" * 94
    assert address not in payouts.wallet_tag(address)
    assert len(payouts.wallet_tag(address)) == 12


# --- Message -----------------------------------------------------------------

def test_message_shows_amount_eur_and_total():
    payout = payouts.Payout(
        amount_xmr=0.02, total_paid_xmr=1.52, transactions=1, payout_number=11
    )
    text = formatting.payout_message(payout, 150.0)
    assert "0.02000 XMR" in text
    assert "3.00 €" in text
    assert "1.52000 XMR" in text
    assert "228.00 €" in text
    assert "Payout number:</b> 11" in text
    assert "Payments in this period" not in text


def test_message_without_a_price_still_shows_xmr():
    payout = payouts.Payout(amount_xmr=0.5, total_paid_xmr=2.0, transactions=3)
    text = formatting.payout_message(payout, None)
    assert "0.50000 XMR" in text
    assert "€" not in text
    assert "Payments in this period" in text


# --- The job -------------------------------------------------------------------

@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path, wallet="4" + "A" * 94)


@pytest.mark.asyncio
async def test_the_job_announces_a_payout_after_the_baseline(settings, monkeypatch):
    readings = iter([stats(1.0, 1), stats(1.25, 2)])

    async def fake_stats(_settings):
        return next(readings)

    async def fake_price():
        return 100.0

    monkeypatch.setattr(payout_handler.moneroocean, "get_raw_stats", fake_stats)
    monkeypatch.setattr(payout_handler.price, "get_monero_price_eur", fake_price)

    context = FakeContext(settings)
    await payout_handler.tick(context)
    assert context.bot.sent == []

    await payout_handler.tick(context)
    assert len(context.bot.sent) == 1
    assert "Payout received" in context.bot.sent[0]
    assert "0.25000 XMR" in context.bot.sent[0]
    assert "25.00 €" in context.bot.sent[0]


@pytest.mark.asyncio
async def test_the_job_is_silent_when_the_pool_is_unreachable(settings, monkeypatch):
    async def unreachable(_settings):
        return None

    monkeypatch.setattr(payout_handler.moneroocean, "get_raw_stats", unreachable)
    context = FakeContext(settings)
    await payout_handler.tick(context)
    assert context.bot.sent == []
    assert statestore.payout_state(context.bot_data).paid_atomic is None


@pytest.mark.asyncio
async def test_the_job_does_nothing_when_disabled(tmp_path, monkeypatch):
    called: list[bool] = []

    async def fake_stats(_settings):
        called.append(True)
        return stats(1.0, 1)

    monkeypatch.setattr(payout_handler.moneroocean, "get_raw_stats", fake_stats)
    context = FakeContext(make_settings(tmp_path, payout_alerts=False))
    await payout_handler.tick(context)
    assert called == []
