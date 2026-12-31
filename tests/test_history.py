"""/history: what is recorded, how outages add up, and the screen."""

from __future__ import annotations

import json
import time
from datetime import date, datetime

import pytest

from rigmon import constants
from rigmon.bot import formatting, historylog, incidents, keyboards, maintenance, statestore
from rigmon.bot.handlers import history as handler
from rigmon.bot.handlers import payouts as payout_handler
from rigmon.bot.handlers import supervisor as supervisor_handler
from rigmon.bot.handlers import views
from rigmon.domain.models import RigSummary
from rigmon.services import history, payouts, supervisor
from rigmon.services.history import Event, History
from tests.fakes import FakeContext, FakeMessage, FakeQuery, FakeUpdate, make_settings


def at(day: int, hour: int = 0, minute: int = 0, month: int = 12) -> float:
    return datetime(2026, month, day, hour, minute).timestamp()


NOW = at(31, 19, 40)  # A Thursday.


@pytest.fixture
def context(tmp_path):
    return FakeContext(make_settings(tmp_path))


# --- Recording ---------------------------------------------------------------------


def test_the_first_beat_is_not_an_outage():
    log = History()
    log.beat(NOW)
    assert log.events == [] and log.since == NOW


@pytest.mark.parametrize(("gap", "outages"), [(60, 0), (299, 0), (300, 1), (4560, 1)])
def test_a_long_silence_is_the_rig_being_offline(gap, outages):
    log = History(since=NOW, last_seen=NOW)
    log.beat(NOW + gap)
    assert len(log.events) == outages
    if outages:
        assert log.events[0] == Event(history.KEY_RIG, NOW, NOW + gap)


def test_a_clock_set_back_is_harmless():
    log = History(since=NOW, last_seen=NOW, last_reading=NOW)
    log.beat(NOW - 7200)
    assert log.events == [] and log.last_seen == NOW - 7200
    assert log.reading_due(NOW - 7200)


def test_a_reading_is_due_every_ten_minutes():
    log = History(last_reading=NOW)
    assert not log.reading_due(NOW + 540)
    assert log.reading_due(NOW + 599)


def test_a_day_is_the_average_of_its_readings():
    log = History(since=at(30))
    for value in (18.0, 0.0, 12.0):
        log.add_reading(value, at(30, 12))
    log.add_reading(5.0, at(31, 0, 1))
    today, yesterday = history.report(log, [], 7, NOW).rows
    assert (yesterday.khs, today.khs) == (10.0, 5.0)


def test_only_thirty_days_are_kept():
    log = History(days={"2026-12-01": [9, 1], "2026-12-02": [9, 1]})
    log.events = [Event("proxy", at(1, 9), at(1, 23)), Event("proxy", at(1, 23), at(2, 1))]
    log.prune(NOW)
    assert list(log.days) == ["2026-12-02"]
    assert len(log.events) == 1  # It reached into the first day kept.


def test_the_event_list_cannot_grow_without_limit():
    log = History()
    for index in range(history.MAX_EVENTS + 5):
        log.add(Event("proxy", index, index + 1))
    assert len(log.events) == history.MAX_EVENTS
    assert log.events[0].start == 5


def test_it_survives_the_file(tmp_path):
    log = History(since=NOW - 100, last_seen=NOW, last_reading=NOW - 50)
    log.add_reading(16.9, NOW)
    log.add(Event("miner:rig-a", NOW - 60, NOW))
    log.add(Event(history.KEY_PAYOUT, NOW, NOW, 0.1))
    assert history.save(tmp_path, log)
    assert history.load(tmp_path) == log


@pytest.mark.parametrize(
    "payload",
    [None, [], {"days": [], "events": {}}, {"days": {"x": {}, "2026-12-31": {"total": "a"}}},
     {"events": [1, ["proxy"], ["proxy", "x", None, None]], "since": "y", "last_seen": []}],
)
def test_a_damaged_file_is_not_fatal(payload):
    assert History.from_dict(payload) == History()


# --- Adding up outages ---------------------------------------------------------------


def test_overlapping_outages_count_once():
    events = [
        Event("proxy", at(31, 10), at(31, 11)),
        Event("miner:rig-a", at(31, 10, 30), at(31, 11, 30)),
        Event("miner:rig-b", at(31, 10, 40), at(31, 10, 50)),
        Event("cpu", at(31, 1), at(31, 9)),  # A warning, not an outage.
    ]
    found = history.report(History(since=at(1), events=events), [], 7, NOW)
    assert (found.outage_count, found.outage_secs) == (1, 5400)


def test_an_outage_over_midnight_is_split_between_the_days():
    log = History(since=at(1), events=[Event("proxy", at(29, 23), at(30, 2))])
    rows = {row.first.day: row.outage_secs for row in history.report(log, [], 7, NOW).rows}
    assert (rows[29], rows[30], rows[31]) == (3600, 7200, 0)


def test_an_open_problem_counts_until_now():
    found = history.report(History(since=at(1)), [Event("miner:rig-a", NOW - 600)], 7, NOW)
    assert found.ongoing and found.outage_secs == 600


def test_an_open_warning_is_not_an_ongoing_outage():
    found = history.report(History(since=at(1)), [Event("cpu", NOW - 600)], 7, NOW)
    assert not found.ongoing and found.outage_count == 0


def test_thirty_days_are_grouped_by_calendar_week():
    found = history.report(History(since=at(1, month=11)), [], 30, NOW)
    spans = [(row.first, row.last) for row in found.rows]
    assert spans[0] == (date(2026, 12, 28), date(2026, 12, 31))
    assert spans[1] == (date(2026, 12, 21), date(2026, 12, 27))
    assert spans[-1] == (date(2026, 12, 2), date(2026, 12, 6))


def test_days_before_recording_began_are_not_shown_as_fine():
    found = history.report(History(since=at(30, 8)), [], 7, NOW)
    assert [row.first.day for row in found.rows] == [31, 30]
    assert found.since == date(2026, 12, 30)


# --- The screen ----------------------------------------------------------------------


def _sample() -> History:
    log = History(since=at(1))
    for day, khs in ((28, 18.4), (29, 18.1), (30, 18.4), (31, 16.9)):
        log.add_reading(khs, at(day, 12))
    log.events = [
        Event(f"{history.PREFIX_RESTARTED}xmrig", at(29, 14, 1), at(29, 14, 1)),
        Event("miner:rig-d", at(29, 14, 2), at(29, 14, 14)),
        Event(history.KEY_PAYOUT, at(30, 21, 10), at(30, 21, 10), 0.10234),
        Event(history.KEY_RIG, at(31, 10, 25), at(31, 11, 41)),
    ]
    return log


def test_the_whole_message():
    text = formatting.history_message(history.report(_sample(), [], 7, NOW))
    assert text.startswith(f"{constants.ORANGE_CIRCLE} <b>7 days: 2 outages · 1 h 28 min</b>")
    assert (
        "<b>Per day</b>\n<pre>"
        "          kH/s       Outage\n"
        "Thu 31   16.90   1 h 16 min\n"
        "Wed 30   18.40            –\n"
        "Tue 29   18.10       12 min\n"
        "Mon 28   18.40            –\n"
        "Sun 27       –            –\n"
    ) in text
    assert (
        "<b>Events</b>\n<pre>"
        "Dec 31 10:25 AM Rig offline      1 h 16 min\n"
        "Dec 30 9:10 PM  Payout          0.10234 XMR\n"
        "Dec 29 2:02 PM  rig-d offline        12 min\n"
        "Dec 29 2:01 PM  xmrig restarted</pre>"
    ) in text
    assert "Recorded since" not in text


def test_nothing_happened():
    text = formatting.history_message(history.report(History(since=at(1)), [], 30, NOW))
    assert text.startswith(f"{constants.GREEN_CIRCLE} <b>30 days: no outages</b>")
    assert "<b>Per week</b>" in text and "Dec 28–Dec 31" in text
    assert "<b>Events</b>\nNone." in text


def test_an_ongoing_outage_is_red():
    found = history.report(History(since=at(31)), [Event("proxy", NOW - 60)], 7, NOW)
    text = formatting.history_message(found)
    assert text.startswith(f"{constants.RED_CIRCLE} <b>7 days: 1 outage · 1 min</b>")
    assert "Proxy offline ongoing" in text and "Recorded since Dec 31" in text


def test_many_events_with_long_unsafe_names_fit_one_message():
    log = History(since=at(1))
    log.events = [
        Event("miner:<b>" + "x" * 95, NOW - index * 60 - 30, NOW - index * 60)
        for index in range(500)
    ]
    text = formatting.history_message(history.report(log, [], 7, NOW))
    assert "&lt;b&gt;xxxxxxx… offline" in text
    assert "The newest 15 of 500." in text
    assert len(formatting.split_message(text)) == 1


async def test_the_command_and_its_buttons(context):
    await handler.show(FakeUpdate(message=FakeMessage()), context)
    assert "7 days" in context.bot.sent[0]
    [periods, last] = context.bot.markups[0].inline_keyboard
    assert [b.callback_data for b in periods] == ["view:history:7", "view:history:30"]
    assert last[0].callback_data == "view:history:7"

    context.args = ["30"]
    await handler.show(FakeUpdate(message=FakeMessage()), context)
    assert "30 days" in context.bot.sent[1]


async def test_the_period_buttons_edit_the_same_message(context):
    query = FakeQuery("view:history:30")
    await views.on_view_callback(FakeUpdate(query=query), context)
    assert "30 days" in query.last
    assert keyboards.history_menu(30) == query.last_markup
    assert context.bot.sent == []


# --- What gets recorded, and by whom ---------------------------------------------------


def _keys(context) -> list[str]:
    return [item.key for item in historylog.get(context.bot_data).events]


async def test_an_ended_alert_is_recorded_with_its_start(context):
    await incidents.raise_alert(context, 1, "miner:rig-a", "down", since=1000.0)
    assert _keys(context) == []
    await incidents.resolve(context, 1, "miner:rig-a", "back")
    [event] = historylog.get(context.bot_data).events
    assert (event.key, event.start) == ("miner:rig-a", 1000.0)
    assert event.end == pytest.approx(time.time(), abs=5)


async def test_a_problem_nobody_follows_any_more_is_recorded_too(context):
    """Approving a pool change, or no longer monitoring a miner."""
    for key in ("pools", "miner:rig-a", "miner:rig-b"):
        await incidents.raise_alert(context, 1, key, "x")
    incidents.discard(context.bot_data, "pools")
    incidents.discard_group(context.bot_data, "miner:")
    assert sorted(_keys(context)) == ["miner:rig-a", "miner:rig-b", "pools"]
    incidents.discard(context.bot_data, "pools")
    assert len(_keys(context)) == 3


async def test_a_failure_to_record_never_loses_the_alert(context, monkeypatch):
    await incidents.raise_alert(context, 1, "proxy", "down")

    def broken(*args):
        raise RuntimeError("disk")

    monkeypatch.setattr(history, "save", broken)
    await incidents.resolve(context, 1, "proxy", "back")
    assert context.bot.edited[0][2].startswith("back")


async def test_a_payout_is_recorded(context, monkeypatch):
    context.bot_data["rig_state"].settings = make_settings(
        context.bot_data["rig_state"].settings.home, payout_alerts=True
    )

    async def stats(settings):
        return {}

    async def no_price():
        return None

    monkeypatch.setattr(payout_handler.moneroocean, "get_raw_stats", stats)
    monkeypatch.setattr(payout_handler.price, "get_monero_price_eur", no_price)
    monkeypatch.setattr(
        payout_handler.payouts,
        "evaluate",
        lambda *args: payouts.Payout(amount_xmr=0.25, total_paid_xmr=1.0),
    )
    await payout_handler.tick(context)
    [event] = historylog.get(context.bot_data).events
    assert (event.key, event.value) == ("payout", 0.25)


@pytest.mark.parametrize(
    ("started", "key"), [(True, "restarted:xmrig"), (False, "start-failed:xmrig")]
)
async def test_an_automatic_restart_is_recorded(context, monkeypatch, started, key):
    monkeypatch.setattr(supervisor_handler.processes, "start_program", lambda path: started)
    settings = context.bot_data["rig_state"].settings
    decision = supervisor.Decision("xmrig", supervisor.RESTART, 1)
    assert await supervisor_handler._restart(context, settings, decision, 1)
    assert _keys(context) == [key]
    assert not maintenance.get(context.bot_data).busy


@pytest.mark.parametrize(
    ("summary", "expected"),
    [
        (RigSummary(uptime_secs=9000, hashrate_10m=17.5), [17.5, 1]),
        (RigSummary(uptime_secs=9000, hashrate_10m=0.0), [0.0, 1]),  # No miner connected.
        (RigSummary(uptime_secs=120, hashrate_10m=2.0), None),  # Average still filling up.
        (None, None),
    ],
)
async def test_the_job_reads_the_hashrate(context, monkeypatch, summary, expected):
    calls = []

    async def fetch(state):
        calls.append(1)
        return summary

    monkeypatch.setattr(handler.proxy_api, "fetch_summary", fetch)
    await handler.tick(context)
    await handler.tick(context)
    assert len(calls) == 1  # The next one is due in 10 minutes.
    assert list(historylog.get(context.bot_data).days.values()) == ([expected] if expected else [])


async def test_a_restart_of_the_bot_continues_the_file(context, monkeypatch, tmp_path):
    async def fetch(state):
        return None

    monkeypatch.setattr(handler.proxy_api, "fetch_summary", fetch)
    history.save(tmp_path, History(since=1.0, last_seen=time.time() - 4000))
    await handler.tick(context)
    assert _keys(context) == [history.KEY_RIG]
    saved = json.loads((tmp_path / history.HISTORY_FILENAME).read_text(encoding="utf-8"))
    assert saved["last_seen"] == pytest.approx(time.time(), abs=5)


def test_resetting_the_saved_state_keeps_the_history(context, tmp_path):
    historylog.record(context.bot_data, "proxy")
    statestore.reset_state(context.bot_data)
    assert _keys(context) == ["proxy"]
    assert (tmp_path / history.HISTORY_FILENAME).is_file()
