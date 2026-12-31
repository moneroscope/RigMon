"""The recurring payout check: a message when MoneroOcean pays you.

Wraps the pure detection in ``services/payouts.py``. On by default; turn it
off with ``[MoneroOcean] PayoutAlerts = False``.

The first check after a fresh start only records a baseline. After a bot
outage longer than the state file's six-hour limit, payouts that arrived
meanwhile are not announced; they still show in /earnings.
"""

from __future__ import annotations

import logging

from telegram.ext import ContextTypes

from rigmon.bot import formatting, guards, historylog, jobs, statestore
from rigmon.bot.state import STATE_KEY
from rigmon.services import history, moneroocean, payouts, price

logger = logging.getLogger(__name__)

JOB_NAME = "payouts"


async def tick(context: ContextTypes.DEFAULT_TYPE) -> None:
    """One payout check. Exceptions are contained so the job survives."""
    try:
        rig_state = context.bot_data.get(STATE_KEY)
        if rig_state is None:
            return
        settings = rig_state.settings
        if not settings.payout_alerts or not settings.wallet:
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
