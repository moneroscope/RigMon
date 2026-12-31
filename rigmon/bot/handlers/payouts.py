"""The recurring payout check: a message when MoneroOcean or p2pool pays you.

MoneroOcean wraps the pure detection in ``services/payouts.py``; p2pool's
payouts come from its log, see ``services/p2pool.py``. On by default; turn both
off with ``[MoneroOcean] PayoutAlerts = False``.

The first check after a fresh start only records a baseline. After a bot
outage longer than the state file's six-hour limit, payouts that arrived
meanwhile are not announced; they still show in /earnings.
"""

from __future__ import annotations

import asyncio
import logging
import time

from telegram.ext import ContextTypes

from rigmon.bot import formatting, guards, historylog, jobs, statestore
from rigmon.bot.handlers import poolwatch
from rigmon.bot.state import STATE_KEY
from rigmon.services import history, moneroocean, p2pool, payouts, price

logger = logging.getLogger(__name__)

JOB_NAME = "payouts"
READER_KEY = "p2pool_log_reader"


async def tick(context: ContextTypes.DEFAULT_TYPE) -> None:
    """One payout check of each pool. A problem with one leaves the other alone."""
    await _check_moneroocean(context)
    await _check_p2pool(context)


async def _check_p2pool(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Record what p2pool paid since the last check, and say so.

    The first check only records: payouts already in the log are not news.
    """
    try:
        rig_state = context.bot_data.get(STATE_KEY)
        path = rig_state.settings.p2pool_log if rig_state is not None else None
        if path is None or not rig_state.settings.payout_alerts:
            return
        reader = context.bot_data.get(READER_KEY)
        if reader is None:
            reader = context.bot_data[READER_KEY] = p2pool.LogReader(path)
        found = await asyncio.to_thread(reader.read)
        if found is None:
            return

        log = historylog.get(context.bot_data)
        first = log.p2pool_height is None
        new = p2pool.newer(found, log.p2pool_height or 0)
        if not new and not first:
            return
        log.p2pool_height = new[-1].height if new else 0
        for payout in new:
            log.add(
                history.Event(
                    history.KEY_P2POOL_PAYOUT, payout.at, payout.at, payout.amount_xmr
                )
            )
        log.prune(time.time())
        historylog.save(context.bot_data)
        if first:
            return

        logger.info("[payouts] %d p2pool payout(s) found", len(new))
        await guards.notify(
            context.bot,
            rig_state.settings.telegram_id,
            formatting.p2pool_payout_message(
                sum(payout.amount_xmr for payout in new),
                len(new),
                await price.get_monero_price_eur(),
            ),
            silent=True,
        )
    except Exception:
        logger.exception("[payouts] p2pool check failed; the job continues")


async def _check_moneroocean(context: ContextTypes.DEFAULT_TYPE) -> None:
    """One MoneroOcean check. Exceptions are contained so the job survives."""
    try:
        rig_state = context.bot_data.get(STATE_KEY)
        if rig_state is None:
            return
        settings = rig_state.settings
        if not settings.payout_alerts or not settings.wallet:
            return
        if not poolwatch.status_of(context.bot_data).has_moneroocean:
            return

        stats = await moneroocean.get_raw_stats(settings)
        if stats is None:
            # Pool unreachable. Nothing is lost: the next successful check
            # sees the whole difference.
            return

        state = statestore.payout_state(context.bot_data)
        before = state.to_dict()
        payout = payouts.evaluate(state, stats, payouts.wallet_tag(settings.wallet))
        if state.to_dict() != before:
            statestore.save_state(context.bot_data)

        if payout is None:
            return

        logger.info(
            "[payouts] payout of %.6f XMR detected (total %.6f)",
            payout.amount_xmr,
            payout.total_paid_xmr,
        )
        historylog.record(context.bot_data, history.KEY_PAYOUT, value=payout.amount_xmr)
        eur = await price.get_monero_price_eur()
        await guards.notify(
            context.bot,
            settings.telegram_id,
            formatting.payout_message(payout, eur),
            silent=True,
        )
    except Exception:
        logger.exception("[payouts] tick failed; the job continues")


def schedule(application) -> None:
    """Register the recurring job, if enabled."""
    settings = application.bot_data[STATE_KEY].settings
    if not settings.payout_alerts:
        logger.info("Payout alerts are disabled in config")
        return
    application.job_queue.run_repeating(
        tick,
        interval=settings.payout_check_secs,
        first=90,
        name=JOB_NAME,
        job_kwargs=jobs.job_kwargs(),
    )
    logger.info("Payout check scheduled every %d seconds", settings.payout_check_secs)
