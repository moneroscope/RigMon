"""Behavioural tests for the remaining callback handlers.

Every callback the bot registers is driven here with a fake query. This is the
tier that was missing: unit tests covered the functions handlers call, but not
the handler bodies, so a handler could reference a deleted function or pass an
invalid argument and the suite stayed green.
"""

from __future__ import annotations

import pytest

from rigmon import constants
from rigmon.bot import keyboards
from rigmon.bot.handlers import admin, diagnostics
from rigmon.bot.handlers import processes as proc
from rigmon.bot.handlers import settings as settings_handler
from rigmon.bot.handlers import watcher as watcher_handler
from tests.fakes import FakeContext, FakeMessage, FakeQuery, FakeUpdate, make_settings

pytestmark = pytest.mark.asyncio


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


@pytest.fixture(autouse=True)
def proxy_miners(monkeypatch):
    """What xmrig-proxy reports when /watcher asks; nobody is mining."""

    async def fetch(state):
        return []

    monkeypatch.setattr(watcher_handler.proxy_api, "fetch_miners", fetch)


async def drive(handler, data, settings, bot_data=None):
    query = FakeQuery(data)
    context = FakeContext(settings, bot_data)
    await handler(FakeUpdate(query=query), context)
    return query, context


# --- Every callback answers its query --------------------------------------

@pytest.mark.parametrize(
    "handler,data",
    [
        (admin.on_api_callback, "api:cancel"),
        (admin.on_power_callback, "pwr:cancel"),
        (proc.on_proc_callback, "proc:cancel"),
        (settings_handler.on_settings_callback, "set:cancel"),
        (diagnostics.on_debug_callback, "dbg:cancel"),
        (watcher_handler.on_watcher_callback, "wat:cancel"),
    ],
)
async def test_callbacks_answer_the_query(handler, data, settings):
    """An unanswered callback leaves a spinner on the button."""
    query, _ = await drive(handler, data, settings)
    assert query.answered is True


@pytest.mark.parametrize(
    "handler,data",
    [
        (admin.on_api_callback, "api:cancel"),
        (admin.on_power_callback, "pwr:cancel"),
        (proc.on_proc_callback, "proc:cancel"),
        (settings_handler.on_settings_callback, "set:cancel"),
        (diagnostics.on_debug_callback, "dbg:cancel"),
        (watcher_handler.on_watcher_callback, "wat:cancel"),
    ],
)
async def test_cancel_renders_something(handler, data, settings):
    query, _ = await drive(handler, data, settings)
    assert query.last


# --- Settings ---------------------------------------------------------------

async def test_settings_menu_route(settings):
    query, _ = await drive(settings_handler.on_settings_callback, "set:menu", settings)
    assert "Settings" in query.last


async def test_settings_alerts_route_shows_both_bands(settings):
    query, _ = await drive(settings_handler.on_settings_callback, "set:alerts", settings)
    assert "CPU     80 °C     95 °C   75 °C" in query.last
    assert "VRM     90 °C    105 °C   70 °C" in query.last


async def test_settings_intervals_route_lists_both_jobs(settings):
    query, _ = await drive(
        settings_handler.on_settings_callback, "set:intervals", settings
    )
    assert "Miners    every" in query.last
    assert "Alerts    every" in query.last


async def test_interval_presets_are_offered(settings):
    query, _ = await drive(
        settings_handler.on_settings_callback, "set:int:watcher", settings
    )
    assert query.labels()[:4] == ["1 min", "2 min", "5 min", "10 min"]


async def test_setting_an_interval_reschedules_the_job(settings):
    query, context = await drive(
        settings_handler.on_settings_callback, "set:setint:watcher:120", settings
    )
    assert "every 2 min" in query.last
    assert ("watcher", 120) in context.job_queue.scheduled


@pytest.mark.parametrize(
    "data", ["set:setint:nonsense:60", "set:setint:alerts:5", "set:setint:watcher:999999"]
)
async def test_an_invalid_interval_button_writes_nothing(settings, monkeypatch, tmp_path, data):
    """An unknown job used to be written into [Alerts], then crash on a KeyError."""
    from rigmon import settings as settings_module

    main = tmp_path / "config.ini"
    watcher_ini = tmp_path / "config_watcher.ini"
    monkeypatch.setattr(settings_module, "MAIN_CONFIG", main)
    monkeypatch.setattr(settings_module, "WATCHER_CONFIG", watcher_ini)

    query, context = await drive(settings_handler.on_settings_callback, data, settings)
    assert "Invalid interval" in query.last
    assert not main.exists()
    assert not watcher_ini.exists()
    assert context.job_queue.scheduled == []


async def test_an_unknown_interval_job_is_rejected(settings):
    query, _ = await drive(
        settings_handler.on_settings_callback, "set:int:nonsense", settings
    )
    assert "Unknown" in query.last


# --- Power ------------------------------------------------------------------

async def test_power_ask_issues_a_confirmation(settings):
    query, context = await drive(admin.on_power_callback, "pwr:ask:off", settings)
    assert "shut down" in query.last.lower()
    assert context.user_data.get("pending_power") is not None


async def test_a_stale_power_token_is_rejected(settings):
    """A button from an old message must not still fire."""
    query, _ = await drive(admin.on_power_callback, "pwr:off:staletoken", settings)
    assert "expired" in query.last.lower()


async def test_cancelling_power_clears_the_pending_token(settings):
    query = FakeQuery("pwr:ask:restart")
    context = FakeContext(settings)
    await admin.on_power_callback(FakeUpdate(query=query), context)
    assert context.user_data.get("pending_power")

    cancel = FakeQuery("pwr:cancel")
    await admin.on_power_callback(FakeUpdate(query=cancel), context)
    assert context.user_data.get("pending_power") is None


# --- Processes --------------------------------------------------------------

async def test_proc_refresh_lists_every_managed_process(settings, monkeypatch):
    monkeypatch.setattr(proc.processes, "running_images", lambda names: {n: False for n in names})
    query, _ = await drive(proc.on_proc_callback, "proc:refresh", settings)
    for name in proc.MANAGED:
        assert name in query.last


async def test_proc_rejects_an_unknown_process(settings, monkeypatch):
    monkeypatch.setattr(proc.processes, "running_images", lambda names: {n: False for n in names})
    query, _ = await drive(proc.on_proc_callback, "proc:start:nonsense", settings)
    assert "Unknown program" in query.last


# --- Debug ------------------------------------------------------------------

async def test_debug_menu_route(settings):
    query, _ = await drive(diagnostics.on_debug_callback, "dbg:menu", settings)
    assert "Debug" in query.last


async def test_debug_log_route_handles_a_missing_file(settings):
    query, _ = await drive(diagnostics.on_debug_callback, "dbg:log", settings)
    assert "No log file" in query.last


async def test_state_reset_is_confirmed_before_acting(settings):
    query, _ = await drive(diagnostics.on_debug_callback, "dbg:askreset", settings)
    assert "?" in query.last
    assert any("Yes" in label for label in query.labels())


# --- Watcher ----------------------------------------------------------------

async def test_watcher_add_prompts_for_a_name(settings):
    query, context = await drive(watcher_handler.on_watcher_callback, "wat:add", settings)
    assert "name" in query.last.lower()
    assert context.user_data.get(watcher_handler.AWAITING_NAME_KEY) is True


async def test_a_typed_name_is_only_captured_after_pressing_add(settings):
    """Otherwise every message would be treated as a miner name."""
    message = FakeMessage("some unrelated text")
    context = FakeContext(settings)
    await watcher_handler.on_name_message(FakeUpdate(message=message), context)
    assert message.replies == []
    assert context.bot.sent == []


async def test_cancelling_add_clears_the_flag(settings):
    query = FakeQuery("wat:add")
    context = FakeContext(settings)
    await watcher_handler.on_watcher_callback(FakeUpdate(query=query), context)
    cancel = FakeQuery("wat:cancel")
    await watcher_handler.on_watcher_callback(FakeUpdate(query=cancel), context)
    assert context.user_data.get(watcher_handler.AWAITING_NAME_KEY) is None


async def test_remove_button_removes_the_named_miner(settings, monkeypatch, tmp_path):
    from rigmon import settings as settings_module

    ini_file = tmp_path / "config_watcher.ini"
    ini_file.write_text("[MinersToWatch]\nMiners = rig-a, rig-b\n", encoding="utf-8")
    monkeypatch.setattr(settings_module, "WATCHER_CONFIG", ini_file)

    query, _ = await drive(
        watcher_handler.on_watcher_callback,
        f"wat:rm:{keyboards.watch_key('rig-b')}",
        settings,
    )
    assert watcher_handler.watched_miners() == ["rig-a"]
    assert "rig-b" in query.last


async def test_the_remove_screen_lists_each_miner(settings, monkeypatch, tmp_path):
    from rigmon import settings as settings_module

    ini_file = tmp_path / "config_watcher.ini"
    ini_file.write_text("[MinersToWatch]\nMiners = rig-a, rig-b\n", encoding="utf-8")
    monkeypatch.setattr(settings_module, "WATCHER_CONFIG", ini_file)

    query, _ = await drive(watcher_handler.on_watcher_callback, "wat:remove", settings)
    assert query.labels() == ["Remove rig-a", "Remove rig-b", "Back", keyboards.HOME_LABEL]
    assert watcher_handler.watched_miners() == ["rig-a", "rig-b"]


async def test_a_stale_remove_button_removes_nothing(settings, monkeypatch, tmp_path):
    """The list changed after the button was drawn: never remove a neighbour."""
    from rigmon import settings as settings_module

    ini_file = tmp_path / "config_watcher.ini"
    ini_file.write_text("[MinersToWatch]\nMiners = rig-a, rig-c\n", encoding="utf-8")
    monkeypatch.setattr(settings_module, "WATCHER_CONFIG", ini_file)

    query, _ = await drive(
        watcher_handler.on_watcher_callback,
        f"wat:rm:{keyboards.watch_key('rig-b')}",
        settings,
    )
    assert watcher_handler.watched_miners() == ["rig-a", "rig-c"]
    assert "Nothing was removed" in query.last


# --- Intervals ----------------------------------------------------------------

async def test_a_new_alert_interval_is_shown_straight_away(settings, monkeypatch, tmp_path):
    """Settings is frozen; the display kept the old value until a restart."""
    from rigmon import settings as settings_module

    monkeypatch.setattr(settings_module, "MAIN_CONFIG", tmp_path / "config.ini")
    assert settings.alerts.check_interval_secs != 300

    _, context = await drive(
        settings_handler.on_settings_callback, "set:setint:alerts:300", settings
    )
    assert context.bot_data["rig_state"].settings.alerts.check_interval_secs == 300
    assert ("alerts", 300) in context.job_queue.scheduled

    query = FakeQuery("set:int:alerts")
    await settings_handler.on_settings_callback(FakeUpdate(query=query), context)
    assert "every 5 min" in query.last


# --- Critical temperature ---------------------------------------------------------

async def test_critical_shutdown_stops_xmrig_first_and_pauses_auto_restart(
    settings, monkeypatch
):
    from rigmon.bot import statestore
    from rigmon.bot.handlers import alerts as alert_handlers

    order: list[str] = []
    monkeypatch.setattr(
        alert_handlers.processes, "kill_xmrig", lambda: order.append("kill") or True
    )
    monkeypatch.setattr(
        alert_handlers.processes,
        "shutdown_computer",
        lambda delay: order.append(f"shutdown:{delay}") or True,
    )
    context = FakeContext(settings)
    await alert_handlers._critical_shutdown(context, 1)

    assert order == ["kill", "shutdown:30"]
    assert "xmrig" in statestore.supervisor_state(context.bot_data).held
    assert context.bot.sent == []


async def test_a_failed_critical_shutdown_is_reported(settings, monkeypatch):
    from rigmon.bot.handlers import alerts as alert_handlers

    monkeypatch.setattr(alert_handlers.processes, "kill_xmrig", lambda: True)
    monkeypatch.setattr(alert_handlers.processes, "shutdown_computer", lambda delay: False)
    context = FakeContext(settings)
    await alert_handlers._critical_shutdown(context, 1)
    assert any("shutdown command failed" in text for text in context.bot.sent)


def test_the_critical_message_explains_how_to_abort():
    from rigmon.services import alerts
    from rigmon.settings import AlertSettings

    raised = alerts.evaluate_temperature(
        alerts.AlertState(), 99.0, AlertSettings(temp_critical_action="shutdown")
    )
    assert "/cancel_power" in raised[0].text
    assert "30 seconds" in raised[0].text


# --- Refresh buttons ------------------------------------------------------------

def _patch_proxy(monkeypatch, miners_count=1):
    from rigmon.bot.handlers import status
    from rigmon.domain.models import Miner, WorkerStats

    def make(index):
        stats = WorkerStats(name=f"rig-{index}", connections=1, accepted=index)
        return Miner(miner_id=str(index), rig_id=f"rig-{index}", user="w", stats=stats)

    miners_list = [make(i) for i in range(miners_count)]

    async def fake_fetch(state):
        return miners_list, [m.stats for m in miners_list]

    monkeypatch.setattr(status.proxy_api, "fetch_miners_and_workers", fake_fetch)


async def test_miners_command_carries_a_refresh_button(settings, monkeypatch):
    from rigmon.bot.handlers import status

    _patch_proxy(monkeypatch)
    context = FakeContext(settings)
    await status.miners(FakeUpdate(message=FakeMessage("/miners")), context)

    assert "Updated" in context.bot.sent[-1]
    markup = context.bot.markups[-1]
    callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert callbacks == [f"{keyboards.NS_VIEW}:miners", f"{keyboards.NS_HOME}:menu"]


async def test_refresh_edits_the_same_message(settings, monkeypatch):
    from rigmon.bot.handlers import views

    _patch_proxy(monkeypatch)
    query, context = await drive(views.on_view_callback, "view:miners", settings)

    assert query.answered is True
    assert "rig-0 ·" in query.last
    assert "Updated" in query.last
    assert query.labels() == [f"{constants.REFRESH} Refresh", keyboards.HOME_LABEL]
    assert context.bot.sent == []


async def test_each_shortcut_refreshes_its_own_section(settings, monkeypatch):
    from rigmon.bot.handlers import views

    _patch_proxy(monkeypatch)
    query, _ = await drive(views.on_view_callback, "view:offline", settings)
    assert "No offline miners." in query.last
    assert "rig-0 ·" not in query.last


async def test_a_long_refresh_is_resent_below_and_the_old_button_removed(
    settings, monkeypatch
):
    """Editing can only replace one message; a multi-part view goes below."""
    from rigmon.bot.handlers import views

    _patch_proxy(monkeypatch, miners_count=30)
    query, context = await drive(views.on_view_callback, "view:miners", settings)

    assert query.keyboard_cleared is True
    assert query.edits == []
    assert len(context.bot.sent) > 1
    # Only the last part carries the button.
    assert context.bot.markups[-1] is not None
    assert all(markup is None for markup in context.bot.markups[:-1])


async def test_refresh_of_health(settings, monkeypatch):
    from rigmon.bot.handlers import diagnostics, views

    async def fake_health(context):
        return ["<b>All systems normal</b>\n\n<i>Updated 12:00:00</i>"]

    monkeypatch.setattr(diagnostics, "health_content", fake_health)
    query, _ = await drive(views.on_view_callback, "view:health", settings)
    assert "All systems normal" in query.last
    assert query.labels() == [f"{constants.REFRESH} Refresh", keyboards.HOME_LABEL]


async def test_an_unknown_view_leaves_the_message_alone(settings):
    from rigmon.bot.handlers import views

    query, _ = await drive(views.on_view_callback, "view:nonsense", settings)
    assert query.answered is True
    assert query.edits == []
    assert query.keyboard_cleared is True


def test_updated_line_shows_the_time():
    from datetime import datetime

    from rigmon.bot import formatting

    line = formatting.updated_line(datetime(2026, 11, 8, 9, 5, 7))
    assert line == "<i>Updated 9:05:07 AM</i>"


# --- Keyboards reachable from every rendered menu ---------------------------

async def test_rendered_keyboards_only_use_registered_namespaces(settings, monkeypatch):
    monkeypatch.setattr(proc.processes, "running_images", lambda names: {n: False for n in names})
    registered = {
        keyboards.NS_API,
        keyboards.NS_POWER,
        keyboards.NS_UPDATER,
        keyboards.NS_WATCHER,
        keyboards.NS_PROC,
        keyboards.NS_ROLLBACK,
        keyboards.NS_SETTINGS,
        keyboards.NS_DEBUG,
        keyboards.NS_VIEW,
        keyboards.NS_WALLETS,
        keyboards.NS_HOME,
    }
    routes = [
        (settings_handler.on_settings_callback, "set:menu"),
        (settings_handler.on_settings_callback, "set:intervals"),
        (proc.on_proc_callback, "proc:refresh"),
        (diagnostics.on_debug_callback, "dbg:menu"),
        (admin.on_power_callback, "pwr:ask:off"),
    ]
    for handler, data in routes:
        query, _ = await drive(handler, data, settings)
        markup = query.last_markup
        if markup is None:
            continue
        for row in markup.inline_keyboard:
            for button in row:
                assert button.callback_data.split(":")[0] in registered
