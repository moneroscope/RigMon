"""/settings — one place for API access, alert thresholds, job intervals and reports.

These were three top-level commands (`/api`, `/alerts`, `/interval`) doing the
same kind of thing. They are one menu now. The old commands still work as
hidden shortcuts, and `/interval <job> <seconds>` remains the way to set a
value the preset buttons do not cover.
"""

from __future__ import annotations

import logging

from telegram import Update
from telegram.ext import ContextTypes

from rigmon.bot import formatting, guards, keyboards
from rigmon.bot.handlers import admin, reports
from rigmon.bot.handlers import alerts as alert_handlers
from rigmon.bot.handlers import intervals as interval_handlers
from rigmon.bot.state import get_state

logger = logging.getLogger(__name__)


def _menu_body() -> str:
    return (
        f"{formatting.title('Settings')}\n\n"
        "<b>API access</b>: only this rig can reach the xmrig-proxy API, or everyone\n"
        "<b>Alert thresholds</b>: when a temperature is reported\n"
        "<b>Check intervals</b>: how often miners and alerts are checked\n"
        "<b>Reports</b>: internet outages and the weekly summary"
    )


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
    in_time = await guards.acknowledge(query)

    parts = query.data.split(":")
    action = parts[1] if len(parts) > 1 else ""

    if action == keyboards.CANCEL:
        await guards.edit(query, context, "Closed.")
        return

    if not in_time:
        await guards.reject_late_press(update, context)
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
        body = alert_handlers.thresholds_body(get_state(context).settings)
        await guards.edit(query, context, body, reply_markup=keyboards.settings_back())
        return

    if action == "reports":
        body, markup = reports.menu(context)
        await guards.edit(query, context, body, reply_markup=markup)
        return

    if action == "rep":
        name, value = [*parts[2:4], "", ""][:2]
        body, markup = await reports.on_button(context, name, value)
        await guards.edit(query, context, body, reply_markup=markup)
        return

    if action == "intervals":
        await guards.edit(query, context, interval_handlers.intervals_body(context),
            reply_markup=keyboards.interval_jobs_menu(),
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
            f"<b>{interval_handlers.JOB_LABELS[job]}</b>: checked "
            f"{formatting.every(current)}.\n\n"
            f"Pick a new interval, or send <code>/interval {job} 180</code> for any "
            "other number of seconds.",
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
        note = interval_handlers.changed_note(job, seconds, applied)
        await guards.edit(query, context,
            f"{note}\n\n{interval_handlers.intervals_body(context)}",
            reply_markup=keyboards.interval_jobs_menu(),
        )
        return


async def alerts_shortcut(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/alerts — hidden shortcut straight to the alert section."""
    settings = get_state(context).settings
    await guards.send(
        update, context, alert_handlers.alerts_body(settings, context.bot_data)
    )
