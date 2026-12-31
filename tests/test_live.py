"""/live: the pinned status that keeps itself up to date."""

from __future__ import annotations

import pytest

from rigmon import constants
from rigmon import settings as settings_module
from rigmon.bot import formatting, keyboards
from rigmon.bot.handlers import live
from rigmon.domain.models import NodeInfo, RigSummary, WorkerStats
from rigmon.services import temperature
from tests.fakes import FakeContext, FakeMessage, FakeQuery, FakeUpdate, make_settings

pytestmark = pytest.mark.asyncio

XMR = 1_000_000_000_000


NOW = 1_800_000_000.0  # fixed clock, seconds


def _workers(up=("rig-a", "rig-b"), down=(), stale=(), last_hash_ms=None):
    """Up rigs, recently-down rigs (last share 10 minutes ago), and stale
    entries the proxy still lists (last share 3 days ago)."""
    recent = int((NOW - 600) * 1000) if last_hash_ms is None else last_hash_ms
    old = int((NOW - 3 * 86_400) * 1000)
    return (
        [WorkerStats(name=name, connections=1) for name in up]
        + [WorkerStats(name=name, connections=0, last_hash=recent) for name in down]
        + [WorkerStats(name=name, connections=0, last_hash=old) for name in stale]
    )


# --- The status text ------------------------------------------------------------

def _status(**overrides):
    values = dict(
        summary=RigSummary(hashrate_10m=18.4, hashrate_1h=18.1, hashrate_24h=17.9),
        workers=_workers(),
        node=NodeInfo(height=3_312_345, synchronized=True),
        cpu_c=57.6,
        vrm_c=81.0,
        unpaid_xmr=0.012345,
        price_eur=150.0,
        now=NOW,
    )
    values.update(overrides)
    return formatting.live_status(**values)


# Real issue: xmrig-proxy lists every worker it has seen since it started, so a
# renamed or retired rig kept the dot orange forever.

async def test_a_retired_rig_does_not_keep_the_dot_orange():
    text = _status(workers=_workers(stale=("OLD-RIG",)))
    assert constants.GREEN_CIRCLE in text.split("\n")[0]
    assert "OLD-RIG" not in text
    assert "offline" not in text


async def test_a_rig_that_never_shared_is_not_counted_down():
    text = _status(workers=_workers() + [WorkerStats(name="ghost", connections=0)])
    assert "ghost" not in text


async def test_last_share_in_seconds_is_understood_too():
    text = _status(workers=_workers(down=("RIG-03",), last_hash_ms=int(NOW - 600)))
    assert "Offline   RIG-03, 10 min ago" in text


async def test_all_good_is_green_and_complete():
    assert _status() == (
        "🟢 <b>2 online · 18.40 kH/s</b>\n\n"
        "<pre>CPU       57.6 °C 🟢\n"
        "VRM       81.0 °C 🟠\n"
        "Node      synced 🟢\n"
        "Unpaid    0.01235 XMR · 1.85 €\n"
        "1 XMR     150.00 €</pre>"
    )


async def test_a_rig_down_is_orange_and_named():
    text = _status(workers=_workers(down=("RIG-03",)))
    assert constants.ORANGE_CIRCLE in text.split("\n")[0]
    assert "2 online · 1 offline" in text
    assert "Offline   RIG-03, 10 min ago" in text


async def test_many_rigs_down_are_shortened():
    text = _status(workers=_workers(down=tuple(f"rig-{i}" for i in range(9))))
    assert "+4 more" in text


async def test_nothing_mining_is_red():
    text = _status(workers=_workers(up=(), down=("a", "b")))
    assert constants.RED_CIRCLE in text.split("\n")[0]


async def test_proxy_unreachable_is_red():
    text = _status(summary=None, workers=None)
    assert constants.RED_CIRCLE in text.split("\n")[0]
    assert "xmrig-proxy is not answering" in text


async def test_node_problems_are_orange():
    assert "Node      not answering" in _status(node=None)
    unsynced = _status(node=NodeInfo(height=5, synchronized=False))
    assert "not synced" in unsynced
    assert constants.ORANGE_CIRCLE in unsynced.split("\n")[0]


async def test_an_unknown_sync_state_is_not_called_synced():
    assert "Node      unknown" in _status(node=NodeInfo(height=5, synchronized=None))


async def test_missing_pool_data_is_simply_left_out():
    text = _status(unpaid_xmr=None, price_eur=None)
    assert "Unpaid" not in text
    assert "1 XMR" not in text


async def test_hostile_rig_names_are_escaped():
    text = _status(workers=_workers(down=("<b>pwn</b>",)))
    assert "&lt;b&gt;pwn" in text


# --- The command and the job ------------------------------------------------------

@pytest.fixture
def context(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_module, "WATCHER_CONFIG", tmp_path / "config_watcher.ini")

    async def summary(state):
        return RigSummary(hashrate_10m=18.4, hashrate_1h=18.1, hashrate_24h=17.9)

    async def workers(state):
        return _workers()

    async def node(state):
        return NodeInfo(height=10, synchronized=True)

    async def raw(settings):
        return {"amtPaid": XMR, "amtDue": int(0.01 * XMR)}

    async def eur():
        return 150.0

    monkeypatch.setattr(live.proxy_api, "fetch_summary", summary)
    monkeypatch.setattr(live.proxy_api, "fetch_workers", workers)
    monkeypatch.setattr(live.proxy_api, "fetch_node_info", node)
    monkeypatch.setattr(live.moneroocean, "get_raw_stats", raw)
    monkeypatch.setattr(live.price, "get_monero_price_eur", eur)
    monkeypatch.setattr(live.temperature, "read_all", lambda settings: temperature.Temperatures())
    return FakeContext(make_settings(tmp_path))


async def test_live_sends_pins_and_remembers(context):
    await live.live(FakeUpdate(message=FakeMessage("/live")), context)

    assert "2 online" in context.bot.sent[-1]
    message_id = 100 + len(context.bot.sent)
    assert context.bot.pinned == [message_id]
    assert live.location() == (1, message_id)
    labels = [b.text for row in context.bot.markups[-1].inline_keyboard for b in row]
    assert labels == [f"{constants.REFRESH} Refresh", "Stop"]


async def test_the_job_edits_the_same_message(context):
    await live.live(FakeUpdate(message=FakeMessage("/live")), context)
    chat_id, message_id = live.location()

    await live.tick(context)
    await live.tick(context)
    assert [edit[:2] for edit in context.bot.edited] == [(chat_id, message_id)] * 2
    assert "Updated" in context.bot.edited[-1][2]
    # Nothing new was sent by the updates.
    assert len(context.bot.sent) == 1


async def test_the_job_does_nothing_while_off(context):
    await live.tick(context)
    assert context.bot.edited == []
    assert context.bot.sent == []


async def test_a_deleted_message_turns_live_status_off_and_says_so(context):
    await live.live(FakeUpdate(message=FakeMessage("/live")), context)
    message_id = live.location()[1]
    context.bot.messages_gone = True
    await live.tick(context)
    assert live.location() is None
    assert message_id in context.bot.unpinned
    assert "Live status stopped" in context.bot.sent[-1]
    assert "/live" in context.bot.sent[-1]


async def test_starting_again_retires_the_previous_message(context):
    await live.live(FakeUpdate(message=FakeMessage("/live")), context)
    first = live.location()[1]
    await live.live(FakeUpdate(message=FakeMessage("/live")), context)
    second = live.location()[1]

    assert second != first
    assert first in context.bot.unpinned
    assert any(
        message_id == first and "moved" in text
        for _, message_id, text in context.bot.edited
    )


async def test_live_off_unpins_and_stops(context):
    await live.live(FakeUpdate(message=FakeMessage("/live")), context)
    message_id = live.location()[1]

    context.args = ["off"]
    await live.live(FakeUpdate(message=FakeMessage("/live off")), context)
    assert live.location() is None
    assert message_id in context.bot.unpinned
    assert "stopped" in context.bot.sent[-1].lower()


async def test_live_off_when_not_running(context):
    context.args = ["off"]
    await live.live(FakeUpdate(message=FakeMessage("/live off")), context)
    assert "not running" in context.bot.sent[-1]


async def test_the_stop_button(context):
    await live.live(FakeUpdate(message=FakeMessage("/live")), context)
    message_id = live.location()[1]

    query = FakeQuery("live:stop")
    query.message.message_id = message_id
    await live.on_live_callback(FakeUpdate(query=query), context)
    assert query.answered is True
    assert live.location() is None
    assert message_id in context.bot.unpinned


async def test_the_refresh_button(context):
    await live.live(FakeUpdate(message=FakeMessage("/live")), context)
    query = FakeQuery("live:refresh")
    query.message.message_id = live.location()[1]
    await live.on_live_callback(FakeUpdate(query=query), context)
    assert "2 online" in query.last
    assert query.last_markup is not None


async def test_a_button_on_an_old_message_does_not_touch_the_current_one(context):
    await live.live(FakeUpdate(message=FakeMessage("/live")), context)
    current = live.location()

    query = FakeQuery("live:stop")
    query.message.message_id = 1  # some older message
    await live.on_live_callback(FakeUpdate(query=query), context)
    assert live.location() == current
    assert "moved" in query.last


async def test_pool_data_is_cached_between_updates(context, monkeypatch):
    calls: list[int] = []

    async def raw(settings):
        calls.append(1)
        return {"amtDue": int(0.01 * XMR)}

    monkeypatch.setattr(live.moneroocean, "get_raw_stats", raw)
    await live.content(context)
    await live.content(context)
    assert len(calls) == 1


async def test_live_buttons_use_a_registered_namespace():
    from rigmon.bot import app  # noqa: F401  (registration happens in build)

    for row in keyboards.live_menu().inline_keyboard:
        for button in row:
            assert button.callback_data.startswith(f"{keyboards.NS_LIVE}:")
