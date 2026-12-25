"""/settings — one place for API access, alert thresholds and job intervals.

These were three top-level commands (`/api`, `/alerts`, `/interval`) doing the
same kind of thing. They are one menu now. The old commands still work as
hidden shortcuts, and `/interval <job> <seconds>` remains the way to set a
value the preset buttons do not cover.
"""

from __future__ import annotations

import logging

from telegram import Update
from telegram.ext import ContextTypes

from rigmon import constants
from rigmon.bot import formatting, guards, keyboards
from rigmon.bot.handlers import admin
from rigmon.bot.handlers import alerts as alert_handlers
from rigmon.bot.handlers import intervals as interval_handlers
from rigmon.bot.state import get_state

logger = logging.getLogger(__name__)


def _menu_body() -> str:
    message = formatting.headline("Settings")
    message += (
        f"\n\n{constants.BULLET} <b>API access</b> — expose the xmrig-proxy API "
        f"beyond the rig, or keep it on loopback"
        f"\n{constants.BULLET} <b>Alert thresholds</b> — temperature bands and "
        f"proxy failure tolerance"
        f"\n{constants.BULLET} <b>Check intervals</b> — how often the watcher and "
        f"alarms run"
    )
    return message


async def settings_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/settings — the top-level configuration menu."""
    if update.effective_chat is not None:
        await guards.reply(update, context, _menu_body(), reply_markup=keyboards.settings_menu()
        )


async def on_settings_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Route the settings menu and its submenus."""
    query = update.callback_query
    if query is None or query.data is None:
        return
    await query.answer()

    parts = query.data.split(":")
    action = parts[1] if len(parts) > 1 else ""

    if action == keyboards.CANCEL:
        await guards.edit(query, context, "Closed.")
        return

    if action == "menu":
        await guards.edit(query, context, _menu_body(), reply_markup=keyboards.settings_menu()
        )
        return

    if action == "api":
        state = get_state(context)
        body, markup = await admin.api_menu_content(state)
        await guards.edit(query, context, body, reply_markup=markup)
        return

    if action == "alerts":
        settings = get_state(context).settings
        body = alert_handlers.alerts_body(settings, context.bot_data)
        body += "\n\n<i>Thresholds are edited in [Alerts] in config.ini.</i>"
        await guards.edit(query, context, body, reply_markup=keyboards.settings_menu()
        )
        return

    if action == "intervals":
        await guards.edit(query, context, _intervals_body(context), reply_markup=keyboards.interval_jobs_menu(),
        )
        return

    if action == "int":
        job = parts[2] if len(parts) > 2 else ""
        if job not in interval_handlers.JOBS:
            await guards.edit(query, context, "Unknown job.")
            return
        settings = get_state(context).settings
        current = interval_handlers.current_interval(job, settings)
        await guards.edit(query, context,
            f"<b>{formatting.esc(job)}</b> runs every {current}s.\n\n"
            f"Pick a new interval, or use "
            f"<code>/interval {formatting.esc(job)} 180</code> for any other value.",
            reply_markup=keyboards.interval_presets_menu(job),
        )
        return

    if action == "setint":
        job = parts[2] if len(parts) > 2 else ""
        try:
            seconds = int(parts[3])
        except (IndexError, ValueError):
            await guards.edit(query, context, "Invalid interval.")
            return
        # The buttons only ever carry valid values, but the callback data is
        # still input: an unknown job used to be written into [Alerts] and
        # then crash on a KeyError.
        if job not in interval_handlers.JOBS or not (
            interval_handlers.MIN_INTERVAL_SECS
            <= seconds
            <= interval_handlers.MAX_INTERVAL_SECS
        ):
            await guards.edit(
                query, context, "Invalid interval.", reply_markup=keyboards.interval_jobs_menu()
            )
            return
        applied = interval_handlers.apply_interval(context, job, seconds)
        symbol = constants.GREEN_CIRCLE if applied else constants.ORANGE_CIRCLE
        note = "" if applied else " (that job is not currently scheduled)"
        await guards.edit(query, context,
            f"{symbol} <b>{formatting.esc(job)}</b> now runs every {seconds}s"
            f"{formatting.esc(note)}. Saved to config.",
            reply_markup=keyboards.interval_jobs_menu(),
        )
        return


def _intervals_body(context: ContextTypes.DEFAULT_TYPE) -> str:
    settings = get_state(context).settings
    message = formatting.headline("Check intervals")
    for job in interval_handlers.JOBS:
        scheduled = bool(context.job_queue.get_jobs_by_name(job))
        value = (
            f"{interval_handlers.current_interval(job, settings)}s"
            if scheduled
            else "not scheduled"
        )
        message += formatting.field(job, value)
    message += "\n\nChanges apply immediately and are written to the config file."
    return message


async def alerts_shortcut(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/alerts — hidden shortcut straight to the alert section."""
    settings = get_state(context).settings
    await guards.send(
        update, context, alert_handlers.alerts_body(settings, context.bot_data)
    )
