"""Alarm state machine tests.

Hysteresis and debounce are exactly the kind of logic that looks right and
misbehaves at the boundaries, so the thresholds are exercised directly.
"""

from __future__ import annotations

import pytest

from rigmon.services import alerts
from rigmon.services.alerts import AlertState, TempLevel
from rigmon.settings import AlertSettings


@pytest.fixture
def config():
    return AlertSettings(
        temp_warn_c=80.0,
        temp_clear_c=75.0,
        temp_critical_c=95.0,
        temp_critical_action="none",
        proxy_down_after_checks=3,
    )


@pytest.fixture
def state():
    return AlertState()


# --- Temperature ------------------------------------------------------------

def test_normal_temperature_is_silent(state, config):
    assert alerts.evaluate_temperature(state, 60.0, config) == []
    assert state.temp_level is TempLevel.NORMAL


def test_crossing_the_warn_threshold_alerts_once(state, config):
    first = alerts.evaluate_temperature(state, 82.0, config)
    assert len(first) == 1
    assert "rising" in first[0].text
    assert state.temp_level is TempLevel.WARNING
    # Still hot: no repeat.
    assert alerts.evaluate_temperature(state, 85.0, config) == []


def test_hysteresis_band_does_not_clear_the_alarm(state, config):
    """Between clear and warn, the previous level holds."""
    alerts.evaluate_temperature(state, 82.0, config)
    assert alerts.evaluate_temperature(state, 77.0, config) == []
    assert state.temp_level is TempLevel.WARNING


def test_dropping_below_clear_resolves_the_alarm(state, config):
    alerts.evaluate_temperature(state, 82.0, config)
    resolved = alerts.evaluate_temperature(state, 70.0, config)
    assert len(resolved) == 1
    assert "back to normal" in resolved[0].text
    assert state.temp_level is TempLevel.NORMAL


def test_a_single_threshold_would_flap_but_this_does_not(state, config):
    """Oscillating around the warn threshold must not produce a message storm."""
    messages = 0
    for reading in [79.0, 81.0, 79.0, 81.0, 79.0, 81.0]:
        messages += len(alerts.evaluate_temperature(state, reading, config))
    assert messages == 1  # only the first crossing


def test_critical_alerts_and_reports_no_action_by_default(state, config):
    raised = alerts.evaluate_temperature(state, 96.0, config)
    assert len(raised) == 1
    assert raised[0].trigger_shutdown is False
    assert "No automatic action" in raised[0].text
    assert state.temp_level is TempLevel.CRITICAL


def test_critical_triggers_shutdown_when_configured(state):
    config = AlertSettings(temp_critical_action="shutdown")
    raised = alerts.evaluate_temperature(state, 99.0, config)
    assert raised[0].trigger_shutdown is True


def test_critical_falls_back_to_warning_not_straight_to_normal(state, config):
    alerts.evaluate_temperature(state, 99.0, config)
    raised = alerts.evaluate_temperature(state, 78.0, config)
    assert state.temp_level is TempLevel.WARNING
    assert "falling" in raised[0].text


def test_peak_is_tracked_across_checks(state, config):
    for reading in (60.0, 88.0, 65.0):
        alerts.evaluate_temperature(state, reading, config)
    assert state.peak_temp_c == 88.0


def test_missing_sensor_reports_once_then_stays_quiet(state, config):
    first = alerts.evaluate_temperature(state, None, config)
    assert len(first) == 1
    assert "unavailable" in first[0].text
    assert alerts.evaluate_temperature(state, None, config) == []


def test_sensor_recovery_is_reported(state, config):
    alerts.evaluate_temperature(state, None, config)
    recovered = alerts.evaluate_temperature(state, 60.0, config)
    assert any("resumed" in alert.text for alert in recovered)


# --- Proxy availability -----------------------------------------------------

def test_reachable_proxy_is_silent(state, config):
    assert alerts.evaluate_proxy(state, True, config) == []


def test_proxy_alert_is_debounced(state, config):
    """One dropped request must not page you."""
    assert alerts.evaluate_proxy(state, False, config) == []
    assert alerts.evaluate_proxy(state, False, config) == []
    raised = alerts.evaluate_proxy(state, False, config)
    assert len(raised) == 1
    assert "unreachable" in raised[0].text


def test_proxy_alert_does_not_repeat_while_down(state, config):
    for _ in range(3):
        alerts.evaluate_proxy(state, False, config)
    for _ in range(10):
        assert alerts.evaluate_proxy(state, False, config) == []


def test_a_single_success_resets_the_debounce_counter(state, config):
    alerts.evaluate_proxy(state, False, config)
    alerts.evaluate_proxy(state, False, config)
    alerts.evaluate_proxy(state, True, config)
    assert state.consecutive_proxy_failures == 0
    assert alerts.evaluate_proxy(state, False, config) == []


def test_recovery_is_reported_after_a_reported_outage(state, config):
    for _ in range(3):
        alerts.evaluate_proxy(state, False, config)
    recovered = alerts.evaluate_proxy(state, True, config)
    assert len(recovered) == 1
    assert "back" in recovered[0].text
    assert state.proxy_reported_down is False


def test_recovery_is_silent_if_the_outage_was_never_reported(state, config):
    alerts.evaluate_proxy(state, False, config)
    assert alerts.evaluate_proxy(state, True, config) == []


# --- VRM hysteresis ---------------------------------------------------------

@pytest.fixture
def vrm_config():
    return AlertSettings(vrm_clear_c=70.0, vrm_warn_c=90.0, vrm_critical_c=105.0)


def test_normal_vrm_is_silent(state, vrm_config):
    assert alerts.evaluate_vrm(state, 62.0, vrm_config) == []


def test_crossing_the_vrm_warn_threshold_alerts_once(state, vrm_config):
    raised = alerts.evaluate_vrm(state, 91.0, vrm_config)
    assert len(raised) == 1
    assert "VRM" in raised[0].text
    assert alerts.evaluate_vrm(state, 92.0, vrm_config) == []


def test_vrm_hysteresis_band_holds_the_alarm(state, vrm_config):
    """Between clear and warn the previous level stands."""
    alerts.evaluate_vrm(state, 91.0, vrm_config)
    assert alerts.evaluate_vrm(state, 80.0, vrm_config) == []
    assert state.vrm_level is TempLevel.WARNING


def test_vrm_clears_below_the_clear_threshold(state, vrm_config):
    alerts.evaluate_vrm(state, 91.0, vrm_config)
    raised = alerts.evaluate_vrm(state, 65.0, vrm_config)
    assert len(raised) == 1
    assert "back to normal" in raised[0].text


def test_vrm_oscillation_does_not_spam(state, vrm_config):
    messages = 0
    for reading in [89.0, 91.0, 89.0, 91.0, 89.0]:
        messages += len(alerts.evaluate_vrm(state, reading, vrm_config))
    assert messages == 1


def test_vrm_critical_never_triggers_shutdown(state, vrm_config):
    """The CPU protects itself by throttling; a hot VRM is a warning to act on."""
    raised = alerts.evaluate_vrm(state, 110.0, vrm_config)
    assert len(raised) == 1
    assert raised[0].trigger_shutdown is False


def test_a_board_with_no_vrm_sensor_is_silent(state, vrm_config):
    assert alerts.evaluate_vrm(state, None, vrm_config) == []
    assert alerts.evaluate_vrm(state, None, vrm_config) == []


def test_vrm_peak_is_tracked(state, vrm_config):
    for reading in (62.0, 95.0, 70.0):
        alerts.evaluate_vrm(state, reading, vrm_config)
    assert state.peak_vrm_c == 95.0


def test_cpu_and_vrm_states_are_independent(state, config, vrm_config):
    alerts.evaluate_temperature(state, 85.0, config)
    assert state.temp_level is TempLevel.WARNING
    assert state.vrm_level is TempLevel.NORMAL


def test_vrm_state_survives_a_restart():
    from rigmon.services.alerts import AlertState

    before = AlertState()
    alerts.evaluate_vrm(before, 95.0, AlertSettings())
    after = AlertState.from_dict(before.to_dict())
    assert after.vrm_level is TempLevel.WARNING
    assert after.peak_vrm_c == 95.0
    assert alerts.evaluate_vrm(after, 96.0, AlertSettings()) == []


# --- Critical-band hysteresis -----------------------------------------------
# A reading pinned at the critical threshold oscillates by a fraction of a
# degree between checks. Without a margin on the way down, each crossing flips
# the state and fires a message every interval. A VRM under sustained load sits
# exactly there.

def test_a_vrm_pinned_at_the_threshold_alerts_once(state, vrm_config):
    readings = [105.0, 104.0, 106.0, 103.0, 105.0, 104.0, 105.0, 106.0]
    messages = sum(len(alerts.evaluate_vrm(state, r, vrm_config)) for r in readings)
    assert messages == 1


def test_a_cpu_pinned_at_the_threshold_alerts_once(state, config):
    readings = [95.0, 94.0, 96.0, 93.0, 95.0, 94.0]
    messages = sum(len(alerts.evaluate_temperature(state, r, config)) for r in readings)
    assert messages == 1


def test_vrm_stays_critical_within_the_margin(state, vrm_config):
    alerts.evaluate_vrm(state, 105.0, vrm_config)
    alerts.evaluate_vrm(state, 103.0, vrm_config)
    assert state.vrm_level is TempLevel.CRITICAL


def test_vrm_downgrades_once_clear_of_the_margin(state, vrm_config):
    alerts.evaluate_vrm(state, 105.0, vrm_config)
    raised = alerts.evaluate_vrm(
        state, vrm_config.vrm_critical_c - alerts.CRITICAL_HYSTERESIS_C - 1, vrm_config
    )
    assert len(raised) == 1
    assert "falling" in raised[0].text
    assert state.vrm_level is TempLevel.WARNING


def test_the_margin_is_checked_before_the_warning_band(state, vrm_config):
    """104 is under critical but over warn; the warning branch must not win."""
    alerts.evaluate_vrm(state, 105.0, vrm_config)
    assert alerts.evaluate_vrm(state, 104.0, vrm_config) == []


def test_a_genuine_drop_still_resolves_fully(state, vrm_config):
    """Hysteresis must not prevent the alarm ever clearing."""
    alerts.evaluate_vrm(state, 105.0, vrm_config)
    for reading in (100.0, 85.0, 65.0):
        alerts.evaluate_vrm(state, reading, vrm_config)
    assert state.vrm_level is TempLevel.NORMAL


def test_a_rising_reading_still_reaches_critical(state, vrm_config):
    for reading in (62.0, 91.0, 106.0):
        alerts.evaluate_vrm(state, reading, vrm_config)
    assert state.vrm_level is TempLevel.CRITICAL


def test_the_margin_is_documented_and_reasonable():
    assert 1.0 <= alerts.CRITICAL_HYSTERESIS_C <= 10.0
