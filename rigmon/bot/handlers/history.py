"""/history: outages, hashrate per day and events, and the job that records them.

Alerts, restarts and payouts are recorded where they happen, through
``bot/historylog.py``. The job here adds what nothing else knows: the hashrate
every 10 minutes, and once a minute that the bot is still alive.
"""

from __future__ import annotations

import logging
import time

from telegram import Update
from telegram.ext import ContextTypes

from rigmon.bot import formatting, guards, historylog, incidents, jobs, keyboards
from rigmon.bot.state import STATE_KEY
from rigmon.services import history, proxy_api

logger = logging.getLogger(__name__)

JOB_NAME = "history"
CHECK_INTERVAL_SECS = 60

HISTORY_VIEW = "history"


async def tick(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Note that the bot is alive; every 10 minutes also read the hashrate."""
    try:
        rig_state = context.bot_data.get(STATE_KEY)
        if rig_state is None:
            return
        log = historylog.get(context.bot_data)
        now = time.time()
        log.beat(now)
        if log.reading_due(now):
            log.last_reading = now
            summary = await proxy_api.fetch_summary(rig_state)
            # A proxy that has just started has no full 10-minute average yet;
            # its first values would pull the day down for no reason.
            if summary is not None and summary.uptime_secs >= history.READING_INTERVAL_SECS:
                log.add_reading(summary.hashrate_10m, now)
        historylog.save(context.bot_data)
    except Exception:
        logger.exception("[history] tick failed; the job continues")


def schedule(application) -> None:
    """Register the recurring job."""
    application.job_queue.run_repeating(
        tick, interval=CHECK_INTERVAL_SECS, first=5, name=JOB_NAME, job_kwargs=jobs.job_kwargs()
    )


def parse_period(text: str) -> int:
    """30 for "30", otherwise 7."""
    return 30 if text.strip() == "30" else 7


def content(context: ContextTypes.DEFAULT_TYPE, argument: str = ""):
    """The /history message and its buttons."""
    days = parse_period(argument)
    ongoing = [
        history.Event(key, item.opened_at)
        for key, item in incidents.get(context.bot_data).open.items()
    ]
    found = history.report(historylog.get(context.bot_data), ongoing, days, time.time())
    return [formatting.history_message(found)], keyboards.history_menu(days)


async def show(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/history: the last 7 days. /history 30: the last 30, week by week."""
    chunks, markup = content(context, context.args[0] if context.args else "")
    await guards.reply(update, context, chunks, reply_markup=markup)
