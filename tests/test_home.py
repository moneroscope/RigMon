"""The Home screen, the quick keyboard, the verdict line and relative times."""

from __future__ import annotations

import pytest
from telegram import ReplyKeyboardMarkup, ReplyKeyboardRemove

from rigmon import constants
from rigmon.bot import formatting, keyboards
from rigmon.bot.handlers import home
from rigmon.bot.handlers import processes as proc
from rigmon.bot.handlers import status
from rigmon.domain.models import Miner, NodeInfo, RigSummary, WorkerStats
from tests.fakes import FakeContext, FakeMessage, FakeQuery, FakeUpdate, make_settings

NOW = 1_800_000_000.0


def _workers(up=2, down=0):
    recent = int((NOW - 600) * 1000)
    return [
        WorkerStats(name=f"rig-{i}", connections=1, hashrate_1m=5.0) for i in range(up)
    ] + [
        WorkerStats(name=f"down-{i}", connections=0, last_hash=recent) for i in range(down)
    ]


# --- Keyboards -----------------------------------------------------------------

def test_home_grid_has_every_screen_three_to_a_row():
    markup = keyboards.home_menu()
    rows = markup.inline_keyboard
    assert all(len(row) <= 3 for row in rows)
    callbacks = [button.callback_data for row in rows for button in row]
    assert len(callbacks) == len(keyboards.HOME_BUTTONS)
    for data in callbacks:
        assert data.startswith(f"{keyboards.NS_HOME}:")
        assert len(data.encode()) <= 64


def test_every_home_button_has_a_screen():
    for screen, _ in keyboards.HOME_BUTTONS:
        assert screen in home.SCREENS, screen


def test_quick_keyboard_is_persistent_and_maps_back():
    markup = keyboards.quick_keyboard()
    assert isinstance(markup, ReplyKeyboardMarkup)
    assert markup.is_persistent is True
    labels = [button.text for row in markup.keyboard for button in row]
    mapping = keyboards.quick_labels()
    assert set(labels) == set(mapping)
    assert mapping[keyboards.HOME_LABEL] == "menu"
    assert set(mapping.values()) - {"menu"} == set(keyboards.QUICK_SCREENS)


def test_quick_labels_cannot_be_mistaken_for_commands_or_names():
    for label in keyboards.quick_labels():
        assert not label.startswith("/")
        assert " " in label  # an emoji and a word, unlike a miner name


# --- Opening screens ---------------------------------------------------------------

@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


def _patch_proxy(monkeypatch):
    stats = WorkerStats(name="rig-a", connections=1, hashrate_1m=5.0)
    miners = [Miner(miner_id="1", rig_id="rig-a", user="w", stats=stats)]

    async def fetch_both(state):
        return miners, [stats]

    async def fetch_workers(state):
        return [stats]

    monkeypatch.setattr(status.proxy_api, "fetch_miners_and_workers", fetch_both)
    monkeypatch.setattr(home.proxy_api, "fetch_workers", fetch_workers)


@pytest.mark.asyncio
async def test_home_command_shows_verdict_and_grid(settings, monkeypatch):
    _patch_proxy(monkeypatch)
    context = FakeContext(settings)
    await home.home(FakeUpdate(message=FakeMessage("/home")), context)
    text = context.bot.sent[-1]
    assert text.startswith(constants.GREEN_CIRCLE)
    assert "1 rig mining" in text
    assert context.bot.markups[-1] is not None


@pytest.mark.asyncio
async def test_start_turns_the_quick_keyboard_on_then_shows_home(settings, monkeypatch):
    _patch_proxy(monkeypatch)
    context = FakeContext(settings)
    await home.start(FakeUpdate(message=FakeMessage("/start")), context)
    assert isinstance(context.bot.markups[0], ReplyKeyboardMarkup)
    assert "RigMon" in context.bot.sent[-1]


@pytest.mark.asyncio
async def test_keyboard_off_removes_it(settings):
    context = FakeContext(settings)
    context.args = ["off"]
    await home.keyboard(FakeUpdate(message=FakeMessage("/keyboard off")), context)
    assert isinstance(context.bot.markups[-1], ReplyKeyboardRemove)


@pytest.mark.asyncio
async def test_a_home_button_opens_its_screen_below(settings, monkeypatch):
    _patch_proxy(monkeypatch)
    query = FakeQuery("home:miners")
    context = FakeContext(settings)
    await home.on_home_callback(FakeUpdate(query=query), context)
    assert query.answered is True
    assert query.edits == []  # the grid stays for the next tap
    assert "Active Miners" in context.bot.sent[-1]


@pytest.mark.asyncio
async def test_menu_screens_open_from_a_button_too(settings, monkeypatch):
    """/proc, /settings, /debug and /power used to need a typed command."""
    monkeypatch.setattr(
        proc.processes, "running_images", lambda names: {n: False for n in names}
    )
    for screen, expected in (
        ("proc", "Processes"),
        ("settings", "Settings"),
        ("debug", "Debug"),
        ("power", "Power"),
    ):
        context = FakeContext(settings)
        await home.on_home_callback(FakeUpdate(query=FakeQuery(f"home:{screen}")), context)
        assert context.bot.sent, screen
        assert expected in context.bot.sent[-1], screen


@pytest.mark.asyncio
async def test_a_quick_keyboard_tap_opens_its_screen(settings, monkeypatch):
    _patch_proxy(monkeypatch)
    label = next(
        label for label, screen in keyboards.quick_labels().items() if screen == "miners"
    )
    context = FakeContext(settings)
    await home.on_quick_button(FakeUpdate(message=FakeMessage(label)), context)
    assert "Active Miners" in context.bot.sent[-1]


@pytest.mark.asyncio
async def test_other_text_is_ignored_by_the_quick_keyboard(settings):
    context = FakeContext(settings)
    await home.on_quick_button(FakeUpdate(message=FakeMessage("rig-a")), context)
    assert context.bot.sent == []


# --- The verdict line ----------------------------------------------------------------

def test_fleet_verdict_all_mining():
    line = formatting.fleet_verdict(_workers(up=3), now=NOW)
    assert line.startswith(constants.GREEN_CIRCLE)
    assert "3 rigs mining" in line
    assert "15.00 kH/s" in line


def test_fleet_verdict_some_down():
    line = formatting.fleet_verdict(_workers(up=2, down=1), now=NOW)
    assert line.startswith(constants.ORANGE_CIRCLE)
    assert "1 down" in line


def test_fleet_verdict_nothing_mining_and_unreachable():
    assert formatting.fleet_verdict(_workers(up=0, down=2), now=NOW).startswith(
        constants.RED_CIRCLE
    )
    assert "not answering" in formatting.fleet_verdict(None)


def test_miners_view_opens_with_the_verdict():
    workers = _workers(up=1)
    miners = [Miner(miner_id="1", rig_id="rig-0", stats=workers[0])]
    first_line = formatting.miners_messages(miners, workers)[0].split("\n")[0]
    assert first_line.startswith(constants.GREEN_CIRCLE)


def test_rig_verdict_reports_the_worst_problem():
    healthy = formatting.rig_verdict(
        NodeInfo(height=1, synchronized=True), RigSummary(hashrate_1m=18.4), 55.0
    )
    assert healthy.startswith(constants.GREEN_CIRCLE)
    assert "Node synced" in healthy and "18.40 kH/s" in healthy

    warm = formatting.rig_verdict(
        NodeInfo(height=1, synchronized=False), RigSummary(hashrate_1m=18.4), 70.0
    )
    assert warm.startswith(constants.ORANGE_CIRCLE)
    assert "not synced" in warm and "warm" in warm

    down = formatting.rig_verdict(None, None, 90.0)
    assert down.startswith(constants.RED_CIRCLE)


def test_rig_view_starts_with_the_verdict():
    body = formatting.rig_view(
        NodeInfo(height=1, synchronized=True),
        150.0,
        RigSummary(hashrate_1m=18.4),
        uptime_secs=60,
        free_disk_gib=100.0,
        cpu_temp=55.0,
    )
    assert body.startswith(constants.GREEN_CIRCLE)


def test_earnings_view_starts_with_the_verdict():
    from rigmon.services.earnings import Earnings

    record = Earnings(paid_xmr=1.5, due_xmr=0.0123, total_xmr=1.5123, price_eur=150.0)
    body = formatting.earnings_view(record, {}, [])
    first = body.split("\n")[0]
    assert first.startswith(constants.GREEN_CIRCLE)
    assert "Unpaid 0.0123 XMR" in first
    assert formatting.earnings_view(None, {}, []).startswith(constants.RED_CIRCLE)


# --- Relative times -------------------------------------------------------------------

@pytest.mark.parametrize(
    "seconds,text",
    [
        (5, "5 s"),
        (60, "1 min"),
        (12 * 60 + 30, "12 min"),
        (2 * 3600, "2 h"),
        (2 * 3600 + 5 * 60, "2 h 5 min"),
        (3 * 86400, "3 d"),
        (3 * 86400 + 4 * 3600 + 59, "3 d 4 h"),
    ],
)
def test_short_duration(seconds, text):
    assert formatting.short_duration(seconds) == text


@pytest.mark.parametrize(
    "seconds,text",
    [(None, "never"), (10, "just now"), (720, "12 min ago"), (7500, "2 h 5 min ago")],
)
def test_ago(seconds, text):
    assert formatting.ago(seconds) == text


def test_last_seen_understands_milliseconds_and_seconds():
    assert formatting.last_seen(int((NOW - 720) * 1000), now=NOW) == "12 min ago"
    assert formatting.last_seen(int(NOW - 720), now=NOW) == "12 min ago"
    assert formatting.last_seen(0, now=NOW) == "never"


def test_live_shows_how_long_each_rig_has_been_down():
    text = formatting.live_status(
        summary=RigSummary(hashrate_1m=10.0),
        workers=_workers(up=1, down=1),
        node=NodeInfo(height=1, synchronized=True),
        cpu_c=50.0,
        vrm_c=None,
        unpaid_xmr=None,
        price_eur=None,
        now=NOW,
    )
    assert "down-0 (10 min ago)" in text
