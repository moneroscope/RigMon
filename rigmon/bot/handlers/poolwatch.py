"""The active pool: checked every minute, with one message while on a backup.

xmrig-proxy moves to the next pool by itself when the main one fails, and back
again later. This only reports it. The alert is a single message that is
updated once the main pool is back.

Not knowing the active pool is never an alert.
"""

from __future__ import annotations

import asyncio
import logging

from telegram.ext import ContextTypes

from rigmon.bot import formatting, incidents, jobs, maintenance, statestore
from rigmon.bot.state import STATE_KEY
from rigmon.services import poolguard, pools, proxy_api

logger = logging.getLogger(__name__)

JOB_NAME = "poolwatch"
CHECK_INTERVAL_SECS = 60
INCIDENT_KEY = "backup-pool"
STATUS_KEY = "pool_status"


def status_of(bot_data: dict) -> pools.PoolStatus:
    current = bot_data.get(STATUS_KEY)
    if not isinstance(current, pools.PoolStatus):
        current = pools.PoolStatus()
        bot_data[STATUS_KEY] = current
    return current


async def tick(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Find the active pool, and report a move to or from a backup."""
    try:
        rig_state = context.bot_data.get(STATE_KEY)
        if rig_state is None:
            return
        status = status_of(context.bot_data)
        found = pools.configured(poolguard.parse(await proxy_api.fetch_config(rig_state)))
        if found is None:
            # The proxy is not answering, which has an alert of its own.
            status.index = status.candidate = None
            return
        confirmed = status.note(found, await asyncio.to_thread(pools.active, found))
        if not confirmed or status.current is None:
            return
        if maintenance.get(context.bot_data).quiet():
            return
        await _report(context, rig_state.settings, status)
    except Exception:
        logger.exception("[poolwatch] tick failed; the job continues")


async def _report(context, settings, status: pools.PoolStatus) -> None:
    incident = incidents.get(context.bot_data).open.get(INCIDENT_KEY)
    chat_id = settings.telegram_id
    main = status.pools[0].name
    if status.on_backup:
        if not settings.alerts.enabled:
            return
        text = formatting.backup_pool(main, status.current.name)
        if incident is None:
            logger.info("[poolwatch] mining on a backup pool")
            await incidents.raise_alert(context, chat_id, INCIDENT_KEY, text)
        elif incident.text != text:  # On to the next backup.
            await incidents.ease(context, chat_id, INCIDENT_KEY, text)
        else:
            return
    elif incident is not None:
        logger.info("[poolwatch] mining on the main pool again")
        await incidents.resolve(context, chat_id, INCIDENT_KEY, formatting.main_pool_back(main))
    else:
        return
    statestore.save_state(context.bot_data)


def schedule(application) -> None:
    """Always scheduled: /rig, /live and /earnings use what it finds."""
    application.job_queue.run_repeating(
        tick, interval=CHECK_INTERVAL_SECS, first=5, name=JOB_NAME, job_kwargs=jobs.job_kwargs()
    )
