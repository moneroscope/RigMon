"""/earnings: every figure once, in one format, in agreement with /forecast."""

from __future__ import annotations

import html
import re

import pytest

from rigmon import constants
from rigmon.bot import formatting
from rigmon.bot.handlers import stats, views
from rigmon.domain.models import NodeInfo, RigSummary
from rigmon.services.earnings import Earnings
from tests.fakes import FakeContext, FakeMessage, FakeQuery, FakeUpdate, make_settings

XMR = 10**12
RAW = {
    "amtPaid": int(5.325 * XMR), "amtDue": int(0.0123 * XMR), "txnCount": 53,
    "hash": 18_400, "hash2": 21_350, "validShares": 48_211, "invalidShares": 3,
}
MINERS = {"rig-a": 9_200, "rig-b": 5_520, "rig-c": 3_680}


@pytest.fixture
def sources(monkeypatch):
    """What each source answers; tests change it before running a command."""
    answers = {
        "summary": RigSummary(hashrate_24h=18.4, hashrate_1h=20.0),
        "node": NodeInfo(height=1, synchronized=True, difficulty=600 * 10**9),
        "raw": RAW, "network": None, "price": 312.55,
        "workers": {name: {"hash": rate} for name, rate in MINERS.items()},
    }

    def answer(key):
        async def fetch(*args, **kwargs):
            return answers[key]

        return fetch

    async def worker(url, **kwargs):
        return answers["workers"].get(url.rsplit("/", 1)[1])

    monkeypatch.setattr(stats.proxy_api, "fetch_summary", answer("summary"))
    monkeypatch.setattr(stats.proxy_api, "fetch_node_info", answer("node"))
    monkeypatch.setattr(stats.moneroocean, "get_raw_stats", answer("raw"))
    monkeypatch.setattr(stats.moneroocean, "get_network_stats", answer("network"))
    monkeypatch.setattr(stats.price, "get_monero_price_eur", answer("price"))
    monkeypatch.setattr(stats.moneroocean.http, "get_json_cached", worker)
    return answers


async def _run(tmp_path, command=stats.earnings, miners=tuple(MINERS)):
    context = FakeContext(make_settings(tmp_path, moneroocean_miners=miners))
    await command(FakeUpdate(message=FakeMessage("/x")), context)
    assert len(context.bot.sent) == 1
    assert context.bot.markups[-1] is not None  # Refresh
    return html.unescape(re.sub(r"<[^>]+>", "", context.bot.sent[0]))


async def test_the_whole_message(tmp_path, sources):
    text = await _run(tmp_path)
    assert text[: text.index("Updated ")] == f"""{constants.GREEN_CIRCLE} Unpaid 0.01230 XMR · 3.84 €

Balance
              XMR         €
Unpaid    0.01230      3.84
Paid      5.32500   1664.33
Total     5.33730   1668.17
53 payouts

Expected income
              XMR         €
Day       0.00159      0.50
Week      0.01113      3.48
Month     0.04769     14.91
At 18.40 kH/s, 24-hour average

Miners at the pool
rig-a    9.20 kH/s   50 %
rig-b    5.52 kH/s   30 %
rig-c    3.68 kH/s   20 %
Shares: 48,211 valid · 3 invalid

1 XMR = 312.55 €
"""


async def test_the_income_agrees_with_forecast(tmp_path, sources):
    earned = await _run(tmp_path)
    context = FakeContext(make_settings(tmp_path))
    await stats.forecast(FakeUpdate(message=FakeMessage("/forecast")), context)
    for amount in ("0.00159", "0.01113", "0.04769"):
        assert amount in earned
        assert amount in context.bot.sent[0]


async def test_without_a_price_there_is_no_euro_column(tmp_path, sources):
    sources["price"] = None
    text = await _run(tmp_path)
    assert "€" not in text
    assert "XMR price not available" in text


async def test_missing_data_is_explained(tmp_path, sources):
    sources["summary"] = sources["node"] = sources["raw"] = None
    text = await _run(tmp_path)
    assert text.startswith(f"{constants.RED_CIRCLE} MoneroOcean is not answering")
    assert "Cannot be estimated right now." in text
    assert "Proxy hashrate: xmrig-proxy did not answer" in text
    assert "missing:" not in text


async def test_income_is_shown_while_only_the_pool_is_down(tmp_path, sources):
    sources["raw"] = None
    text = await _run(tmp_path)
    assert "0.04769" in text and "Balance" not in text


async def test_the_averaging_window_is_the_one_used(tmp_path, sources):
    sources["summary"] = RigSummary(hashrate_1h=20.0)
    assert "At 20.00 kH/s, 1-hour average" in await _run(tmp_path)


async def test_no_configured_miners(tmp_path, sources):
    assert "Miners at the pool" not in await _run(tmp_path, miners=())


async def test_a_silent_or_idle_miner(tmp_path, sources):
    sources["workers"] = {"rig-a": {"hash": 0}}
    text = await _run(tmp_path, miners=("rig-a", "rig-b"))
    assert "rig-a    0.00 kH/s    0 %" in text
    assert "rig-b  no answer" in text


async def test_long_and_unsafe_names(tmp_path, sources):
    name = "<b>a-very-long-rig-name"
    sources["workers"] = {name: {"hash": 1000}}
    messages = formatting.earnings_messages(Earnings(), None, None, miners=[(name, 1000.0)])
    assert "&lt;b&gt;a-very-lon…" in messages[0]


async def test_one_payout_is_singular():
    text = formatting.earnings_messages(Earnings(payout_count=1), None, None)[0]
    assert "\n1 payout\n" in text


async def test_refresh_updates_the_same_message(tmp_path, sources):
    query = FakeQuery("view:earnings")
    context = FakeContext(make_settings(tmp_path))
    await views.on_view_callback(FakeUpdate(query=query), context)
    assert "Updated" in query.last
    assert context.bot.sent == []
