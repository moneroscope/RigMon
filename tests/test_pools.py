"""Which pools the proxy has, which one is active, and what is said about it."""

from __future__ import annotations

import html
import re

import pytest

from rigmon import constants
from rigmon.bot import formatting, historylog, incidents
from rigmon.bot.handlers import payouts, poolwatch, stats, status
from rigmon.domain.models import NodeInfo, RigSummary
from rigmon.services import history, p2pool, poolguard, pools
from tests.fakes import FakeContext, make_settings

MAIN = {"url": "gulf.moneroocean.stream:20128", "user": "4W"}
BACKUP = {"url": "127.0.0.1:3333", "user": "rig"}
OTHER = {"url": "stratum+ssl://pool.example:443", "user": "4W"}
MAIN_IP, OTHER_IP = "8.8.8.8", "9.9.9.9"
ON_MAIN, ON_BACKUP = [(MAIN_IP, 20128)], [("127.0.0.1", 3333)]


def configured(*raw):
    return pools.configured(poolguard.parse({"pools": list(raw)}))


def plain(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text))


# --- Recognising pools --------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "kind", "name"),
    [
        ("gulf.moneroocean.stream:10128", pools.MONEROOCEAN, "MoneroOcean"),
        ("stratum+ssl://GULF.moneroocean.stream:20128", pools.MONEROOCEAN, "MoneroOcean"),
        ("127.0.0.1:3333", pools.P2POOL, "p2pool"),
        ("localhost:37889", pools.P2POOL, "p2pool"),
        ("[::1]:3333", pools.P2POOL, "p2pool"),
        ("192.168.1.10:3333", pools.P2POOL, "p2pool"),
        ("192.168.1.10:7777", pools.OTHER, "192.168.1.10"),
        ("pool.example:3333", pools.OTHER, "pool.example"),
        ("notmoneroocean.stream:80", pools.OTHER, "notmoneroocean.stream"),
    ],
)
def test_a_pool_is_recognised_by_its_address(url, kind, name):
    (pool,) = configured({"url": url})
    assert (pool.kind, pool.name) == (kind, name)


def test_disabled_and_broken_pools_are_left_out():
    found = configured({**MAIN, "enabled": False}, {"url": "x:notaport"}, {"url": ""}, BACKUP)
    assert [pool.name for pool in found] == ["p2pool"]
    assert pools.configured(None) is None


def test_two_pools_of_one_kind_are_told_apart():
    found = configured(MAIN, {"url": "eu.moneroocean.stream:20128"})
    assert [pool.name for pool in found] == [
        "gulf.moneroocean.stream:20128",
        "eu.moneroocean.stream:20128",
    ]


# --- The active pool ----------------------------------------------------------------


def resolve(host):
    return {"gulf.moneroocean.stream": {MAIN_IP}, "pool.example": {OTHER_IP}}.get(host, set())


@pytest.mark.parametrize(
    ("connections", "expected"),
    [
        ([], None),
        (ON_MAIN, 0),
        (ON_BACKUP, 1),
        (ON_MAIN + ON_BACKUP, 1),  # Trying the main pool, still on the backup.
        ([("1.1.1.1", 20128)], 0),  # Another server of the main pool.
        ([("127.0.0.1", 50123)], None),  # A miner on this PC.
        ([("192.168.1.20", 20128)], None),
        ([("1.1.1.1", 443)], None),
    ],
)
def test_the_active_pool(connections, expected):
    assert pools.match(configured(MAIN, BACKUP), connections, resolve) == expected


def test_an_unclear_port_is_not_guessed():
    found = configured(MAIN, {"url": "pool.example:20128"})
    assert pools.match(found, [("1.1.1.1", 20128)], resolve) is None
    assert pools.match(found, [(OTHER_IP, 20128)], resolve) == 1


def test_two_names_for_one_server_are_not_a_backup():
    found = configured(MAIN, {"url": "eu.moneroocean.stream:20128"})
    assert pools.match(found, ON_MAIN, lambda host: {MAIN_IP}) == 0


def test_the_connections_of_a_real_process(monkeypatch):
    """The psutil call itself, on this test process."""
    import socket
    import sys
    from pathlib import Path

    monkeypatch.setattr(pools, "PROXY_IMAGES", (Path(sys.executable).name.lower(),
                                                Path(sys._base_executable).name.lower()))
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        with socket.create_connection(("127.0.0.1", port)):
            assert pools.active(configured({"url": f"127.0.0.1:{port}"})) == 0


# --- The alert ------------------------------------------------------------------------


@pytest.fixture
def proxy(monkeypatch):
    now = {"config": {"pools": [MAIN, BACKUP]}, "connections": ON_MAIN}

    async def fetch(_state):
        return now["config"]

    monkeypatch.setattr(poolwatch.proxy_api, "fetch_config", fetch)
    monkeypatch.setattr(pools, "_connections", lambda: now["connections"])
    monkeypatch.setattr(pools, "_resolve", resolve)
    monkeypatch.setattr(pools.match, "__defaults__", (resolve,))
    return now


async def ticks(context, count=2):
    for _ in range(count):
        await poolwatch.tick(context)


async def test_a_backup_is_one_message_from_start_to_end(tmp_path, proxy):
    context = FakeContext(make_settings(tmp_path))
    await ticks(context)
    assert context.bot.sent == []

    proxy["connections"] = ON_BACKUP
    await ticks(context, 1)
    assert context.bot.sent == []  # One check is not enough.
    await ticks(context, 5)
    assert [plain(text) for text in context.bot.sent] == [
        f"{constants.ORANGE_CIRCLE} Mining on the backup pool\n"
        "MoneroOcean is not answering. Now mining on p2pool."
    ]

    proxy["connections"] = ON_MAIN
    await ticks(context, 3)
    assert len(context.bot.sent) == 1
    ((_, _, text),) = context.bot.edited
    assert plain(text).startswith(f"{constants.GREEN_CIRCLE} MoneroOcean is back\n")

    (event,) = historylog.get(context.bot_data).events
    assert event.key == "backup-pool" and not event.is_outage
    assert formatting._event_label(event.key) == "On backup pool"


async def test_not_knowing_is_never_an_alert(tmp_path, proxy):
    context = FakeContext(make_settings(tmp_path))
    for connections in ([], [("1.1.1.1", 1)]):
        proxy["connections"] = connections
        await ticks(context, 3)
    proxy["config"] = None
    await ticks(context, 3)
    assert context.bot.sent == []
    assert poolwatch.status_of(context.bot_data).current is None


async def test_an_open_alert_survives_a_restart_without_a_repeat(tmp_path, proxy):
    context = FakeContext(make_settings(tmp_path))
    proxy["connections"] = ON_BACKUP
    await ticks(context)
    del context.bot_data[poolwatch.STATUS_KEY]
    await ticks(context)
    assert len(context.bot.sent) == 1
    assert "backup-pool" in incidents.get(context.bot_data).open


async def test_a_single_pool_is_never_a_backup(tmp_path, proxy):
    proxy["config"] = {"pools": [BACKUP]}
    proxy["connections"] = ON_BACKUP
    context = FakeContext(make_settings(tmp_path))
    await ticks(context, 3)
    assert context.bot.sent == []
    assert poolwatch.status_of(context.bot_data).current.name == "p2pool"


# --- /rig and /live -----------------------------------------------------------------


def on(index, *raw):
    return pools.PoolStatus(pools=configured(*raw), index=index)


@pytest.mark.parametrize(
    ("index", "row"),
    [(0, "Pool      MoneroOcean 🟢"), (1, "Pool      p2pool (backup) 🟠"), (None, None)],
)
def test_the_pool_row(index, row):
    known = on(index, MAIN, BACKUP)
    summary, node = RigSummary(hashrate_10m=18.4), NodeInfo(height=1, synchronized=True)
    rig = formatting.rig_messages(
        node, summary, uptime_secs=1, free_disk_gib=1, cpu_temp=50.0, pools=known
    )[0]
    live = formatting.live_status(
        summary=summary, workers=None, node=node, cpu_c=50.0, vrm_c=None,
        unpaid_xmr=None, price_eur=None, pools=known,
    )
    for text in (plain(rig), plain(live)):
        assert (row in text) if row else ("Pool" not in text)
    assert plain(rig).startswith("🟠 Mining on the backup pool" if index else "🟢")


# --- /earnings without MoneroOcean --------------------------------------------------


async def _earnings(tmp_path, monkeypatch, *raw, log=None):
    asked = []

    def answer(value, name=None):
        async def fetch(*args, **kwargs):
            if name:
                asked.append(name)
            return value

        return fetch

    monkeypatch.setattr(stats.proxy_api, "fetch_summary", answer(RigSummary(hashrate_24h=18.4)))
    monkeypatch.setattr(
        stats.proxy_api, "fetch_node_info", answer(NodeInfo(height=1, difficulty=600 * 10**9))
    )
    monkeypatch.setattr(stats.moneroocean, "get_raw_stats", answer(None, "wallet"))
    monkeypatch.setattr(stats.moneroocean, "get_miner_hashrates", answer([], "miners"))
    monkeypatch.setattr(stats.moneroocean, "get_network_stats", answer(None))
    monkeypatch.setattr(stats.price, "get_monero_price_eur", answer(None))
    context = FakeContext(make_settings(tmp_path))
    context.bot_data[poolwatch.STATUS_KEY] = on(0, *raw)
    if log is not None:
        context.bot_data[historylog.HISTORY_KEY] = log
    return plain((await stats.earnings_content(context))[0]), asked


async def test_an_unknown_pool_has_no_balance_but_an_income(tmp_path, monkeypatch):
    text, asked = await _earnings(tmp_path, monkeypatch, OTHER)
    assert text.startswith("🟢 Expected 0.00159 XMR per day")
    assert "Balance\nNot available for pool.example." in text
    assert "0.04769" in text and "MoneroOcean" not in text
    assert asked == []  # The wallet is not sent to a pool you do not use.


async def test_p2pool_payouts_are_listed_separately(tmp_path, monkeypatch):
    import time

    now, day = time.time(), 86_400
    log = history.History(p2pool_height=9)
    for age, amount in ((1, 0.0005), (2, 0.0003), (20, 0.001)):
        log.add(history.Event("payout:p2pool", now - age * day, now - age * day, amount))
    text, _ = await _earnings(tmp_path, monkeypatch, BACKUP, log=log)
    assert "None: p2pool pays straight to your wallet." in text
    assert "Paid by p2pool\n7 days    2 · 0.00080 XMR\n30 days   3 · 0.00180 XMR" in text

    both, asked = await _earnings(tmp_path, monkeypatch, MAIN, BACKUP, log=log)
    assert "Paid by p2pool" in both and "wallet" in asked


async def test_an_unread_log_is_not_shown_as_no_payouts(tmp_path, monkeypatch):
    text, _ = await _earnings(tmp_path, monkeypatch, BACKUP)
    assert "Paid by p2pool" not in text
    text, _ = await _earnings(
        tmp_path, monkeypatch, BACKUP, log=history.History(p2pool_height=0)
    )
    assert "7 days    none" in text


async def test_rig_uses_the_status(tmp_path, monkeypatch):
    async def summary(_state):
        return RigSummary(hashrate_10m=18.4)

    async def metrics(*_args):
        return 1.0, 1.0

    monkeypatch.setattr(status.proxy_api, "fetch_summary", summary)
    monkeypatch.setattr(status, "_system_metrics", metrics)
    monkeypatch.setattr(
        status.temperature, "read_all", lambda _settings: status.temperature.Temperatures()
    )
    context = FakeContext(make_settings(tmp_path))
    context.bot_data[poolwatch.STATUS_KEY] = on(1, MAIN, BACKUP)
    assert "p2pool (backup)" in (await status.rig_content(context, "summary"))[0]


# --- p2pool's log ---------------------------------------------------------------------


def line(height, amount="0.000512345678", at="12:34:56"):
    return (
        f"NOTICE  2026-01-31 {at}.7890 P2Pool Your wallet 4{'A' * 94} got a payout of "
        f"{amount} XMR in block {height}\n"
    )


OTHER_LINES = (
    "NOTICE  2026-01-31 12:34:56.7890 P2Pool BLOCK FOUND: main chain block at height 5\n"
    f"NOTICE  2026-01-31 12:34:56.7890 P2Pool Your wallet 4{'A' * 94} didn't get a payout "
    "in block 5 because you had no shares in PPLNS window\n"
)


def test_a_payout_line():
    payout = p2pool.parse(line(3312345).encode())
    assert (payout.amount_xmr, payout.height) == (0.000512345678, 3312345)
    assert payout.at == 1769862896  # 2026-01-31 12:34:56 UTC


def test_the_log_is_read_from_where_it_was_left(tmp_path):
    path = tmp_path / "p2pool.log"
    reader = p2pool.LogReader(path)
    assert reader.read() is None
    path.write_text(OTHER_LINES + line(10))
    assert [item.height for item in reader.read()] == [10]
    assert reader.read() == []
    with path.open("a") as file:
        file.write(line(11) + line(12)[:60])
    assert [item.height for item in reader.read()] == [11]
    with path.open("a") as file:
        file.write(line(12)[60:])
    assert [item.height for item in reader.read()] == [12]
    path.write_text(line(13))  # Started over.
    assert [item.height for item in reader.read()] == [13]


@pytest.fixture
def paid(tmp_path, monkeypatch):
    import time

    async def none(*_args):
        return None

    monkeypatch.setattr(payouts.moneroocean, "get_raw_stats", none)
    monkeypatch.setattr(payouts.price, "get_monero_price_eur", none)
    monkeypatch.setattr(time, "time", lambda: 1769900000.0)
    path = tmp_path / "p2pool.log"
    return FakeContext(make_settings(tmp_path, p2pool_log=path)), path


async def test_old_payouts_are_recorded_and_new_ones_announced(paid):
    context, path = paid
    path.write_text(line(10) + line(11))
    await payouts.tick(context)
    assert context.bot.sent == []
    assert len(historylog.get(context.bot_data).events) == 2

    with path.open("a") as file:
        file.write(line(12) + line(13) + line(13))
    await payouts.tick(context)
    (text,) = context.bot.sent
    assert "0.00102 XMR" in text and "Payments in this period:</b> 2" in text
    assert "AAAA" not in text

    # After a restart the log is read again from the start, without a repeat.
    for key in (payouts.READER_KEY, historylog.HISTORY_KEY):
        del context.bot_data[key]
    await payouts.tick(context)
    assert len(context.bot.sent) == 1
    assert len(historylog.get(context.bot_data).events) == 4


async def test_no_log_is_quiet(paid):
    context, _ = paid
    await payouts.tick(context)
    assert context.bot.sent == []
    assert historylog.get(context.bot_data).p2pool_height is None
