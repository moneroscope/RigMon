"""/interval — change job intervals without restarting.

``schedule()`` reads its interval once at build time, so editing
``CheckIntervalSecs`` in either config file had no effect until the process was
restarted. This writes the new value and reschedules the job in place.
"""

from __future__ import annotations

import dataclasses
import logging

from telegram import Update
from telegram.ext import ContextTypes

from rigmon import constants
from rigmon import settings as settings_module
from rigmon.bot import formatting, guards, jobs
from rigmon.bot.handlers import alerts as alert_handlers
from rigmon.bot.handlers import watcher as watcher_handlers
from rigmon.bot.state import STATE_KEY, get_state
from rigmon.infra import ini

logger = logging.getLogger(__name__)

MIN_INTERVAL_SECS = 30
MAX_INTERVAL_SECS = 3600

JOBS = ("watcher", "alerts")
# What the screens call them.
JOB_LABELS = {"watcher": "Miners", "alerts": "Alerts"}


def reschedule(context_or_app, job_name: str, seconds: int) -> bool:
    """Replace a repeating job with one on a new interval.

    Returns False if the job is not currently scheduled — which happens when
    alerts are disabled in config.
    """
    job_queue = context_or_app.job_queue
    existing = job_queue.get_jobs_by_name(job_name)
    if not existing:
        return False

    callback = {
        "watcher": watcher_handlers.tick,
        "alerts": alert_handlers.tick,
    }[job_name]

    for job in existing:
        job.schedule_removal()
    job_queue.run_repeating(
        callback,
        interval=seconds,
        first=seconds,
        name=job_name,
        job_kwargs=jobs.job_kwargs(),
    )
    logger.info("Rescheduled the %s job to every %d seconds", job_name, seconds)
    return True


def _persist(job_name: str, seconds: int) -> None:
    if job_name == "watcher":
        ini.set_value(
            settings_module.WATCHER_CONFIG, "WatcherActive", "CheckIntervalSecs", str(seconds)
        )
    else:
        ini.set_value(
            settings_module.MAIN_CONFIG, "Alerts", "CheckIntervalSecs", str(seconds)
        )


def current_interval(job_name: str, settings) -> int:
    """Current interval for a job, from config."""
    if job_name == "watcher":
        return watcher_handlers.check_interval_secs()
    return settings.alerts.check_interval_secs


def apply_interval(context_or_app, job_name: str, seconds: int) -> bool:
    """Persist an interval and reschedule the job. Shared by menu and command.

    Refuses an unknown job outright, before anything is written.
    """
    if job_name not in JOBS:
        logger.warning("Refusing to set an interval for unknown job %r", job_name)
        return False
    _persist(job_name, seconds)
    if job_name == "alerts":
        _refresh_alert_interval(context_or_app, seconds)
    return reschedule(context_or_app, job_name, seconds)


def _refresh_alert_interval(context_or_app, seconds: int) -> None:
    """Bring the in-memory settings in line with what was just saved.

    ``Settings`` is frozen and built once at startup, so after rescheduling,
    the job ran on the new interval while /interval, /settings and /alerts
    kept showing the old one until a restart. The watcher never had this
    problem because it reads its interval from the INI each time.
    """
    rig_state = context_or_app.bot_data.get(STATE_KEY)
    if rig_state is None:
        return
    current = rig_state.settings
    rig_state.settings = dataclasses.replace(
        current,
        alerts=dataclasses.replace(current.alerts, check_interval_secs=seconds),
    )


def intervals_body(context: ContextTypes.DEFAULT_TYPE) -> str:
    """How often each check runs. Shared by /interval and /settings."""
    settings = get_state(context).settings
    rows = [
        (
            JOB_LABELS[name],
            formatting.every(current_interval(name, settings))
            if context.job_queue.get_jobs_by_name(name)
            else "off",
        )
        for name in JOBS
    ]
    return formatting.section("Check intervals", rows)


def changed_note(job_name: str, seconds: int, applied: bool) -> str:
    """What a new interval did."""
    label = f"<b>{JOB_LABELS[job_name]}</b>"
    if applied:
        return f"{constants.GREEN_CIRCLE} {label}: checked {formatting.every(seconds)} from now on."
    return (
        f"{constants.ORANGE_CIRCLE} {label}: saved {formatting.every(seconds)}, but this "
        "check is off. See [Alerts] Enabled in config.ini."
    )


async def interval(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/interval [watcher|alerts] [seconds] — show or set a job interval."""
    settings = get_state(context).settings

    if not context.args:
        message = (
            f"{intervals_body(context)}\n\n"
            "Change one with <code>/interval watcher 120</code> or "
            "<code>/interval alerts 120</code>, in seconds "
            f"({MIN_INTERVAL_SECS} to {MAX_INTERVAL_SECS})."
        )
        await guards.send(update, context, message)
        return

    job_name = context.args[0].lower()
    if job_name not in JOBS:
        await guards.send(
            update, context, f"Unknown job. Choose one of: {', '.join(JOBS)}."
        )
        return

    if len(context.args) < 2:
        await guards.send(
            update,
            context,
            f"<b>{JOB_LABELS[job_name]}</b>: checked "
            f"{formatting.every(current_interval(job_name, settings))}.\nChange it with "
            f"<code>/interval {job_name} 120</code>.",
        )
        return

    try:
        seconds = int(context.args[1])
    except ValueError:
        await guards.send(update, context, "The interval must be a whole number of seconds.")
        return

    if not MIN_INTERVAL_SECS <= seconds <= MAX_INTERVAL_SECS:
        await guards.send(
            update,
            context,
            f"The interval must be between {MIN_INTERVAL_SECS} and "
            f"{MAX_INTERVAL_SECS} seconds.",
        )
        return

    applied = apply_interval(context, job_name, seconds)
    await guards.send(update, context, changed_note(job_name, seconds, applied))
