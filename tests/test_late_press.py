"""Button presses that Telegram delivers late, after an outage.

Real failure: presses made while the rig was offline arrived minutes later,
and acknowledging them raised "Query is too old", which crashed the handler.
Ignoring that error everywhere would be worse: an old Stop or Shut down would
then run long after anyone expected it.
"""

from __future__ import annotations

import pytest
from telegram.error import BadRequest, TimedOut

from rigmon.bot import guards, keyboards
from rigmon.bot.handlers import (
    admin,
    diagnostics,
    home,
    poolguard,
    processes,
    updater,
    views,
    watcher,
)
from rigmon.bot.handlers import settings as settings_handler
from tests.fakes import FakeContext, FakeQuery, FakeUpdate, make_settings

TOO_OLD = BadRequest(
    "Query is too old and response timeout expired or query id is invalid"
)


class LateQuery(FakeQuery):
    def __init__(self, data, error=TOO_OLD):
        super().__init__(data)
        self.error = error

    async def answer(self):
        raise self.error


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


@pytest.mark.parametrize("error", [TOO_OLD, TimedOut()])
async def test_a_failed_acknowledgement_is_reported_not_raised(error):
    assert await guards.acknowledge(LateQuery("x", error)) is False


async def test_a_normal_press_is_acknowledged():
    query = FakeQuery("x")
    assert await guards.acknowledge(query) is True
    assert query.answered


@pytest.mark.parametrize(
    ("handler", "data"),
    [
        (admin.on_api_callback, "api:open"),
        (admin.on_power_callback, "power:ask:off"),
        (admin.on_power_callback, "power:do:off:token"),
        (processes.on_proc_callback, "proc:stop:xmrig"),
        (updater.on_updater_callback, "upd:run:xmrig"),
        (updater.on_rollback_callback, "rb:run:xmrig"),
        (watcher.on_watcher_callback, "watch:disable"),
        (settings_handler.on_settings_callback, "set:menu"),
        (diagnostics.on_debug_callback, "debug:menu"),
        (poolguard.on_pool_callback, "pool:approve:abc"),
    ],
)
async def test_a_late_press_changes_nothing_and_says_so(handler, data, settings):
    query = LateQuery(data)
    context = FakeContext(settings)
    await handler(FakeUpdate(query=query), context)
    assert query.edits == []
    assert context.user_data == {}
    assert len(context.bot.sent) == 1
    assert "did nothing" in context.bot.sent[0]


async def test_a_late_abort_still_aborts(settings, monkeypatch):
    async def abort(context):
        return "Aborted."

    monkeypatch.setattr(admin, "_abort", abort)
    query = LateQuery("power:abort")
    await admin.on_power_callback(FakeUpdate(query=query), FakeContext(settings))
    assert query.last == "Aborted."


async def test_a_late_cancel_still_cancels(settings):
    query = LateQuery(f"power:{keyboards.CANCEL}")
    await admin.on_power_callback(FakeUpdate(query=query), FakeContext(settings))
    assert query.last == "Closed."


async def test_late_presses_that_only_show_something_still_work(settings, monkeypatch):
    opened = []

    async def screen(update, context, name):
        opened.append(name)

    async def content(context, view):
        return (["fresh"], None)

    monkeypatch.setattr(home, "open_screen", screen)
    monkeypatch.setattr(views, "_content", content)
    context = FakeContext(settings)
    await home.on_home_callback(FakeUpdate(query=LateQuery("home:miners")), context)
    refresh = LateQuery("view:rig")
    await views.on_view_callback(FakeUpdate(query=refresh), context)
    assert opened == ["miners"]
    assert refresh.last == "fresh"
