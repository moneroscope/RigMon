"""The wallet and pool guard."""

from __future__ import annotations

import pytest
from fakes import FakeContext, FakeQuery, FakeUpdate, make_settings

from rigmon.bot import incidents, keyboards
from rigmon.bot.handlers import poolguard as handler
from rigmon.services import health, poolguard, proxy_api

MINE = "4" + "A" * 94
THEIRS = "4" + "B" * 94


def config(user=MINE, url="pool.example:10128", **extra):
    return {"pools": [{"url": url, "user": user, "pass": "x", **extra}]}


@pytest.fixture
def context(tmp_path):
    return FakeContext(make_settings(tmp_path))


@pytest.fixture
def proxy(monkeypatch):
    current = {"config": config()}

    async def fetch(state, **kwargs):
        return current["config"]

    monkeypatch.setattr(proxy_api, "fetch_config", fetch)
    return current


async def press_approve(context):
    query = FakeQuery(context.bot.markups[-1].inline_keyboard[0][0].callback_data)
    await handler.on_pool_callback(FakeUpdate(query=query), context)
    assert query.answered
    return query


async def test_the_first_check_records_and_shows_the_wallet(context, proxy, tmp_path):
    await handler.tick(context)
    await handler.tick(context)
    assert len(context.bot.sent) == 1
    assert "Wallet guard is on" in context.bot.sent[0]
    assert MINE not in context.bot.sent[0]
    assert poolguard.load_baseline(tmp_path)[0].user == MINE


@pytest.mark.parametrize(
    "changed",
    [
        config(user=THEIRS),
        config(url="other.example:3333"),
        config(enabled=False),
        {"pools": []},
        {"pools": config(user=THEIRS)["pools"] + config()["pools"]},
    ],
)
async def test_a_change_alerts_once(context, proxy, changed):
    await handler.tick(context)
    proxy["config"] = changed
    await handler.tick(context)
    await handler.tick(context)
    assert len(context.bot.sent) == 2
    assert "changed" in context.bot.sent[1]


async def test_a_password_change_is_ignored(context, proxy):
    await handler.tick(context)
    proxy["config"]["pools"][0]["pass"] = "worker-2"
    await handler.tick(context)
    assert len(context.bot.sent) == 1


@pytest.mark.parametrize("unknown", [None, {}, {"pools": None}])
async def test_an_unreadable_config_is_not_a_change(context, proxy, unknown):
    await handler.tick(context)
    proxy["config"] = unknown
    await handler.tick(context)
    assert len(context.bot.sent) == 1


async def test_it_reminds_until_dealt_with(context, proxy):
    await handler.tick(context)
    proxy["config"] = config(user=THEIRS)
    await handler.tick(context)
    handler.state_of(context.bot_data).alerted_at -= handler.REMIND_SECS
    await handler.tick(context)
    assert len(context.bot.sent) == 3


async def test_undoing_the_change_resolves_the_alert(context, proxy):
    await handler.tick(context)
    proxy["config"] = config(user=THEIRS)
    await handler.tick(context)
    proxy["config"] = config()
    await handler.tick(context)
    assert "back to the approved" in context.bot.edited[-1][2]
    assert handler.state_of(context.bot_data).changed is False


async def test_a_change_during_an_outage_is_noticed(context, proxy, tmp_path):
    await handler.tick(context)
    proxy["config"] = config(user=THEIRS)
    restarted = FakeContext(make_settings(tmp_path))
    await handler.tick(restarted)
    assert "changed" in restarted.bot.sent[0]


async def test_approving_accepts_the_change(context, proxy, tmp_path):
    await handler.tick(context)
    proxy["config"] = config(user=THEIRS)
    await handler.tick(context)
    query = await press_approve(context)
    assert "approved" in query.last
    assert poolguard.load_baseline(tmp_path)[0].user == THEIRS
    assert handler.INCIDENT_KEY not in incidents.get(context.bot_data).open
    await handler.tick(context)
    assert len(context.bot.sent) == 2


async def test_an_old_button_cannot_approve_a_newer_change(context, proxy, tmp_path):
    await handler.tick(context)
    proxy["config"] = config(url="other.example:3333")
    await handler.tick(context)
    proxy["config"] = config(user=THEIRS)
    query = await press_approve(context)
    assert "Nothing was approved" in query.last
    assert poolguard.load_baseline(tmp_path)[0].user == MINE


async def test_nothing_is_approved_while_the_proxy_is_silent(context, proxy, tmp_path):
    await handler.tick(context)
    proxy["config"] = config(user=THEIRS)
    await handler.tick(context)
    proxy["config"] = None
    query = FakeQuery(context.bot.markups[-1].inline_keyboard[0][0].callback_data)
    await handler.on_pool_callback(FakeUpdate(query=query), context)
    assert "nothing was approved" in context.bot.sent[-1]
    assert poolguard.load_baseline(tmp_path)[0].user == MINE


def test_the_button_fits_telegrams_limit():
    pools = poolguard.parse(config())
    button = keyboards.pool_approve(poolguard.fingerprint(pools)).inline_keyboard[0][0]
    assert len(button.callback_data.encode()) <= 64


@pytest.mark.parametrize(
    ("user", "shown"),
    [
        (MINE, "4AAAAAAA\u2026AAAAAAAA"),
        (f"{MINE}.rig-a", "4AAAAAAA\u2026AAAAAAAA.rig-a"),
        ("short", "short"),
        ("", "(none)"),
    ],
)
def test_short_user(user, shown):
    assert poolguard.short_user(user) == shown


@pytest.mark.parametrize(
    ("enabled", "changed", "status"),
    [
        (False, None, health.Status.UNKNOWN),
        (True, None, health.Status.UNKNOWN),
        (True, True, health.Status.CRITICAL),
        (True, False, health.Status.OK),
    ],
)
def test_health_line(enabled, changed, status):
    assert health.check_pool_guard(enabled=enabled, changed=changed).status is status
