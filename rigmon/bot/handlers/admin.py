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
from rigmon.bot import formatting, guards, keyboards, maintenance
from rigmon.bot.state import get_state
from rigmon.services import node, processes, proxy_api
from rigmon.settings import Settings

logger = logging.getLogger(__name__)

# Seconds a confirmation button stays valid. A stale button from an old
# message does nothing after this.
CONFIRM_TTL_SECS = 120

# Grace period before the machine actually powers off, so you can /cancel_power.
POWER_DELAY_SECS = 30

# "Restart anyway" is offered after a wait of minutes, so it stays valid longer.
FORCE_TTL_SECS = 900

_PENDING_KEY = "pending_power"
# An asyncio.Event while a power action is under way; setting it aborts.
_ABORT_KEY = "power_abort"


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

def _issue_token(
    context: ContextTypes.DEFAULT_TYPE, action: str, ttl_secs: int = CONFIRM_TTL_SECS
) -> str:
    token = secrets.token_urlsafe(8)
    context.user_data[_PENDING_KEY] = {
        "action": action,
        "token": token,
        "issued_at": time.monotonic(),
        "ttl": ttl_secs,
    }
    return token


def _consume_token(context: ContextTypes.DEFAULT_TYPE, action: str, token: str) -> bool:
    pending = context.user_data.pop(_PENDING_KEY, None)
    if not pending:
        return False
    if pending["action"] != action or not secrets.compare_digest(pending["token"], token):
        return False
    return (time.monotonic() - pending["issued_at"]) <= pending["ttl"]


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


def _confirm_body(verb: str, settings: Settings) -> str:
    first = (
        "monerod and p2pool are stopped cleanly first, which can take a few minutes.\n\n"
        if settings.node_script
        else ""
    )
    return (
        f"{constants.RED_CIRCLE} This will <b>{formatting.esc(verb)}</b> the rig after "
        f"{POWER_DELAY_SECS} seconds. Mining stops immediately.\n\n"
        f"{first}"
        f"Use /cancel_power before then to abort. "
        f"This confirmation expires in {CONFIRM_TTL_SECS} seconds."
    )


async def _confirm_prompt(
    update: Update, context: ContextTypes.DEFAULT_TYPE, *, action: str, verb: str
) -> None:
    if update.message is None:
        return
    token = _issue_token(context, action)
    await guards.reply(
        update,
        context,
        _confirm_body(verb, get_state(context).settings),
        reply_markup=keyboards.power_confirm(action, token),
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
        await guards.edit(query, context, await _abort(context), reply_markup=keyboards.power_menu())
        return

    if action == "ask":
        target = parts[2] if len(parts) > 2 else ""
        if target not in {"off", "restart"}:
            return
        verb = "shut down" if target == "off" else "restart"
        token = _issue_token(context, target)
        await guards.edit(
            query,
            context,
            _confirm_body(verb, get_state(context).settings),
            reply_markup=keyboards.power_confirm(target, token),
        )
        return

    # Execution: pwr:<off|restart>:<token>[:force]
    token = parts[2] if len(parts) > 2 else ""
    if not _consume_token(context, action, token):
        await guards.edit(query, context,
            "That confirmation has expired or does not match. Run the command again."
        )
        return

    force = parts[3:] == [keyboards.FORCE]
    if force or get_state(context).settings.node_script is None:
        await _schedule_power(query, context, action)
        return

    window = maintenance.get(context.bot_data)
    if window.busy:
        await guards.edit(query, context, maintenance.busy_message(window))
        return
    abort = asyncio.Event()
    context.bot_data[_ABORT_KEY] = abort
    try:
        # Held through the countdown, so nothing starts the node again.
        async with window.hold(
            "shutdown of the rig" if action == "off" else "restart of the rig",
            maintenance.quiet_secs_for(get_state(context).settings),
        ):
            await _stop_node_then_power(query, context, action, abort)
    finally:
        context.bot_data.pop(_ABORT_KEY, None)


async def _stop_node_then_power(query, context, action: str, abort: asyncio.Event) -> None:
    """Windows gives monerod no time to save the blockchain, so stop it first.

    An abort at any point leaves the rig as it was: if the node ran before, it
    is started again.
    """
    script = get_state(context).settings.node_script
    was_running = bool(await asyncio.to_thread(node.running))
    if was_running:
        await guards.edit(query, context,
            "Stopping monerod and p2pool cleanly. This can take a few minutes. "
            "Use /cancel_power to abort."
        )
        problem = await asyncio.to_thread(node.stop, script)
        if problem:
            what = "shut down" if action == "off" else "restarted"
            text = f"{constants.RED_CIRCLE} The rig was not {what}. {formatting.esc(problem)}"
            if abort.is_set():
                await guards.edit(query, context, text)
                return
            token = _issue_token(context, action, FORCE_TTL_SECS)
            await guards.edit(query, context,
                f"{text}\n\nContinuing anyway can damage the blockchain.",
                reply_markup=keyboards.power_force(action, token),
            )
            return

    scheduled = False
    if not abort.is_set():
        scheduled = await _schedule_power(query, context, action)
        if scheduled:
            try:
                await asyncio.wait_for(abort.wait(), POWER_DELAY_SECS + 5)
            except asyncio.TimeoutError:
                return
            # The abort may have arrived just before Windows had the command.
            await asyncio.to_thread(processes.cancel_shutdown)

    outcome = (
        "Aborted. The rig stays on."
        if abort.is_set()
        else f"{constants.RED_CIRCLE} The power command failed. Is the bot running elevated?"
    )
    if was_running:
        await guards.edit(query, context, f"{outcome}\n\nStarting monerod again…")
        problem = await asyncio.to_thread(node.start, script)
        outcome += "\n\n" + (
            f"{constants.RED_CIRCLE} {formatting.esc(problem)}"
            if problem
            else f"{constants.GREEN_CIRCLE} monerod is running. p2pool starts once it is synced."
        )
    await guards.edit(query, context, outcome)


async def _schedule_power(query, context, action: str) -> bool:
    """Hand the countdown to Windows. False, with the reason shown, if refused."""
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
        return False
    return True


async def _abort(context: ContextTypes.DEFAULT_TYPE) -> str:
    """Stop whatever power action is pending, and say what happened."""
    context.user_data.pop(_PENDING_KEY, None)
    running = context.bot_data.get(_ABORT_KEY)
    if running is not None:
        running.set()
    if not await asyncio.to_thread(processes.cancel_shutdown) and running is None:
        return "No pending shutdown, or the abort failed."
    if running is not None:
        return "Aborting. If monerod and p2pool were stopped for this, they are started again."
    return "Pending shutdown aborted."


async def cancel_power(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/cancel_power — hidden shortcut to abort a pending shutdown."""
    await guards.send(update, context, await _abort(context))
