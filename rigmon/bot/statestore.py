"""Loading and saving the runtime state that must survive a restart.

Sits between the pure state objects and the JSON store in
``infra/persistence.py``. Jobs call :func:`save_state` after every tick that
changed something; :func:`restore_state` runs once at startup.
"""

from __future__ import annotations

import logging

from rigmon.bot import incidents
from rigmon.bot.state import STATE_KEY
from rigmon.infra import persistence
from rigmon.services.alerts import AlertState
from rigmon.services.payouts import PayoutState
from rigmon.services.supervisor import SupervisorState

logger = logging.getLogger(__name__)

WATCH_STATE_KEY = "watch_state"
ALERT_STATE_KEY = "alert_state"
SUPERVISOR_STATE_KEY = "supervisor_state"
PAYOUT_STATE_KEY = "payout_state"


def _fresh(bot_data: dict) -> None:
    # Imported here to avoid a circular import at module load: the watcher
    # handler imports this module for its save hook.
    from rigmon.bot.handlers.watcher import WatchState

    bot_data[WATCH_STATE_KEY] = WatchState()
    bot_data[ALERT_STATE_KEY] = AlertState()
    bot_data[SUPERVISOR_STATE_KEY] = SupervisorState()
    bot_data[PAYOUT_STATE_KEY] = PayoutState()
    bot_data[incidents.INCIDENTS_KEY] = incidents.Incidents()


def restore_state(bot_data: dict) -> None:
    """Populate bot_data from the saved state file, or with fresh defaults."""
    from rigmon.bot.handlers.watcher import WatchState

    rig_state = bot_data.get(STATE_KEY)
    home = rig_state.settings.home if rig_state else None
    if home is None:
        _fresh(bot_data)
        return

    saved = persistence.load(home)
    watch = WatchState.from_dict(saved.get("watch"))
    alert = AlertState.from_dict(saved.get("alert"))
    supervisor = SupervisorState.from_dict(saved.get("supervisor"))

    bot_data[WATCH_STATE_KEY] = watch
    bot_data[ALERT_STATE_KEY] = alert
    bot_data[SUPERVISOR_STATE_KEY] = supervisor
    bot_data[PAYOUT_STATE_KEY] = PayoutState.from_dict(saved.get("payouts"))
    bot_data[incidents.INCIDENTS_KEY] = incidents.Incidents.from_dict(saved.get("incidents"))

    if watch.online_since:
        logger.info(
            "Resumed with %d miner(s) already marked up: %s",
            len(watch.online_since),
            ", ".join(sorted(watch.online_since)),
        )
    if alert.proxy_reported_down:
        logger.info("Resumed with the proxy still marked down")
    if supervisor.held:
        logger.info(
            "Resumed with auto-restart held for: %s", ", ".join(sorted(supervisor.held))
        )


def save_state(bot_data: dict) -> bool:
    """Persist the current watcher, alarm and supervisor state. Never raises."""
    rig_state = bot_data.get(STATE_KEY)
    if rig_state is None:
        return False
    home = rig_state.settings.home
    if home is None:
        return False

    watch = bot_data.get(WATCH_STATE_KEY)
    alert = bot_data.get(ALERT_STATE_KEY)
    supervisor = bot_data.get(SUPERVISOR_STATE_KEY)
    payouts = bot_data.get(PAYOUT_STATE_KEY)
    payload = {
        "watch": watch.to_dict() if watch is not None else {},
        "alert": alert.to_dict() if alert is not None else {},
        "supervisor": supervisor.to_dict() if supervisor is not None else {},
        "payouts": payouts.to_dict() if payouts is not None else {},
        "incidents": incidents.get(bot_data).to_dict(),
    }
    return persistence.save(home, payload)


def payout_state(bot_data: dict) -> PayoutState:
    """The shared payout state, created on first use."""
    current = bot_data.get(PAYOUT_STATE_KEY)
    if not isinstance(current, PayoutState):
        current = PayoutState()
        bot_data[PAYOUT_STATE_KEY] = current
    return current


def supervisor_state(bot_data: dict) -> SupervisorState:
    """The shared supervisor state, created on first use."""
    current = bot_data.get(SUPERVISOR_STATE_KEY)
    if not isinstance(current, SupervisorState):
        current = SupervisorState()
        bot_data[SUPERVISOR_STATE_KEY] = current
    return current


def reset_state(bot_data: dict) -> None:
    """Discard saved state and start clean. Used by /resetstate."""
    rig_state = bot_data.get(STATE_KEY)
    if rig_state is not None and rig_state.settings.home is not None:
        persistence.clear(rig_state.settings.home)
    _fresh(bot_data)
