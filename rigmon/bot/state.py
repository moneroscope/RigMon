"""Access to shared runtime state.

``api_endpoint_url`` used to be a module-level global declared inside
``main()`` and mutated from handlers. It worked only because every handler
lived in the same file. The RigState object lives in ``application.bot_data``
instead, so handlers reach it through ``context`` like any other shared data.
"""

from __future__ import annotations

from telegram.ext import ContextTypes

from rigmon.services.proxy_api import RigState

STATE_KEY = "rig_state"


def get_state(context: ContextTypes.DEFAULT_TYPE) -> RigState:
    """Return the RigState stored in bot_data.

    Raises KeyError if the application was not wired up correctly, which is a
    programming error rather than a runtime condition.
    """
    state = context.bot_data.get(STATE_KEY)
    if state is None:
        raise KeyError(
            "RigState missing from bot_data; the application was not initialised"
        )
    return state


def set_state(bot_data: dict, state: RigState) -> None:
    bot_data[STATE_KEY] = state
