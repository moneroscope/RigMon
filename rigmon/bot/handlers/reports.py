"""Reports: internet outages and the weekly summary, and their switches.

The bot cannot tell you that the internet is down while it is down. It notes
when the connection went and tells you as soon as it is back.

The weekly summary is sent on the chosen day and time. If the rig is off at
that moment it follows within a day, otherwise that week is skipped.

Both are set in ``[Reports]`` of config.ini and under /settings, Reports.
"""

from __future__ import annotations

import dataclasses
import logging
import time

from telegram.ext import ContextTypes

from rigmon import settings as settings_module
from rigmon.bot import formatting, guards, historylog, incidents, jobs, keyboards
from rigmon.bot.state import STATE_KEY, get_state
from rigmon.infra import ini
from rigmon.services import connectivity, history

logger = logging.getLogger(__name__)

JOB_NAME = "reports"
CHECK_INTERVAL_SECS = 60


async def tick(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Check the internet, then send whatever is due."""
    try:
        rig_state = context.bot_data.get(STATE_KEY)
        if rig_state is None:
            return
        settings = rig_state.settings
        log = historylog.get(context.bot_data)
        before = log.to_dict()

        if settings.internet_alerts:
            log.note_internet(await connectivity.online(), time.time())
            await _tell_about_outages(context, settings.telegram_id, log)
        else:
            log.forget_internet()
        await _weekly(context, settings, log)

        if log.to_dict() != before:
            historylog.save(context.bot_data)
    except Exception:
        logger.exception("[reports] tick failed; the job continues")


async def _tell_about_outages(context, chat_id: int, log: history.History) -> None:
    """Send the outages not reported yet; the rest waits for the next check."""
    while log.unreported:
        start, end = log.unreported[0]
        text = formatting.internet_back(incidents.period(start, end))
        if await guards.notify(context.bot, chat_id, text, silent=True) is None:
            return
        log.unreported.pop(0)


async def _weekly(context, settings, log: history.History) -> None:
    now = time.time()
    if log.last_summary is None:
        log.last_summary = now  # Just installed: wait for the next one.
        return
    if not settings.weekly_summary:
        return
    if history.summary_due(log.last_summary, now, settings.weekly_day, settings.weekly_time):
        if await _send_summary(context, settings.telegram_id):
            log.last_summary = now


async def _send_summary(context, chat_id: int) -> bool:
    found = history.weekly(
        historylog.get(context.bot_data), incidents.ongoing(context.bot_data), time.time()
    )
    text = formatting.weekly_message(found)
    return await guards.notify(context.bot, chat_id, text, silent=True) is not None


def schedule(application) -> None:
    """Register the recurring job. It runs even when both are off, so that a
    switch in /settings works at once."""
    application.job_queue.run_repeating(
        tick, interval=CHECK_INTERVAL_SECS, first=10, name=JOB_NAME, job_kwargs=jobs.job_kwargs()
    )


# --- /settings, Reports --------------------------------------------------------------


def menu(context: ContextTypes.DEFAULT_TYPE, note: str = ""):
    """The Reports screen and its buttons, with an optional note on top."""
    settings = get_state(context).settings
    body = formatting.reports_message(
        internet=settings.internet_alerts,
        weekly=settings.weekly_summary,
        day=settings.weekly_day,
        at=settings.weekly_time,
    )
    markup = keyboards.reports_menu(
        internet=settings.internet_alerts, weekly=settings.weekly_summary, day=settings.weekly_day
    )
    return (f"{note}\n\n{body}" if note else body), markup


def _apply(context, key: str, value: str, **changes) -> None:
    """Save one setting and use it from now on, without a restart."""
    ini.set_value(settings_module.MAIN_CONFIG, "Reports", key, value)
    rig_state = get_state(context)
    rig_state.settings = dataclasses.replace(rig_state.settings, **changes)


async def on_button(context: ContextTypes.DEFAULT_TYPE, action: str, value: str):
    """Carry out one button of the Reports screen. Returns the screen again.

    A button carries the state it leads to, not "switch", so pressing it twice
    does the same as once.
    """
    turn_on = value == "1"
    note = ""
    if action == "internet" and value in ("0", "1"):
        _apply(context, "InternetAlerts", str(turn_on), internet_alerts=turn_on)
    elif action == "weekly" and value in ("0", "1"):
        _apply(context, "WeeklySummary", str(turn_on), weekly_summary=turn_on)
        _restart_week(context)
    elif action == "day" and value in tuple("0123456"):
        day = int(value)
        _apply(context, "WeeklySummaryDay", settings_module.WEEKDAYS[day], weekly_day=day)
        _restart_week(context)
    elif action == "now":
        sent = await _send_summary(context, get_state(context).settings.telegram_id)
        note = "The summary is below." if sent else "Could not send the summary. Try again."
    return menu(context, note)


def _restart_week(context) -> None:
    """Choosing today, after the time has passed, must not send one at once."""
    historylog.get(context.bot_data).last_summary = time.time()
    historylog.save(context.bot_data)
