"""The maintenance lock and the quiet window after it.

Real failures these pin down: a double tap on Update ran two update chains at
once, and restarting xmrig-proxy made the watcher report every rig DOWN and
then UP while they reconnected.
"""

from __future__ import annotations

import time

import pytest

from rigmon import settings as settings_module
from rigmon.bot import maintenance, statestore
from rigmon.bot.handlers import processes as proc
from rigmon.bot.handlers import updater as updater_handler
from rigmon.bot.handlers import watcher as watcher_handler
from tests.fakes import FakeContext, FakeQuery, FakeUpdate, make_settings

pytestmark = pytest.mark.asyncio


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path, maintenance_quiet_secs=120)


# --- The window itself --------------------------------------------------------

async def test_idle_is_neither_busy_nor_quiet():
    window = maintenance.Maintenance()
    assert window.busy is False
    assert window.quiet() is False


async def test_busy_and_quiet_while_held():
    window = maintenance.Maintenance()
    async with window.hold("update of xmrig", quiet_secs=60):
        assert window.busy is True
        assert window.quiet() is True
        assert window.label == "update of xmrig"
    assert window.busy is False
    assert window.label == ""


async def test_quiet_window_runs_after_release():
    window = maintenance.Maintenance()
    async with window.hold("x", quiet_secs=60):
        pass
    assert window.quiet() is True
    assert window.quiet(now=time.time() + 61) is False
    assert 0 < window.quiet_remaining() <= 60


async def test_quiet_window_starts_even_if_the_action_raises():
    window = maintenance.Maintenance()
    with pytest.raises(RuntimeError):
        async with window.hold("x", quiet_secs=60):
            raise RuntimeError("boom")
    assert window.busy is False
    assert window.quiet() is True


async def test_get_returns_one_shared_instance():
    bot_data: dict = {}
    assert maintenance.get(bot_data) is maintenance.get(bot_data)


# --- Refusing a second action ---------------------------------------------------

async def test_a_second_update_is_refused_while_one_runs(settings, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(
        updater_handler, "_run_update", lambda s, name: calls.append(name) or "done"
    )
    context = FakeContext(settings)
    window = maintenance.get(context.bot_data)

    async with window.hold("update of xmrig"):
        query = FakeQuery("upd:run:xmrig")
        await updater_handler.on_updater_callback(FakeUpdate(query=query), context)

    assert calls == []
    assert any("Busy" in text for text in context.bot.sent)
    # The running action owns the menu message; the refusal must not edit it.
    assert query.edits == []


async def test_an_update_holds_the_lock_while_it_runs(settings, monkeypatch):
    seen: list[bool] = []
    context = FakeContext(settings)

    def fake_run(s, name):
        seen.append(maintenance.get(context.bot_data).busy)
        return "done"

    monkeypatch.setattr(updater_handler, "_run_update", fake_run)
    query = FakeQuery("upd:run:xmrig")
    await updater_handler.on_updater_callback(FakeUpdate(query=query), context)

    assert seen == [True]
    assert query.last == "done"
    assert maintenance.get(context.bot_data).quiet() is True


async def test_a_rollback_is_refused_while_an_update_runs(settings, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(
        updater_handler, "_run_rollback", lambda s, name: calls.append(name) or "done"
    )
    context = FakeContext(settings)
    async with maintenance.get(context.bot_data).hold("update of xmrig"):
        query = FakeQuery("rb:run:xmrig")
        await updater_handler.on_rollback_callback(FakeUpdate(query=query), context)
    assert calls == []


async def test_proc_actions_are_refused_while_busy(settings, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(proc, "_apply", lambda s, a, n: calls.append(n) or "ok")
    monkeypatch.setattr(proc.processes, "running_images", lambda names: {n: False for n in names})
    context = FakeContext(settings)
    async with maintenance.get(context.bot_data).hold("update of xmrig"):
        query = FakeQuery("proc:start:xmrig")
        await proc.on_proc_callback(FakeUpdate(query=query), context)
    assert calls == []
    assert any("Busy" in text for text in context.bot.sent)


# --- /proc intent reaches the supervisor -----------------------------------------

async def test_stopping_through_proc_pauses_auto_restart(settings, monkeypatch):
    monkeypatch.setattr(proc, "_apply", lambda s, a, n: "ok")
    monkeypatch.setattr(proc.processes, "running_images", lambda names: {n: False for n in names})
    context = FakeContext(settings)

    await proc.on_proc_callback(FakeUpdate(query=FakeQuery("proc:stop:xmrig")), context)
    assert "xmrig" in statestore.supervisor_state(context.bot_data).held

    await proc.on_proc_callback(FakeUpdate(query=FakeQuery("proc:start:xmrig")), context)
    assert "xmrig" not in statestore.supervisor_state(context.bot_data).held


async def test_an_update_resumes_auto_restart_for_what_it_restarted(settings, monkeypatch):
    monkeypatch.setattr(updater_handler, "_run_update", lambda s, name: "done")
    context = FakeContext(settings)
    statestore.supervisor_state(context.bot_data).hold("xmrig")

    await updater_handler.on_updater_callback(
        FakeUpdate(query=FakeQuery("upd:run:xmrig")), context
    )
    assert "xmrig" not in statestore.supervisor_state(context.bot_data).held


# --- The watcher holds during maintenance ----------------------------------------

async def test_watcher_does_not_query_the_proxy_during_maintenance(
    settings, monkeypatch, tmp_path
):
    watcher_ini = tmp_path / "config_watcher.ini"
    watcher_ini.write_text(
        "[WatcherActive]\nActive = True\n[MinersToWatch]\nMiners = rig-a\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(settings_module, "WATCHER_CONFIG", watcher_ini)

    fetched: list[bool] = []

    async def fake_fetch(state):
        fetched.append(True)
        return []

    monkeypatch.setattr(watcher_handler.proxy_api, "fetch_miners", fake_fetch)

    context = FakeContext(settings)
    context.bot_data[statestore.WATCH_STATE_KEY] = watcher_handler.WatchState(
        online_since={"rig-a": 1.0}
    )
    async with maintenance.get(context.bot_data).hold("restart of xmrig-proxy"):
        pass  # leaves the quiet window running

    await watcher_handler.tick(context)

    assert fetched == []
    assert context.bot.sent == []
    assert "rig-a" in context.bot_data[statestore.WATCH_STATE_KEY].online_since


async def test_watcher_debounces_an_empty_list_outside_maintenance(
    settings, monkeypatch, tmp_path
):
    """Control for the test above: the same setup does query when not quiet,
    and one empty answer is still not reported as DOWN."""
    watcher_ini = tmp_path / "config_watcher.ini"
    watcher_ini.write_text(
        "[WatcherActive]\nActive = True\nDownAfterChecks = 2\n"
        "[MinersToWatch]\nMiners = rig-a\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(settings_module, "WATCHER_CONFIG", watcher_ini)

    fetched: list[bool] = []

    async def fake_fetch(state):
        fetched.append(True)
        return []

    monkeypatch.setattr(watcher_handler.proxy_api, "fetch_miners", fake_fetch)

    context = FakeContext(settings)
    context.bot_data[statestore.WATCH_STATE_KEY] = watcher_handler.WatchState(
        online_since={"rig-a": 1.0}
    )

    await watcher_handler.tick(context)
    assert fetched == [True]
    assert context.bot.sent == []

    await watcher_handler.tick(context)
    assert any("DOWN" in text for text in context.bot.sent)
