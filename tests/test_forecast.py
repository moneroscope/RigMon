"""/forecast: the arithmetic, the amount parsing, and the command."""

from __future__ import annotations

import pytest

from rigmon.bot import formatting
from rigmon.bot.handlers import stats as stats_handler
from rigmon.domain.models import NodeInfo, RigSummary
from rigmon.services import forecast
from tests.fakes import FakeContext, FakeMessage, FakeUpdate, make_settings

XMR = 1_000_000_000_000


# --- Parsing the typed amount ------------------------------------------------

@pytest.mark.parametrize(
    "text,expected",
    [
        ("5.325", 5.325),
        ("5,325", 5.325),
        ("5.325 XMR", 5.325),
        ("5.325xmr", 5.325),
        ("  0.5 ", 0.5),
        ("12", 12.0),
    ],
)
def test_amounts_are_read_as_typed(text, expected):
    assert forecast.parse_amount(text) == pytest.approx(expected)


@pytest.mark.parametrize("text", ["", "abc", "-1", "0", "1.2.3", "nan", "inf", "5000000"])
def test_nonsense_amounts_are_rejected(text):
    assert forecast.parse_amount(text) is None


# --- The rate ------------------------------------------------------------------

def test_network_rate_formula():
    # 10 kH/s at difficulty 300 G: 10,000 x 86,400 / 300e9 x 0.6 XMR per day.
    daily = forecast.network_daily_xmr(10_000, 300 * 10**9)
    assert daily == pytest.approx(10_000 * 86_400 / (300 * 10**9) * 0.6)
    assert daily == pytest.approx(0.001728)


@pytest.mark.parametrize("hashrate,difficulty", [(0, 1), (None, 1), (1, 0), (1, None)])
def test_no_rate_without_both_inputs(hashrate, difficulty):
    assert forecast.network_daily_xmr(hashrate, difficulty) is None


def test_the_proxy_hashrate_is_preferred():
    rate = forecast.choose_rate(
        proxy_hashrate_hs=10_000,
        pool_hashrate_hs=50_000,
        difficulty=300 * 10**9,
        realised_daily_xmr=9.9,
    )
    assert rate.source == forecast.SOURCE_PROXY
    assert rate.hashrate_hs == 10_000


def test_falls_back_to_the_pool_hashrate_then_realised_earnings():
    pool = forecast.choose_rate(
        proxy_hashrate_hs=None, pool_hashrate_hs=50_000, difficulty=300 * 10**9,
        realised_daily_xmr=0.01,
    )
    assert pool.source == forecast.SOURCE_POOL

    realised = forecast.choose_rate(
        proxy_hashrate_hs=10_000, pool_hashrate_hs=None, difficulty=None,
        realised_daily_xmr=0.01,
    )
    assert realised.source == forecast.SOURCE_REALISED
    assert realised.daily_xmr == 0.01


def test_no_rate_at_all():
    assert forecast.choose_rate(
        proxy_hashrate_hs=None, pool_hashrate_hs=None, difficulty=None,
        realised_daily_xmr=None,
    ) is None


def test_period_totals():
    rate = forecast.Rate(daily_xmr=0.01, source="proxy")
    assert rate.weekly_xmr == pytest.approx(0.07)
    assert rate.monthly_xmr == pytest.approx(0.3)
    assert rate.yearly_xmr == pytest.approx(3.65)


# --- Targets ---------------------------------------------------------------------

def test_target_both_ways():
    rate = forecast.Rate(daily_xmr=0.01, source="proxy")
    goal = forecast.target(5.325, rate, current_total_xmr=1.325)
    assert goal.days_to_mine == pytest.approx(532.5)
    assert goal.days_to_total == pytest.approx(400.0)


def test_a_target_already_reached():
    rate = forecast.Rate(daily_xmr=0.01, source="proxy")
    goal = forecast.target(1.0, rate, current_total_xmr=2.0)
    assert goal.days_to_total == 0


def test_a_target_without_a_known_total():
    rate = forecast.Rate(daily_xmr=0.01, source="proxy")
    assert forecast.target(1.0, rate, current_total_xmr=None).days_to_total is None


@pytest.mark.parametrize(
    "days,text",
    [
        (0, "now"),
        (0.2, "5 hours"),
        (1, "1 day"),
        (12.4, "12 days"),
        (95, "95 days (~3 months)"),
        (1292, "1,292 days (~3.5 years)"),
    ],
)
def test_durations_read_naturally(days, text):
    assert forecast.describe_duration(days) == text


# --- The message -------------------------------------------------------------------

def _body(text):
    """Everything above the Updated line."""
    return text.split("\n\n<i>Updated")[0]


def test_message_with_a_target():
    rate = forecast.Rate(0.01, forecast.SOURCE_PROXY, hashrate_hs=18_400, difficulty=412 * 10**9)
    goal = forecast.target(5.325, rate, current_total_xmr=1.325)
    text = formatting.forecast_message(
        rate, 150.0, basis="At 18.40 kH/s, 24-hour average", goal=goal
    )
    assert _body(text) == (
        "🟢 <b>About 0.01000 XMR a day · 1.50 €</b>\n\n"
        "<b>Expected income</b>\n"
        "<pre>              XMR         €\n"
        "Day       0.01000      1.50\n"
        "Week      0.07000     10.50\n"
        "Month     0.30000     45.00\n"
        "Year      3.65000    547.50</pre>\n"
        "<i>At 18.40 kH/s, 24-hour average</i>\n\n"
        "<b>Target: 5.32500 XMR · 798.75 €</b>\n"
        "<pre>From zero    532 days (~1.5 years)\n"
        "With total   400 days (~1.1 years)</pre>"
    )


def test_message_without_a_target_suggests_one():
    rate = forecast.Rate(0.01, forecast.SOURCE_PROXY, hashrate_hs=18_400, difficulty=1)
    text = formatting.forecast_message(rate, None)
    assert "/forecast 5.325" in text
    assert "Target" not in text
    assert "€" not in text


def test_message_without_any_rate_explains():
    text = formatting.forecast_message(None, 150.0)
    assert text.startswith("🔴")
    assert "No forecast" in text


def test_a_reached_target_says_so():
    rate = forecast.Rate(0.01, forecast.SOURCE_PROXY)
    goal = forecast.target(1.0, rate, current_total_xmr=2.0)
    assert "With total   already reached" in formatting.forecast_message(rate, None, goal=goal)


def test_an_unknown_total_is_left_out():
    rate = forecast.Rate(0.01, forecast.SOURCE_PROXY)
    goal = forecast.target(1.0, rate, current_total_xmr=None)
    text = formatting.forecast_message(rate, None, goal=goal)
    assert "From zero" in text and "With total" not in text


def test_the_message_has_balanced_tags():
    rate = forecast.Rate(0.01, forecast.SOURCE_POOL, hashrate_hs=1, difficulty=1)
    goal = forecast.target(5.0, rate, current_total_xmr=1.0)
    text = formatting.forecast_message(rate, 150.0, goal=goal, basis="x")
    for tag in ("b", "pre", "i"):
        assert text.count(f"<{tag}>") == text.count(f"</{tag}>"), tag


# --- The command ----------------------------------------------------------------------

def _patch_sources(
    monkeypatch,
    *,
    difficulty=300 * 10**9,
    khs=10.0,
    node_up=True,
    proxy_up=True,
    pool_difficulty=None,
    pool_raw=None,
):
    async def summary(state):
        return RigSummary(hashrate_24h=khs, hashrate_1h=khs) if proxy_up else None

    async def node(state):
        if not node_up:
            return None
        return NodeInfo(height=1, synchronized=True, difficulty=difficulty)

    async def raw(settings):
        if pool_raw is not None:
            return pool_raw
        return {"amtPaid": 1 * XMR, "amtDue": int(0.325 * XMR)}

    async def network():
        return {"difficulty": pool_difficulty} if pool_difficulty else None

    async def eur():
        return 150.0

    monkeypatch.setattr(stats_handler.proxy_api, "fetch_summary", summary)
    monkeypatch.setattr(stats_handler.proxy_api, "fetch_node_info", node)
    monkeypatch.setattr(stats_handler.moneroocean, "get_raw_stats", raw)
    monkeypatch.setattr(stats_handler.moneroocean, "get_network_stats", network)
    monkeypatch.setattr(stats_handler.price, "get_monero_price_eur", eur)


async def _run(tmp_path, args=()):
    context = FakeContext(make_settings(tmp_path))
    context.args = list(args)
    await stats_handler.forecast(FakeUpdate(message=FakeMessage("/forecast")), context)
    return context.bot.sent[-1]


# Real failure: "No rate to forecast from" with and without an amount, because
# the node answered without a difficulty and nothing said so.

@pytest.mark.asyncio
async def test_moneroocean_difficulty_is_used_when_the_node_has_none(tmp_path, monkeypatch):
    _patch_sources(monkeypatch, difficulty=None, pool_difficulty=300 * 10**9)
    text = await _run(tmp_path, ["5.325"])
    assert "No forecast" not in text
    assert "3,082 days" in text


@pytest.mark.asyncio
async def test_moneroocean_difficulty_is_used_when_the_node_is_down(tmp_path, monkeypatch):
    _patch_sources(monkeypatch, node_up=False, pool_difficulty=300 * 10**9)
    # 10 kH/s at 300 G.
    assert "About 0.00173 XMR" in await _run(tmp_path)


@pytest.mark.asyncio
async def test_the_node_difficulty_wins_when_both_exist(tmp_path, monkeypatch):
    _patch_sources(monkeypatch, pool_difficulty=999 * 10**9)
    text = await _run(tmp_path)
    # 300 G from the node, not 999 G from the pool.
    assert "About 0.00173 XMR" in text


@pytest.mark.asyncio
async def test_the_pool_hashrate_is_used_when_the_proxy_is_down(tmp_path, monkeypatch):
    _patch_sources(
        monkeypatch,
        proxy_up=False,
        pool_raw={"amtPaid": XMR, "amtDue": 0, "hash": 10_000},
    )
    text = await _run(tmp_path)
    assert "At 10.00 kH/s, reported by the pool" in text


@pytest.mark.asyncio
async def test_no_rate_says_exactly_what_is_missing(tmp_path, monkeypatch):
    _patch_sources(monkeypatch, difficulty=None, pool_difficulty=None)
    text = await _run(tmp_path, ["5.325"])
    assert "No forecast" in text
    assert "Proxy hashrate: 10.00 kH/s" in text
    assert "monerod answered without a difficulty" in text
    assert "MoneroOcean did not answer" in text


@pytest.mark.asyncio
async def test_no_rate_names_an_unreachable_proxy_and_node(tmp_path, monkeypatch):
    _patch_sources(monkeypatch, proxy_up=False, node_up=False)
    text = await _run(tmp_path)
    assert "xmrig-proxy did not answer" in text
    assert "monerod did not answer" in text


@pytest.mark.asyncio
async def test_forecast_command_takes_the_amount(tmp_path, monkeypatch):
    _patch_sources(monkeypatch)
    context = FakeContext(make_settings(tmp_path))
    context.args = ["5,325"]
    await stats_handler.forecast(FakeUpdate(message=FakeMessage("/forecast 5,325")), context)

    text = context.bot.sent[-1]
    assert "Target" in text
    assert "5.32500 XMR" in text
    # 10 kH/s at 300 G: 0.001728 XMR/day, so 5.325 XMR takes ~3,082 days.
    assert "3,082 days" in text
    # Total earned 1.325, so 4.0 XMR to go: ~2,315 days.
    assert "2,315 days" in text


@pytest.mark.asyncio
async def test_forecast_without_an_amount(tmp_path, monkeypatch):
    _patch_sources(monkeypatch)
    context = FakeContext(make_settings(tmp_path))
    await stats_handler.forecast(FakeUpdate(message=FakeMessage("/forecast")), context)
    text = context.bot.sent[-1]
    assert "Year" in text
    assert "At 10.00 kH/s, 24-hour average" in text
    assert "Target" not in text


@pytest.mark.asyncio
async def test_a_bad_amount_gets_usage(tmp_path, monkeypatch):
    _patch_sources(monkeypatch)
    context = FakeContext(make_settings(tmp_path))
    context.args = ["lots"]
    await stats_handler.forecast(FakeUpdate(message=FakeMessage("/forecast lots")), context)
    assert "Usage" in context.bot.sent[-1]


@pytest.mark.asyncio
async def test_refresh_keeps_the_amount(tmp_path, monkeypatch):
    from rigmon.bot.handlers import views
    from tests.fakes import FakeQuery

    _patch_sources(monkeypatch)
    context = FakeContext(make_settings(tmp_path))
    context.args = ["5,325"]
    await stats_handler.forecast(FakeUpdate(message=FakeMessage("/forecast 5,325")), context)
    data = context.bot.markups[-1].inline_keyboard[0][0].callback_data
    assert data == "view:forecast:5.325"

    query = FakeQuery(data)
    await views.on_view_callback(FakeUpdate(query=query), context)
    assert "Target: 5.32500 XMR" in query.last
    assert query.last_markup.inline_keyboard[0][0].callback_data == data


@pytest.mark.asyncio
async def test_refresh_without_an_amount(tmp_path, monkeypatch):
    from rigmon.bot.handlers import views
    from tests.fakes import FakeQuery

    _patch_sources(monkeypatch)
    query = FakeQuery("view:forecast")
    await views.on_view_callback(FakeUpdate(query=query), FakeContext(make_settings(tmp_path)))
    assert "Expected income" in query.last
    assert "Target" not in query.last
