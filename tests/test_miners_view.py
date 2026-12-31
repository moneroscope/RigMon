"""/miners, /a and /o: one card per miner, and the full wallet addresses."""

from __future__ import annotations

import html
import re
import time

import pytest

from rigmon import constants
from rigmon.bot import formatting, keyboards
from rigmon.bot.handlers import status, views, watcher
from rigmon.domain.models import Miner, WorkerStats
from tests.fakes import FakeContext, FakeMessage, FakeQuery, FakeUpdate, make_settings

GREEN, RED = constants.GREEN_CIRCLE, constants.RED_CIRCLE
WALLET_A = "48abcd" + "EXAMPLE" * 12 + "wxyz"
WALLET_B = "84efgh" + "EXAMPLE" * 12 + "stuv"
AGENT = "XMRig/6.24.0 (Windows NT 10.0; Win64; x64) libuv/1.51.0 msvc/2022"


def _miner(rig_id, rate, user=WALLET_A, ip="203.0.113.7"):
    stats = WorkerStats(
        name=rig_id or user, connections=1, accepted=24_105, rejected=1,
        hashrate_10m=rate, hashrate_1h=9.15, hashrate_24h=9.1,
    )
    return Miner(miner_id="1", ip=ip, user=user, rig_id=rig_id, agent=AGENT, stats=stats)


def _offline(name="rig-d"):
    return WorkerStats(
        name=name, ip="203.0.113.9", accepted=9_640, hashes=1_284_000_000,
        last_hash=int((time.time() - 7510) * 1000),
    )


MINERS = [_miner("", 5.52, user=WALLET_B, ip="203.0.113.8"), _miner("rig-a", 9.2)]


@pytest.fixture
def proxy(monkeypatch):
    """What xmrig-proxy answers; tests change it before running a command."""
    answer = {"miners": MINERS, "workers": [m.stats for m in MINERS] + [_offline()]}

    async def fetch(state):
        return answer["miners"], answer["workers"]

    monkeypatch.setattr(status.proxy_api, "fetch_miners_and_workers", fetch)
    return answer


def _plain(message):
    return html.unescape(re.sub(r"<[^>]+>", "", message))


def _labels(markup):
    return [button.text for row in markup.inline_keyboard for button in row]


async def _run(tmp_path, command=status.miners):
    context = FakeContext(make_settings(tmp_path))
    await command(FakeUpdate(message=FakeMessage("/x")), context)
    assert len(context.bot.sent) == 1
    return _plain(context.bot.sent[0]), _labels(context.bot.markups[0])


async def test_the_whole_message(tmp_path, proxy):
    watcher.add_watched("rig-a")
    watcher.add_watched("rig-d")
    text, labels = await _run(tmp_path)
    assert text[: text.index("Updated ")] == f"""{GREEN} Online: 1 · 9.20 kH/s
{RED} Offline: 1 · rig-d

{GREEN} rig-a · 9.20 kH/s
User        48abcd…wxyz
IP          203.0.113.7
Version     XMRig 6.24.0

Avg 1 h     9.15 kH/s
Avg 24 h    9.10 kH/s

Accepted    24,105
Rejected    1
Invalid     0

{GREEN} 84efgh…stuv * · 5.52 kH/s
IP          203.0.113.8
Version     XMRig 6.24.0

Avg 1 h     9.15 kH/s
Avg 24 h    9.10 kH/s

Accepted    24,105
Rejected    1
Invalid     0

{RED} rig-d · offline
Last share  2 h 5 min ago
IP          203.0.113.9

Accepted    9,640
Rejected    0
Invalid     0
Hashes      1,284,000,000

* not monitored
"""
    assert labels == ["Full wallets", f"{constants.REFRESH} Refresh", keyboards.HOME_LABEL]


async def test_no_marks_when_nothing_is_monitored(tmp_path, proxy):
    assert "*" not in (await _run(tmp_path))[0]


async def test_the_shortcuts_show_their_part_only(tmp_path, proxy):
    online, _ = await _run(tmp_path, status.active_miners)
    assert "rig-a ·" in online and "· offline" not in online
    offline, labels = await _run(tmp_path, status.offline_miners)
    assert "rig-d · offline" in offline and "rig-a ·" not in offline
    assert "Full wallets" not in labels


async def test_nothing_to_show_is_said(tmp_path, proxy):
    proxy["miners"], proxy["workers"] = [], []
    assert "No online miners." in (await _run(tmp_path, status.active_miners))[0]
    assert "No offline miners." in (await _run(tmp_path, status.offline_miners))[0]


@pytest.mark.parametrize("workers", [None, [_offline()]])
async def test_a_failed_request_is_said(tmp_path, proxy, workers):
    proxy["miners"], proxy["workers"] = None, workers
    text, _ = await _run(tmp_path)
    assert constants.ERROR_CONNECTION in text


def test_hostile_names_are_escaped():
    miner = Miner(rig_id="<b>x</b>", user="<i>", agent="<script>", ip="<a>")
    message = formatting.miners_messages([miner], [])[0]
    assert "&lt;b&gt;x&lt;/b&gt;" in message and "<script>" not in message


@pytest.mark.parametrize(
    ("text", "short"),
    [
        (WALLET_A, "48abcd…wxyz"),
        (f"{WALLET_A}.rig-a", "48abcd…wxyz.rig-a"),
        ("rig-a", "rig-a"),
        ("a-long-but-ordinary-rig-name", "a-long-but-ordinary-rig-name"),
        ("", ""),
    ],
)
def test_only_wallets_are_shortened(text, short):
    assert formatting.short_wallet(text) == short


def test_a_wallet_is_shortened_in_the_offline_line():
    assert "Offline: 1 · 48abcd…wxyz<" in formatting.watched_verdict(0, [WALLET_A], 0)


# --- Full wallets -------------------------------------------------------------------


async def _tap(tmp_path, view="miners"):
    context = FakeContext(make_settings(tmp_path))
    query = FakeQuery(f"{keyboards.NS_WALLETS}:{view}")
    await views.on_wallets_callback(FakeUpdate(query=query), context)
    assert query.answered and query.edits == [] and not query.keyboard_cleared
    return context.bot.sent


async def test_the_button_sends_every_address_in_full(tmp_path, proxy):
    (message,) = await _tap(tmp_path)
    assert f"<b>rig-a</b>\n<code>{WALLET_A}</code>" in message
    assert f"<b>84efgh…stuv</b>\n<code>{WALLET_B}</code>" in message


async def test_a_shared_wallet_is_listed_once(tmp_path, proxy):
    proxy["miners"] = [_miner("rig-a", 1.0), _miner("rig-b", 2.0), _miner("rig-b", 3.0)]
    (message,) = await _tap(tmp_path)
    assert message.count(WALLET_A) == 1
    assert "<b>rig-a, rig-b</b>" in message


async def test_an_offline_miner_named_after_its_wallet(tmp_path, proxy):
    proxy["workers"] = [_offline(WALLET_B)]
    assert WALLET_B in (await _tap(tmp_path, "offline"))[0]
    assert "Full wallets" in (await _run(tmp_path, status.offline_miners))[1]


async def test_many_wallets_are_never_cut(tmp_path, proxy):
    addresses = [f"4{number:03d}" + "EXAMPLE" * 13 for number in range(60)]
    proxy["miners"] = [_miner("", 1.0, user=address) for address in addresses]
    messages = await _tap(tmp_path)
    assert len(messages) > 1
    assert all(sum(f"<code>{a}</code>" in m for m in messages) == 1 for a in addresses)


async def test_wallets_while_the_proxy_is_down(tmp_path, proxy):
    proxy["miners"] = proxy["workers"] = None
    assert "not answering" in (await _tap(tmp_path))[0]


async def test_an_unknown_wallet_view_does_nothing(tmp_path, proxy):
    assert await _tap(tmp_path, "nonsense") == []


def test_one_lucky_minute_does_not_show():
    """Real report: 48 kH/s for a 16 kH/s miner, and 0 for its twin."""
    from rigmon.domain.models import Miner, WorkerStats

    miners = [
        Miner(rig_id=name, stats=WorkerStats(
            name=name, connections=1, hashrate_1m=minute, hashrate_10m=16.1, hashrate_1h=16.0
        ))
        for name, minute in (("rig-a", 48.0), ("rig-b", 0.0))
    ]
    text = "".join(f"{formatting._online_card(miner, '').text}" for miner in miners)
    assert text.count("16.10 kH/s") == 2
    assert "48.00" not in text and " 0.00" not in text.split("Avg 24 h")[0]
