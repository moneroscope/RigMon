"""The heartbeat job: start, success and fail pings to healthchecks.io.

Configured by ``[Heartbeat] Url`` (or ``RIGMON_HEARTBEAT_URL``). Empty means
off. The decisions live in ``services/heartbeat.py``; this module only fetches
the miner list, sends the ping and keeps a little state for /health.

The URL is never logged in full: :func:`services.heartbeat.mask` shows the
host and its last four characters.
"""

from __future__ import annotations

import logging
import time

from telegram.ext import ContextTypes

from rigmon import version
from rigmon.bot import formatting, jobs, maintenance
from rigmon.bot.state import STATE_KEY
from rigmon.infra import http
from rigmon.services import heartbeat, proxy_api

logger = logging.getLogger(__name__)

JOB_NAME = "heartbeat"
START_JOB_NAME = "heartbeat-start"
HEARTBEAT_STATE_KEY = "heartbeat_state"
# When pings keep failing, log the first and then every this many.
FAILURE_LOG_EVERY = 10


def state_of(bot_data: dict) -> heartbeat.HeartbeatState:
    current = bot_data.get(HEARTBEAT_STATE_KEY)
    if not isinstance(current, heartbeat.HeartbeatState):
        current = heartbeat.HeartbeatState()
        bot_data[HEARTBEAT_STATE_KEY] = current
    return current


async def send(context: ContextTypes.DEFAULT_TYPE, signal: str, message: str) -> bool:
    """Ping one signal. Records the outcome for /health. Never raises."""
    settings = context.bot_data[STATE_KEY].settings
    base = settings.heartbeat_url
    state = state_of(context.bot_data)

    error = await http.post_text(heartbeat.signal_url(base, signal), message)
    if error is None:
        if state.failures_in_a_row:
            logger.info(
                "[heartbeat] %s is answering again after %d failed ping(s)",
                heartbeat.mask(base),
                state.failures_in_a_row,
            )
        state.failures_in_a_row = 0
        state.last_ok_at = time.time()
        state.last_signal = signal
        state.last_message = message
        state.last_error = ""
        if signal == heartbeat.FAIL:
            logger.warning("[heartbeat] reported a failure: %s", message)
        return True

    state.failures_in_a_row += 1
    state.last_error = error
    if state.failures_in_a_row == 1 or state.failures_in_a_row % FAILURE_LOG_EVERY == 0:
        logger.warning(
            "[heartbeat] ping to %s failed: %s (failure %d in a row). The "
            "service will alert you if this goes on; check the URL in "
            "[Heartbeat] if it never succeeds.",
            heartbeat.mask(base),
            error,
            state.failures_in_a_row,
        )
    return False


async def start(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Tell the service the bot has just started."""
    try:
        await send(context, heartbeat.START, f"RigMon v{version.__version__} started")
    except Exception:
        logger.exception("[heartbeat] start ping failed; the job continues")


async def tick(context: ContextTypes.DEFAULT_TYPE) -> None:
    """One heartbeat: look at mining, then send success or fail."""
    try:
        rig_state = context.bot_data.get(STATE_KEY)
        if rig_state is None:
            return
        settings = rig_state.settings

        workers = await proxy_api.fetch_workers(rig_state)
        up = [worker for worker in workers or [] if worker.is_online]
        decision = heartbeat.evaluate(
            state_of(context.bot_data),
            reachable=workers is not None,
            up=len(up),
            down=len(formatting.recently_down(workers)),
            hashrate_khs=sum(worker.hashrate_10m for worker in up),
            in_maintenance=maintenance.get(context.bot_data).quiet(),
            report_mining=settings.heartbeat_report_mining,
        )
        await send(context, decision.signal, decision.message)
    except Exception:
        logger.exception("[heartbeat] tick failed; the job continues")


def schedule(application) -> None:
    """Start signal now, then a ping every interval. Off without a URL."""
    settings = application.bot_data[STATE_KEY].settings
    if not settings.heartbeat_url:
        logger.info("Heartbeat is off: no [Heartbeat] Url in config.ini")
        return
    application.job_queue.run_once(
        start, 5, name=START_JOB_NAME, job_kwargs=jobs.job_kwargs()
    )
    application.job_queue.run_repeating(
        tick,
        interval=settings.heartbeat_interval_secs,
        first=30,
        name=JOB_NAME,
        job_kwargs=jobs.job_kwargs(),
    )
    logger.info(
        "Heartbeat to %s every %d seconds%s",
        heartbeat.mask(settings.heartbeat_url),
        settings.heartbeat_interval_secs,
        ", with mining status" if settings.heartbeat_report_mining else "",
    )
