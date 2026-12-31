"""Internet outages, the weekly summary, and their switches in /settings."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime

import pytest

from rigmon import constants
from rigmon import settings as settings_module
from rigmon.bot import formatting, guards, historylog, keyboards
from rigmon.bot.handlers import reports
from rigmon.bot.handlers import settings as settings_handler
from rigmon.infra import ini
from rigmon.services import connectivity, history
from rigmon.services.history import Event, History
from tests.fakes import FakeContext, FakeQuery, FakeUpdate, make_settings


def at(day: int, hour: int = 0, minute: int = 0) -> float:
    return datetime(2026, 12, day, hour, minute).timestamp()


SUNDAY = at(27, 18)


@pytest.fixture
def context(tmp_path):
    return FakeContext(make_settings(tmp_path))


@pytest.fixture
def internet(monkeypatch):
    state = {"online": True, "checks": 0}

    async def online():
        state["checks"] += 1
        return state["online"]

    monkeypatch.setattr(connectivity, "online", online)
    return state


# --- Is the internet there? --------------------------------------------------------


@pytest.mark.parametrize(
    ("up", "expected", "tried"),
    [
        (connectivity.HOSTS, True, 1),
        (connectivity.HOSTS[1:2], True, 3),  # Only Telegram is down.
        ((), False, 3),
    ],
)
async def test_one_answer_is_enough(monkeypatch, up, expected, tried):
    calls = []

    async def connect(host, port):
        calls.append(host)
        if host not in up:
            raise OSError("getaddrinfo failed")
        return None, type("W", (), {"close": lambda self: None})()

    monkeypatch.setattr(connectivity.asyncio, "open_connection", connect)
    assert await connectivity.online() is expected
    assert len(calls) == tried


async def test_a_connection_that_hangs_counts_as_down(monkeypatch):
    async def connect(host, port):
        await asyncio.sleep(30)

    monkeypatch.setattr(connectivity.asyncio, "open_connection", connect)
    monkeypatch.setattr(connectivity, "TIMEOUT_SECS", 0.01)
    assert await connectivity.online() is False


# --- Outages -----------------------------------------------------------------------


def _checks(log: History, *results: bool) -> None:
    for index, online in enumerate(results):
        log.note_internet(online, SUNDAY + index * 60)


def test_a_short_drop_is_ignored():
    log = History()
    _checks(log, False, False, True)
    assert log.events == [] and log.unreported == [] and log.offline_since is None


def test_an_outage_lasts_from_the_first_failure_until_it_works():
    log = History()
    _checks(log, True, False, False, False, True)
    assert log.events == [Event("internet", SUNDAY + 60, SUNDAY + 240)]
    assert log.unreported == [(SUNDAY + 60, SUNDAY + 240)]
    assert log.events[0].is_outage


def test_a_crash_during_an_outage_does_not_stretch_it():
    log = History(since=SUNDAY, last_seen=SUNDAY + 180)
    _checks(log, False, False, False)
    log.beat(SUNDAY + 4000)
    assert [(e.key, e.start, e.end) for e in log.events] == [
        ("internet", SUNDAY, SUNDAY + 180),
        ("rig", SUNDAY + 180, SUNDAY + 4000),
    ]
    assert log.offline_since is None


def test_an_outage_survives_a_restart_of_the_bot(tmp_path):
    log = History(last_summary=5.0)
    _checks(log, False, False, False, True, False, False)
    history.save(tmp_path, log)
    assert history.load(tmp_path) == log


async def test_you_are_told_once_when_it_is_back(context, internet, monkeypatch):
    log = historylog.get(context.bot_data)
    log.offline_since, log.offline_checks = time.time() - 4560, 70
    await reports.tick(context)
    [text] = context.bot.sent
    assert text.startswith(f"{constants.GREEN_CIRCLE} <b>Internet is back</b>\nIt was down for 1 h 16 min")
    await reports.tick(context)
    assert len(context.bot.sent) == 1


async def test_a_message_that_does_not_get_through_is_tried_again(context, internet, monkeypatch):
    log = historylog.get(context.bot_data)
    log.unreported = [(SUNDAY, SUNDAY + 600)]
    results = [None, 101]

    async def notify(*args, **kwargs):
        assert kwargs["silent"] is True
        return results.pop(0)

    monkeypatch.setattr(guards, "notify", notify)
    await reports.tick(context)
    assert log.unreported
    await reports.tick(context)
    assert not log.unreported and not results


async def test_switched_off_means_not_checked(tmp_path, internet):
    context = FakeContext(make_settings(tmp_path, internet_alerts=False))
    log = historylog.get(context.bot_data)
    log.offline_since, log.offline_checks = 1.0, 9
    await reports.tick(context)
    assert internet["checks"] == 0 and log.offline_since is None
    assert context.bot.sent == []


# --- When the summary is due ---------------------------------------------------------


@pytest.mark.parametrize(
    ("last", "now", "due"),
    [
        (at(20, 18), at(27, 17, 59), False),
        (at(20, 18), at(27, 18), True),
        (at(27, 18), at(27, 18, 1), False),  # Already sent.
        (at(20, 18), at(28, 17), True),  # The rig was off; a day late is fine.
        (at(20, 18), at(28, 18, 1), False),  # Later than that is not.
        (at(20, 18), at(30, 12), False),
    ],
)
def test_the_summary_is_due_once_a_week(last, now, due):
    assert history.summary_due(last, now, 6, (18, 0)) is due


async def test_a_new_installation_waits_for_its_first_week(context, internet, monkeypatch):
    monkeypatch.setattr(history, "summary_due", lambda *args: True)
    await reports.tick(context)
    assert context.bot.sent == []
    await reports.tick(context)
    assert len(context.bot.sent) == 1 and "Week " in context.bot.sent[0]


async def test_a_summary_that_fails_is_sent_later(context, internet, monkeypatch):
    log = historylog.get(context.bot_data)
    log.last_summary = 1.0
    monkeypatch.setattr(history, "summary_due", lambda *args: True)

    async def notify(*args, **kwargs):
        return None

    monkeypatch.setattr(guards, "notify", notify)
    await reports.tick(context)
    assert log.last_summary == 1.0


async def test_no_summary_when_switched_off(tmp_path, internet, monkeypatch):
    context = FakeContext(make_settings(tmp_path, weekly_summary=False))
    historylog.get(context.bot_data).last_summary = 1.0
    monkeypatch.setattr(history, "summary_due", lambda *args: True)
    await reports.tick(context)
    assert context.bot.sent == []


# --- What it says --------------------------------------------------------------------


def _weeks() -> History:
    log = History(since=at(1))
    for day in range(14, 21):
        log.add_reading(18.0, at(day, 12))
    for day in range(21, 28):
        log.add_reading(17.0 if day == 24 else 18.5, at(day, 12))
    log.events = [
        Event("payout", at(20, 9), at(20, 9), 9.0),  # The week before.
        Event("rig", at(22, 10, 25), at(22, 11, 41)),
        Event("internet", at(24, 3), at(24, 3, 12)),
        Event("payout", at(23, 21), at(23, 21), 0.10234),
        Event("payout", at(26, 21), at(26, 21), 0.1),
        Event("restarted:xmrig", at(25, 5), at(25, 5)),
        Event("start-failed:xmrig", at(25, 5), at(25, 5)),
    ]
    return log


def test_the_whole_summary():
    text = formatting.weekly_message(history.weekly(_weeks(), [], SUNDAY))
    assert text == (
        f"{constants.ORANGE_CIRCLE} <b>Week Dec 21–Dec 27</b>\n"
        "<pre>"
        "Hashrate  18.29 kH/s (+2 %)\n"
        "Best      18.50 kH/s on Mon\n"
        "Lowest    17.00 kH/s on Thu\n"
        "Outages   2 · 1 h 28 min\n"
        "Longest   1 h 16 min\n"
        "Payouts   2 · 0.20234 XMR\n"
        "Restarts  1 automatic"
        "</pre>\n"
        "<i>In brackets: compared with the week before. Every event: /history</i>"
    )


def test_a_quiet_first_day():
    text = formatting.weekly_message(history.weekly(History(since=SUNDAY - 60), [], SUNDAY))
    assert text.startswith(f"{constants.GREEN_CIRCLE} <b>Week Dec 27–Dec 27</b>")
    assert "Hashrate  not recorded\nOutages   none\nPayouts   none</pre>" in text
    assert "compared" not in text


# --- The switches ----------------------------------------------------------------------


async def _press(context, data: str) -> FakeQuery:
    query = FakeQuery(data)
    await settings_handler.on_settings_callback(FakeUpdate(query=query), context)
    return query


def _saved(key: str) -> str | None:
    return ini.read_value(settings_module.MAIN_CONFIG, "Reports", key)


async def test_the_menu_shows_the_current_state(context):
    query = await _press(context, "set:reports")
    assert "Internet outages  on\nWeekly summary    Sunday 6:00 PM" in query.last
    labels = query.labels()
    assert "Turn internet outages off" in labels and "Turn weekly summary off" in labels
    assert f"{constants.BULLET} Sun" in labels and "Mon" in labels
    assert labels[-2:] == ["Back", keyboards.HOME_LABEL]


async def test_switches_work_at_once_and_are_saved(context):
    query = await _press(context, "set:rep:internet:0")
    assert "Internet outages  off" in query.last
    assert context.bot_data["rig_state"].settings.internet_alerts is False
    assert _saved("InternetAlerts") == "False"

    query = await _press(context, "set:rep:weekly:0")
    assert "Weekly summary    off" in query.last
    assert "Mon" not in query.labels()  # No day to pick for something that is off.
    query = await _press(context, "set:rep:weekly:1")
    assert _saved("WeeklySummary") == "True" and "Mon" in query.labels()


async def test_choosing_a_day_never_sends_one_at_once(context, internet):
    historylog.get(context.bot_data).last_summary = 1.0
    query = await _press(context, "set:rep:day:0")
    assert "Monday 6:00 PM" in query.last
    assert _saved("WeeklySummaryDay") == "Monday"
    assert historylog.get(context.bot_data).last_summary == pytest.approx(time.time(), abs=5)
    await reports.tick(context)
    assert context.bot.sent == []


async def test_a_summary_on_request(context):
    query = await _press(context, "set:rep:now")
    assert "The summary is below." in query.last
    assert len(context.bot.sent) == 1 and "Week " in context.bot.sent[0]


@pytest.mark.parametrize("data", ["set:rep", "set:rep:day:9", "set:rep:internet:x", "set:rep:y:1"])
async def test_a_damaged_button_changes_nothing(context, data):
    before = context.bot_data["rig_state"].settings
    await _press(context, data)
    assert context.bot_data["rig_state"].settings == before
    assert _saved("InternetAlerts") is None and _saved("WeeklySummaryDay") is None


# --- config.ini ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "day"), [("Sunday", 6), ("monday", 0), (" Wed ", 2), (None, 6), ("Fr", 6), ("Someday", 6)]
)
def test_the_day(raw, day):
    assert settings_module._weekday(raw) == day


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("18:00", (18, 0)), ("7:05", (7, 5)), (None, (18, 0)), ("24:00", (18, 0)), ("6pm", (18, 0))],
)
def test_the_time(raw, expected):
    assert settings_module._time_of_day(raw) == expected
