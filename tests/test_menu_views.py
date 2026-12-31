"""/proc, /watcher, /settings and /updater as they appear in the chat."""

from __future__ import annotations

from dataclasses import replace

import pytest

from rigmon import settings as settings_module
from rigmon.bot import formatting, keyboards
from rigmon.bot.handlers import alerts, intervals, processes, updater, watcher
from rigmon.domain.models import Miner, WorkerStats
from tests.fakes import FakeContext, FakeMessage, FakeUpdate, make_settings


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_module, "WATCHER_CONFIG", tmp_path / "config_watcher.ini")
    return make_settings(tmp_path)


def body(text):
    """Everything above the Updated line."""
    return text.split("\n\n<i>Updated")[0]


def rows(markup):
    return [[button.text for button in row] for row in markup.inline_keyboard]


REFRESH_HOME = ["🔄 Refresh", "🏠 Home"]
BACK_HOME = ["Back", "🏠 Home"]

# --- /proc -------------------------------------------------------------------------

ALL = {"monerod": True, "p2pool": True, "xmrig-proxy": True, "xmrig": True}


def programs(statuses, **options):
    options.setdefault("configured", set(ALL))
    options.setdefault("supervised", set())
    return formatting.programs_message(statuses, **options)


def test_proc_with_one_program_stopped():
    statuses = {**ALL, "xmrig": False}
    assert body(programs(statuses)) == (
        "🟠 <b>3 of 4 programs running</b>\n\n"
        "<pre>🟢 monerod      running\n"
        "🟢 p2pool       running\n"
        "🟢 xmrig-proxy  running\n"
        "🔴 xmrig        stopped</pre>"
    )
    assert rows(keyboards.proc_menu(statuses, node_as_unit=True)) == [
        ["Stop monerod + p2pool", "Restart"],
        ["Stop xmrig-proxy", "Restart"],
        ["Start xmrig"],
        REFRESH_HOME,
    ]


def test_the_programs_are_listed_in_starting_order():
    assert list(ALL) == list(processes.MANAGED)


@pytest.mark.parametrize(
    ("statuses", "first"),
    [
        (ALL, "🟢 <b>All 4 programs running</b>"),
        (dict.fromkeys(ALL, False), "🔴 <b>No programs running</b>"),
    ],
)
def test_proc_all_or_nothing(statuses, first):
    assert programs(statuses).split("\n")[0] == first


def test_an_unused_program_is_not_a_problem():
    text = programs({**ALL, "p2pool": False}, configured={"monerod", "xmrig", "xmrig-proxy"})
    assert text.startswith("🟢 <b>All 3 programs running</b>")
    assert "⚫ p2pool       not configured" in text


def test_proc_says_what_restarts_by_itself():
    text = programs(
        {**ALL, "xmrig": False}, supervised={"xmrig", "xmrig-proxy"}, held=frozenset({"xmrig"})
    )
    assert "Restarts by itself: xmrig-proxy\n" in text
    assert "Stopped here, so not restarted: xmrig\n" in text


def test_proc_says_when_the_node_cannot_be_started():
    assert "MonerodPackage" in programs(ALL, can_start_node=False)
    assert "MonerodPackage" not in programs(ALL)


# --- /watcher ----------------------------------------------------------------------

def _miner(name):
    return Miner(miner_id=name, rig_id=name, user="w", stats=WorkerStats(name=name, connections=1))


async def open_watcher(settings, monkeypatch, watched, miners, active=True):
    async def fetch(state):
        return miners

    monkeypatch.setattr(watcher.proxy_api, "fetch_miners", fetch)
    for name in watched:
        watcher.add_watched(name)
    watcher.set_active(active)
    context = FakeContext(settings)
    await watcher.watcher_menu(FakeUpdate(message=FakeMessage("/watcher")), context)
    return body(context.bot.sent[-1]), rows(context.bot.markups[-1])


@pytest.mark.asyncio
async def test_watcher_shows_who_is_online(settings, monkeypatch):
    settings_module.WATCHER_CONFIG.write_text(
        "[WatcherActive]\nCheckIntervalSecs = 300\nDownAfterChecks = 2\n", encoding="utf-8"
    )
    text, buttons = await open_watcher(
        settings, monkeypatch, ["rig-a", "rig-d"], [_miner("RIG-A"), _miner("other")]
    )
    assert text == (
        "🟢 <b>Monitoring is on · 2 miners</b>\n\n"
        "<pre>🟢 rig-a   online\n"
        "🔴 rig-d   offline</pre>\n\n"
        "Checked every 5 min · alert after 2 missed checks"
    )
    assert buttons == [["Turn off", "Add miner"], ["Remove a miner"], REFRESH_HOME]


@pytest.mark.asyncio
async def test_watcher_while_the_proxy_is_silent(settings, monkeypatch):
    text, _ = await open_watcher(settings, monkeypatch, ["rig-a"], None)
    assert "⚫ rig-a   unknown" in text
    assert "xmrig-proxy is not answering" in text
    assert "offline" not in text


@pytest.mark.asyncio
async def test_watcher_off_and_empty(settings, monkeypatch):
    text, buttons = await open_watcher(settings, monkeypatch, [], [], active=False)
    assert text.startswith("🔴 <b>Monitoring is off · no miners added</b>")
    assert "/watch NAME" in text
    assert buttons == [["Turn on", "Add miner"], REFRESH_HOME]


def test_a_long_list_and_a_hostile_name_fit():
    wallet = "4" + "A" * 94
    miners = [("<b>", True)] + [(f"{wallet}{i}", False) for i in range(200)]
    text = formatting.monitoring_message(miners, active=True, interval_secs=60, down_after=1)
    assert len(text) <= 4096
    assert "&lt;b&gt;" in text
    assert "+141 more" in text


# --- /settings ---------------------------------------------------------------------

def test_the_alert_thresholds(settings):
    assert alerts.thresholds_body(settings).startswith(
        "<b>Alert thresholds</b>\n"
        "<pre>      Warning  Critical   Clear\n"
        "CPU     80 °C     95 °C   75 °C\n"
        "VRM     90 °C    105 °C   70 °C\n"
        "Disk    20 GB     10 GB       –</pre>\n"
    )
    assert rows(keyboards.settings_back()) == [BACK_HOME]


def test_disabled_alerts_are_mentioned(settings):
    off = replace(settings, alerts=replace(settings.alerts, enabled=False))
    assert "Alerts are off" in alerts.thresholds_body(off)
    assert alerts.alerts_body(off, {}).startswith("🔴 <b>Alerts are off</b>")


def test_the_check_intervals(settings):
    settings_module.WATCHER_CONFIG.write_text(
        "[WatcherActive]\nCheckIntervalSecs = 90\n", encoding="utf-8"
    )
    fast = replace(settings, alerts=replace(settings.alerts, check_interval_secs=120))
    assert intervals.intervals_body(FakeContext(fast)) == (
        "<b>Check intervals</b>\n<pre>Miners    every 90 s\nAlerts    every 2 min</pre>"
    )
    assert "Alerts    off" in intervals.intervals_body(FakeContext(fast, jobs=("watcher",)))
    assert rows(keyboards.interval_jobs_menu()) == [["Miners", "Alerts"], BACK_HOME]


# --- /updater ----------------------------------------------------------------------

def test_updater_lists_what_is_installed(settings, monkeypatch):
    xmrig = settings.software["xmrig"]
    names = ("monerod", "p2pool", "xmrig", "xmrig-proxy")
    many = replace(settings, software={name: replace(xmrig, name=name) for name in names})
    versions = {"monerod": "v0.18.4.3", "p2pool": "v4.12", "xmrig": "v6.24.0",
                "xmrig-proxy": "unknown (binary dated 2026-01-01)"}
    monkeypatch.setattr(
        updater.updater, "installed_version", lambda paths: versions[paths.name]
    )
    monkeypatch.setattr(updater.updater, "has_backup", lambda paths: paths.name == "xmrig")

    text, markup = updater._menu_content(many)
    assert text == (
        "<b>Update a program</b>\n"
        "<pre>monerod       v0.18.4.3\n"
        "p2pool        v4.12\n"
        "xmrig         v6.24.0\n"
        "xmrig-proxy   unknown</pre>\n"
        "Previous version stored: xmrig"
    )
    assert rows(markup) == [["monerod", "p2pool"], ["xmrig", "xmrig-proxy"],
                            ["Roll back", "🏠 Home"]]


# --- The last row ------------------------------------------------------------------

@pytest.mark.parametrize(
    "markup",
    [keyboards.settings_menu(), keyboards.power_menu(), keyboards.debug_menu(),
     keyboards.updater_menu()],
)
def test_main_menus_end_with_home(markup):
    assert rows(markup)[-1] == ["🏠 Home"]


@pytest.mark.parametrize(
    "markup",
    [keyboards.api_menu(currently_closed=True), keyboards.interval_presets_menu("alerts"),
     keyboards.rollback_menu(("xmrig",)), keyboards.watcher_remove_menu(("rig-a",))],
)
def test_submenus_end_with_back_and_home(markup):
    assert rows(markup)[-1] == BACK_HOME


@pytest.mark.parametrize(
    "markup",
    [keyboards.updater_confirm("xmrig"), keyboards.rollback_confirm("xmrig"),
     keyboards.power_confirm("off", "t"), keyboards.debug_reset_confirm()],
)
def test_confirmations_end_with_cancel(markup):
    assert rows(markup)[-1] == ["Cancel"]
