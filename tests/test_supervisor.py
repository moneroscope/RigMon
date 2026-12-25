"""Auto-restart decision tests.

The supervisor is pure, so the rules that matter — never restart something
stopped on purpose, do not race a manual restart, stop after a crash loop —
are exercised directly.
"""

from __future__ import annotations

import pytest

from rigmon.services import supervisor
from rigmon.services.supervisor import GAVE_UP, RECOVERED, RESTART, SupervisorState
from rigmon.settings import SupervisorSettings


@pytest.fixture
def config():
    return SupervisorSettings(
        enabled=True, missing_checks=2, max_restarts=3, window_secs=3600
    )


@pytest.fixture
def state():
    return SupervisorState()


def kinds(decisions):
    return [(d.name, d.kind) for d in decisions]


def test_a_running_process_needs_nothing(state, config):
    assert supervisor.evaluate(state, {"xmrig": True}, 0.0, config) == []


def test_one_missed_check_is_not_enough(state, config):
    """A restart you are doing by hand must not be raced."""
    assert supervisor.evaluate(state, {"xmrig": False}, 0.0, config) == []
    assert state.misses == {"xmrig": 1}


def test_restarts_after_consecutive_misses(state, config):
    supervisor.evaluate(state, {"xmrig": False}, 0.0, config)
    decisions = supervisor.evaluate(state, {"xmrig": False}, 60.0, config)
    assert kinds(decisions) == [("xmrig", RESTART)]
    assert decisions[0].count == 1
    assert state.misses == {}


def test_seeing_it_running_resets_the_miss_count(state, config):
    supervisor.evaluate(state, {"xmrig": False}, 0.0, config)
    supervisor.evaluate(state, {"xmrig": True}, 60.0, config)
    assert supervisor.evaluate(state, {"xmrig": False}, 120.0, config) == []


def test_a_held_process_is_never_restarted(state, config):
    state.hold("xmrig")
    for tick in range(10):
        assert supervisor.evaluate(state, {"xmrig": False}, tick * 60.0, config) == []


def test_releasing_resumes_supervision_with_a_fresh_budget(state, config):
    state.restarts["xmrig"] = [0.0, 1.0, 2.0]
    state.gave_up.add("xmrig")
    state.hold("xmrig")
    state.release("xmrig")
    assert state.held == set()
    assert state.gave_up == set()
    assert "xmrig" not in state.restarts


def _crash(state, config, now):
    """Two missed checks: one restart decision."""
    supervisor.evaluate(state, {"xmrig": False}, now, config)
    return supervisor.evaluate(state, {"xmrig": False}, now + 1, config)


def test_gives_up_after_the_budget_and_says_so_once(state, config):
    for attempt in range(3):
        assert kinds(_crash(state, config, attempt * 100.0)) == [("xmrig", RESTART)]

    gave_up = _crash(state, config, 400.0)
    assert kinds(gave_up) == [("xmrig", GAVE_UP)]
    assert gave_up[0].count == 3

    # Quiet afterwards, however long it stays down.
    for tick in range(5):
        assert supervisor.evaluate(state, {"xmrig": False}, 500.0 + tick, config) == []


def test_the_budget_is_a_sliding_window(state, config):
    for attempt in range(3):
        _crash(state, config, attempt * 100.0)
    # An hour after the first restart, one slot is free again.
    assert kinds(_crash(state, config, 3601.0)) == [("xmrig", RESTART)]


def test_recovery_after_giving_up_is_reported(state, config):
    for attempt in range(4):
        _crash(state, config, attempt * 100.0)
    assert "xmrig" in state.gave_up

    decisions = supervisor.evaluate(state, {"xmrig": True}, 1000.0, config)
    assert kinds(decisions) == [("xmrig", RECOVERED)]
    assert state.gave_up == set()


def test_unchecked_processes_are_skipped_not_assumed_stopped(state, config):
    assert supervisor.evaluate(state, {}, 0.0, config) == []
    assert supervisor.evaluate(state, {}, 60.0, config) == []


def test_only_configured_processes_are_considered(state):
    config = SupervisorSettings(enabled=True, processes=("xmrig-proxy",), missing_checks=1)
    assert supervisor.evaluate(state, {"xmrig": False}, 0.0, config) == []


def test_proxy_is_restarted_before_the_miner(state):
    config = SupervisorSettings(enabled=True, missing_checks=1)
    decisions = supervisor.evaluate(
        state, {"xmrig": False, "xmrig-proxy": False}, 0.0, config
    )
    assert [d.name for d in decisions] == ["xmrig-proxy", "xmrig"]


# Real issue: a restart skipped because an update had just started was still
# counted, so auto-restart could give up without ever restarting anything.

def test_a_skipped_restart_is_refunded(state, config):
    _crash(state, config, 0.0)
    decision_time = 101.0
    supervisor.evaluate(state, {"xmrig": False}, 100.0, config)
    decisions = supervisor.evaluate(state, {"xmrig": False}, decision_time, config)
    assert kinds(decisions) == [("xmrig", RESTART)]
    assert len(state.restarts["xmrig"]) == 2

    state.refund("xmrig", decision_time, config.missing_checks)
    assert state.restarts["xmrig"] == [1.0]
    # One miss already counted, so the next eligible check restarts it.
    assert kinds(supervisor.evaluate(state, {"xmrig": False}, 200.0, config)) == [
        ("xmrig", RESTART)
    ]


def test_refunds_never_lead_to_giving_up(state, config):
    """Ten skipped restarts in a row must not exhaust a budget of three."""
    for attempt in range(10):
        now = attempt * 100.0
        decisions = _crash(state, config, now)
        assert kinds(decisions) == [("xmrig", RESTART)]
        state.refund("xmrig", now + 1, config.missing_checks)
        state.misses.pop("xmrig", None)
    assert "xmrig" not in state.gave_up


def test_refunding_the_only_restart_clears_the_entry(state, config):
    _crash(state, config, 0.0)
    state.refund("xmrig", 1.0, config.missing_checks)
    assert "xmrig" not in state.restarts


# --- Persistence -------------------------------------------------------------

def test_state_round_trips(state):
    state.hold("xmrig")
    state.misses["xmrig-proxy"] = 1
    state.restarts["xmrig-proxy"] = [10.0, 20.0]
    state.gave_up.add("xmrig-proxy")
    restored = SupervisorState.from_dict(state.to_dict())
    assert restored == state


@pytest.mark.parametrize(
    "payload",
    [None, "nope", [], {"held": "xmrig"}, {"misses": {"xmrig": "two"}}, {"restarts": {"xmrig": "x"}}],
)
def test_malformed_state_is_tolerated(payload):
    restored = SupervisorState.from_dict(payload)
    assert isinstance(restored, SupervisorState)


# --- Config validation ---------------------------------------------------------

def test_only_xmrig_and_the_proxy_can_be_supervised():
    # Looked up at call time: test_settings reloads rigmon.settings, which
    # replaces ConfigError with a new class.
    from rigmon import settings as settings_module

    with pytest.raises(settings_module.ConfigError):
        settings_module.SupervisorSettings(processes=("monerod",)).validate()


def test_disabled_by_default():
    assert SupervisorSettings().enabled is False
