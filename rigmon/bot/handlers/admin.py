"""Administrative commands: /api, /turn_off_rig, /restart_rig, /cancel_power.

The API toggle and both power commands are behind inline confirmation. The old
``/turn_off_rig`` shut the machine down thirty seconds after one keystroke,
with no way to abort other than reaching the machine.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time

from telegram import Update
from telegram.ext import ContextTypes

from rigmon import constants
from rigmon.bot import formatting, guards, keyboards
from rigmon.bot.state import get_state
from rigmon.services import processes, proxy_api

logger = logging.getLogger(__name__)

# Seconds a confirmation button stays valid. A stale button from an old
# message does nothing after this.
CONFIRM_TTL_SECS = 120

# Grace period before the machine actually powers off, so you can /cancel_power.
POWER_DELAY_SECS = 30

_PENDING_KEY = "pending_power"


# --- /api -------------------------------------------------------------------

def _api_state_line(*, closed: bool | None) -> str:
    if closed is None:
        return f"API: <b>Unknown</b> {constants.RED_CIRCLE} (proxy unreachable)"
    label = "Closed" if closed else "Open"
    circle = constants.RED_CIRCLE if closed else constants.GREEN_CIRCLE
    return f"API: <b>{label}</b> {circle}"


async def api_menu_content(state):
    """Build the API menu body and keyboard. Shared by /api and /settings."""
    detected = await proxy_api.detect_api_closed(state)
    if detected is not None:
        state.api_closed = detected

    message = _api_state_line(closed=detected)
    message += (
        "\n\n<b>Closed</b> binds the xmrig-proxy API to 127.0.0.1 — reachable only "
        "from the rig itself."
        "\n<b>Open</b> binds it to 0.0.0.0 — reachable from the internet, protected "
        "only by the bearer token."
    )
    if state.settings.node_url.startswith("http://"):
        message += (
            f"\n\n{constants.RED_CIRCLE} <b>Warning:</b> your node URL uses plain HTTP. "
            "Opening the API sends the bearer token in cleartext, and anyone who "
            "captures it can rewrite your pool configuration."
        )
    return message, keyboards.api_menu(currently_closed=bool(detected))


async def api_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/api — hidden shortcut; the menu route is /settings."""
    if update.message is None:
        return
    body, markup = await api_menu_content(get_state(context))
    await guards.reply(update, context, body, reply_markup=markup)


async def on_api_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle the API toggle buttons."""
    query = update.callback_query
    if query is None or query.data is None:
        return
    await query.answer()

    _, action = query.data.split(":", 1)
    if action == keyboards.CANCEL:
        await guards.edit(query, context, "Cancelled.")
        return

    state = get_state(context)
    close = action == "close"
    await guards.edit(query, context, "Working…")

    if await proxy_api.set_api_host(state, close=close):
        label = "Closed" if close else "Open"
        circle = constants.RED_CIRCLE if close else constants.GREEN_CIRCLE
        await guards.edit(query, context, f"API set to <b>{label}</b> {circle}")
    else:
        await guards.edit(query, context,
            "The API change failed. Check bot_log.log for details."
        )


# --- Power ------------------------------------------------------------------

def _issue_token(context: ContextTypes.DEFAULT_TYPE, action: str) -> str:
    token = secrets.token_urlsafe(8)
    context.user_data[_PENDING_KEY] = {
        "action": action,
        "token": token,
        "issued_at": time.monotonic(),
    }
    return token


def _consume_token(context: ContextTypes.DEFAULT_TYPE, action: str, token: str) -> bool:
    pending = context.user_data.pop(_PENDING_KEY, None)
    if not pending:
        return False
    if pending["action"] != action or not secrets.compare_digest(pending["token"], token):
        return False
    return (time.monotonic() - pending["issued_at"]) <= CONFIRM_TTL_SECS


def _power_body() -> str:
    message = formatting.headline("Power")
    message += (
        f"\n\n{constants.RED_CIRCLE} These stop mining immediately.\n"
        f"Both ask for confirmation, then wait {POWER_DELAY_SECS} seconds before "
        f"acting. Use <b>Abort pending</b> during the countdown to change your mind."
    )
    return message


async def power_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/power — shutdown, restart, and aborting a pending one."""
    if update.effective_chat is not None:
        await guards.reply(update, context, _power_body(), reply_markup=keyboards.power_menu()
        )


async def shutdown_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/turn_off_rig — hidden shortcut straight to the shutdown confirmation."""
    await _confirm_prompt(update, context, action="off", verb="shut down")


async def restart_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/restart_rig — hidden shortcut straight to the restart confirmation."""
    await _confirm_prompt(update, context, action="restart", verb="restart")


def _confirm_body(action: str, verb: str) -> str:
    return (
        f"{constants.RED_CIRCLE} This will <b>{formatting.esc(verb)}</b> the rig after "
        f"{POWER_DELAY_SECS} seconds. Mining stops immediately.\n\n"
        f"Use /cancel_power during the countdown to abort. "
        f"This confirmation expires in {CONFIRM_TTL_SECS} seconds."
    )


async def _confirm_prompt(
    update: Update, context: ContextTypes.DEFAULT_TYPE, *, action: str, verb: str
) -> None:
    if update.message is None:
        return
    token = _issue_token(context, action)
    await guards.reply(update, context, _confirm_body(action, verb), reply_markup=keyboards.power_confirm(action, token)
    )


async def on_power_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Route the power menu, its confirmations and the abort action."""
    query = update.callback_query
    if query is None or query.data is None:
        return
    await query.answer()

    parts = query.data.split(":")
    action = parts[1] if len(parts) > 1 else ""

    if action == keyboards.CANCEL:
        context.user_data.pop(_PENDING_KEY, None)
        await guards.edit(query, context, "Closed.")
        return

    if action == "abort":
        context.user_data.pop(_PENDING_KEY, None)
        ok = await asyncio.to_thread(processes.cancel_shutdown)
        await guards.edit(query, context,
            "Pending shutdown aborted."
            if ok
            else "No pending shutdown, or the abort failed.",
            reply_markup=keyboards.power_menu(),
        )
        return

    if action == "ask":
        target = parts[2] if len(parts) > 2 else ""
        if target not in {"off", "restart"}:
            return
        verb = "shut down" if target == "off" else "restart"
        token = _issue_token(context, target)
        await guards.edit(query, context, _confirm_body(target, verb), reply_markup=keyboards.power_confirm(target, token),
        )
        return

    # Execution: pwr:<off|restart>:<token>
    token = parts[2] if len(parts) > 2 else ""
    if not _consume_token(context, action, token):
        await guards.edit(query, context,
            "That confirmation has expired or does not match. Run the command again."
        )
        return

    verb = "Shutting down" if action == "off" else "Restarting"
    await guards.edit(query, context,
        f"{verb} in {POWER_DELAY_SECS} seconds. Use /cancel_power to abort."
    )

    # The old handlers called time.sleep(30) inside the coroutine, freezing the
    # entire bot. The delay is handed to the shutdown command instead, so the
    # bot stays responsive and the abort can actually reach us.
    runner = processes.shutdown_computer if action == "off" else processes.restart_computer
    if not await asyncio.to_thread(runner, POWER_DELAY_SECS):
        await guards.edit(query, context,
            "The power command failed. Is the bot running elevated?"
        )


async def cancel_power(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/cancel_power — hidden shortcut to abort a pending shutdown."""
    context.user_data.pop(_PENDING_KEY, None)
    ok = await asyncio.to_thread(processes.cancel_shutdown)
    await guards.send(
        update,
        context,
        "Pending shutdown aborted." if ok else "No pending shutdown, or the abort failed.",
    )
