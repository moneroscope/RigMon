"""State persistence tests.

Without persistence, restarting the bot re-announces every miner that is
already up and re-fires an in-progress temperature alarm. These cover the
round-trip and the ways a saved file can be untrustworthy.
"""

from __future__ import annotations

import json
import time

import pytest

from rigmon.bot.handlers.watcher import WatchState
from rigmon.infra import persistence
from rigmon.services.alerts import AlertState, TempLevel


@pytest.fixture
def home(tmp_path):
    return tmp_path


# --- Store round-trip -------------------------------------------------------

def test_load_returns_empty_when_no_file_exists(home):
    assert persistence.load(home) == {}


def test_save_then_load_round_trips(home):
    assert persistence.save(home, {"watch": {"online_since": {"rig-a": 100.0}}}) is True
    restored = persistence.load(home)
    assert restored["watch"]["online_since"]["rig-a"] == 100.0


def test_save_is_atomic_and_leaves_no_temp_file(home):
    persistence.save(home, {"a": 1})
    assert not list(home.glob("*.tmp"))


def test_stale_state_is_discarded(home):
    """A long outage makes resumed mining durations meaningless."""
    persistence.save(home, {"watch": {"online_since": {"rig-a": 1.0}}})
    document = json.loads(persistence.state_path(home).read_text())
    document["saved_at"] = time.time() - persistence.MAX_STATE_AGE_SECS - 60
    persistence.state_path(home).write_text(json.dumps(document))
    assert persistence.load(home) == {}


def test_state_just_inside_the_age_limit_is_kept(home):
    persistence.save(home, {"watch": {"online_since": {"rig-a": 1.0}}})
    document = json.loads(persistence.state_path(home).read_text())
    document["saved_at"] = time.time() - persistence.MAX_STATE_AGE_SECS + 60
    persistence.state_path(home).write_text(json.dumps(document))
    assert persistence.load(home) != {}


def test_future_timestamps_are_rejected(home):
    """Clock moved backwards, or the file came from another machine."""
    persistence.save(home, {"a": 1})
    document = json.loads(persistence.state_path(home).read_text())
    document["saved_at"] = time.time() + 3600
    persistence.state_path(home).write_text(json.dumps(document))
    assert persistence.load(home) == {}


def test_corrupt_json_is_survivable(home):
    persistence.state_path(home).write_text("{not json at all")
    assert persistence.load(home) == {}


def test_wrong_schema_version_is_discarded(home):
    persistence.save(home, {"a": 1})
    document = json.loads(persistence.state_path(home).read_text())
    document["schema"] = persistence.SCHEMA_VERSION + 99
    persistence.state_path(home).write_text(json.dumps(document))
    assert persistence.load(home) == {}


def test_unserialisable_payload_fails_without_raising(home):
    """Persistence failing must never take down a job tick."""
    assert persistence.save(home, {"bad": object()}) is False


def test_clear_removes_the_file_and_is_idempotent(home):
    persistence.save(home, {"a": 1})
    persistence.clear(home)
    assert not persistence.state_path(home).exists()
    persistence.clear(home)  # no error second time


# --- WatchState serialisation ----------------------------------------------

def test_watch_state_round_trips():
    original = WatchState(online_since={"rig-a": 1000.0, "rig-b": 2000.0})
    assert WatchState.from_dict(original.to_dict()).online_since == original.online_since


def test_watch_state_tolerates_junk():
    assert WatchState.from_dict(None).online_since == {}
    assert WatchState.from_dict({}).online_since == {}
    assert WatchState.from_dict({"online_since": "nope"}).online_since == {}


def test_watch_state_drops_non_numeric_timestamps():
    restored = WatchState.from_dict({"online_since": {"good": 1.0, "bad": "soon"}})
    assert restored.online_since == {"good": 1.0}


def test_restored_watch_state_suppresses_a_duplicate_up_alert():
    """The whole point: a restart must not re-announce a running miner."""
    from rigmon.bot.handlers.watcher import diff

    before = WatchState()
    diff(before, ["rig-a"], {"rig-a"}, now=1000.0)

    after = WatchState.from_dict(before.to_dict())
    came_up, went_down = diff(after, ["rig-a"], {"rig-a"}, now=1600.0)
    assert came_up == []
    assert went_down == []


def test_mining_duration_survives_a_restart():
    """Wall-clock timestamps, not monotonic, which resets at boot."""
    from rigmon.bot.handlers.watcher import diff

    before = WatchState()
    diff(before, ["rig-a"], {"rig-a"}, now=1000.0)

    after = WatchState.from_dict(before.to_dict())
    _, went_down = diff(after, ["rig-a"], set(), now=4600.0)
    assert went_down == [("rig-a", 3600.0)]


# --- AlertState serialisation ----------------------------------------------

def test_alert_state_round_trips():
    original = AlertState(
        temp_level=TempLevel.WARNING,
        peak_temp_c=88.5,
        consecutive_proxy_failures=2,
        proxy_reported_down=True,
        sensor_missing_reported=False,
    )
    restored = AlertState.from_dict(original.to_dict())
    assert restored == original


def test_alert_state_survives_a_json_round_trip():
    original = AlertState(temp_level=TempLevel.CRITICAL, peak_temp_c=97.0)
    restored = AlertState.from_dict(json.loads(json.dumps(original.to_dict())))
    assert restored.temp_level is TempLevel.CRITICAL
    assert restored.peak_temp_c == 97.0


def test_alert_state_tolerates_junk():
    assert AlertState.from_dict(None) == AlertState()
    assert AlertState.from_dict({"temp_level": "nonsense"}).temp_level is TempLevel.NORMAL
    assert AlertState.from_dict({"peak_temp_c": "hot"}).peak_temp_c is None


def test_restored_alert_state_does_not_re_alarm():
    """A restart while the CPU is hot must not fire the warning again."""
    from rigmon.services import alerts
    from rigmon.settings import AlertSettings

    config = AlertSettings()
    before = AlertState()
    alerts.evaluate_temperature(before, 85.0, config)

    after = AlertState.from_dict(before.to_dict())
    assert alerts.evaluate_temperature(after, 86.0, config) == []


def test_restored_proxy_outage_is_not_re_reported():
    from rigmon.services import alerts
    from rigmon.settings import AlertSettings

    config = AlertSettings(proxy_down_after_checks=3)
    before = AlertState()
    for _ in range(3):
        alerts.evaluate_proxy(before, False, config)

    after = AlertState.from_dict(before.to_dict())
    assert alerts.evaluate_proxy(after, False, config) == []
    # But recovery is still announced.
    assert len(alerts.evaluate_proxy(after, True, config)) == 1
