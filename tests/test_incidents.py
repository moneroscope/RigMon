"""Alerts that turn into their own outcome, and which messages make a sound."""

from __future__ import annotations

import time

import pytest
from fakes import FakeBot, FakeContext, make_settings

from rigmon.bot import guards, incidents, statestore
from rigmon.bot.handlers import alerts as alert_handlers
from rigmon.bot.handlers import watcher
from rigmon.services import alerts, proxy_api


class SoundBot(FakeBot):
    """Also records which messages were sent without sound."""

    def __init__(self):
        super().__init__()
        self.silent: list[bool] = []

    async def send_message(self, chat_id, text, **kwargs):
        self.silent.append(kwargs.get("disable_notification", False))
        return await super().send_message(chat_id, text, **kwargs)


@pytest.fixture
def context(tmp_path):
    made = FakeContext(make_settings(tmp_path))
    made.bot = SoundBot()
    return made


async def test_a_recovery_rewrites_the_alert(context):
    await incidents.raise_alert(context, 1, "proxy", "down")
    await incidents.resolve(context, 1, "proxy", "back")

    assert context.bot.sent == ["down"]
    assert context.bot.silent == [False]
    [(_, message_id, text)] = context.bot.edited
    assert message_id == 101
    assert text.startswith("back\n")
    assert not incidents.get(context.bot_data).open


async def test_a_recovery_shows_how_long_it_lasted(context):
    await incidents.raise_alert(context, 1, "proxy", "down", since=time.time() - 250)
    await incidents.resolve(context, 1, "proxy", "back")
    assert "4 min" in context.bot.edited[0][2]


async def test_a_deleted_alert_still_gets_its_outcome_quietly(context):
    await incidents.raise_alert(context, 1, "proxy", "down")
    context.bot.messages_gone = True
    await incidents.resolve(context, 1, "proxy", "back")
    assert len(context.bot.sent) == 2
    assert context.bot.silent == [False, True]


async def test_an_escalation_rings_and_marks_the_older_message(context):
    await incidents.raise_alert(context, 1, "cpu", "warning", since=1000.0)
    await incidents.raise_alert(context, 1, "cpu", "critical")

    assert context.bot.silent == [False, False]
    assert context.bot.edited[0][1] == 101
    assert "newer alert" in context.bot.edited[0][2]
    incident = incidents.get(context.bot_data).open["cpu"]
    assert (incident.opened_at, incident.message_id) == (1000.0, 102)


async def test_easing_keeps_the_incident_open(context):
    await incidents.raise_alert(context, 1, "cpu", "critical")
    await incidents.ease(context, 1, "cpu", "falling")
    assert context.bot.sent == ["critical"]
    assert incidents.get(context.bot_data).open["cpu"].message_id == 101


async def test_incidents_survive_a_restart(context):
    await incidents.raise_alert(context, 1, "miner:rig-a", "down")
    assert statestore.save_state(context.bot_data)

    restarted = {"rig_state": context.bot_data["rig_state"]}
    statestore.restore_state(restarted)
    assert incidents.get(restarted).open["miner:rig-a"].message_id == 101


@pytest.mark.parametrize(
    "payload", [None, [], {"a": 1}, {"a": {"text": 1, "opened_at": 2}}, {"a": {"text": "x"}}]
)
def test_malformed_saved_incidents_are_dropped(payload):
    assert incidents.Incidents.from_dict(payload).open == {}


async def test_discarding_one_miner_keeps_a_similar_name(context):
    await incidents.raise_alert(context, 1, "miner:rig-1", "down")
    await incidents.raise_alert(context, 1, "miner:rig-10", "down")
    incidents.discard(context.bot_data, "miner:rig-1")
    assert list(incidents.get(context.bot_data).open) == ["miner:rig-10"]


async def test_a_failed_delivery_is_reported(context, monkeypatch):
    async def refuse(*args, **kwargs):
        return False

    monkeypatch.setattr(guards, "_deliver", refuse)
    assert await incidents.raise_alert(context, 1, "pools", "changed") is False


async def test_a_miner_going_down_and_up_is_one_message(context, monkeypatch):
    online = [True]

    async def miners(state):
        return []

    monkeypatch.setattr(proxy_api, "fetch_miners", miners)
    monkeypatch.setattr(
        watcher, "active_names", lambda miners: {"rig-a"} if online[0] else set()
    )
    watcher.set_active(True)
    watcher.add_watched("rig-a")

    await watcher.tick(context)  # first sighting: quiet news
    online[0] = False
    for _ in range(watcher.down_after_checks()):
        await watcher.tick(context)
    online[0] = True
    await watcher.tick(context)

    assert len(context.bot.sent) == 2
    assert "UP" in context.bot.sent[0]
    assert "DOWN" in context.bot.sent[1]
    assert context.bot.silent == [True, False]
    assert "recovered" in context.bot.edited[-1][2]


@pytest.mark.parametrize(
    ("readings", "phases"),
    [
        ((85, 95), [alerts.PROBLEM, alerts.PROBLEM]),
        ((95, 85), [alerts.PROBLEM, alerts.EASED]),
        ((85, 50), [alerts.PROBLEM, alerts.RESOLVED]),
    ],
)
def test_temperature_phases(readings, phases):
    config = alerts_config()
    for evaluate in (alerts.evaluate_temperature, alerts.evaluate_vrm):
        state = alerts.AlertState()
        raised = [a for value in readings for a in evaluate(state, value, config)]
        assert [a.phase for a in raised] == phases
        assert all(a.key for a in raised)


def alerts_config():
    from rigmon.settings import AlertSettings

    return AlertSettings(
        temp_warn_c=80, temp_clear_c=70, temp_critical_c=92,
        vrm_warn_c=80, vrm_clear_c=70, vrm_critical_c=92,
    )


async def test_every_phase_reaches_the_right_channel(context):
    for phase in (alerts.PROBLEM, alerts.EASED, alerts.RESOLVED):
        await alert_handlers._announce(context, 1, alerts.Alert(phase, key="cpu", phase=phase))
    assert context.bot.sent == ["problem"]
    assert [text.split("\n")[0] for _, _, text in context.bot.edited] == ["eased", "resolved"]
