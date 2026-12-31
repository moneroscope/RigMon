"""The wallet and pool guard: the recurring check and its Approve button.

The first check records the pools in use and says so. After that, any
difference raises an alert that repeats every few hours until the change is
approved or undone. Only the operator can approve, and only the exact change
the button was shown for.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from telegram import Update
from telegram.ext import ContextTypes

from rigmon import constants
from rigmon.bot import formatting, guards, incidents, jobs, keyboards, statestore
from rigmon.bot.state import STATE_KEY, get_state
from rigmon.services import poolguard, proxy_api

logger = logging.getLogger(__name__)

JOB_NAME = "poolguard"
INCIDENT_KEY = "pools"
GUARD_STATE_KEY = "poolguard_state"
REMIND_SECS = 6 * 3600


@dataclass
class GuardState:
    """Runtime only: after a restart an unapproved change alerts again."""

    changed: bool | None = None  # None until the first successful check
    alerted: str = ""
    alerted_at: float = 0.0


def state_of(bot_data: dict) -> GuardState:
    current = bot_data.get(GUARD_STATE_KEY)
    if not isinstance(current, GuardState):
        current = GuardState()
        bot_data[GUARD_STATE_KEY] = current
    return current


def _describe(pools: tuple[poolguard.Pool, ...]) -> str:
    if not pools:
        return "\n(no pools)"
    return "".join(
        f"\n{constants.BULLET} {formatting.esc(pool.url)}"
        f"{'' if pool.enabled else ' (disabled)'}"
        f"\n   <code>{formatting.esc(poolguard.short_user(pool.user))}</code>"
        for pool in pools
    )


async def tick(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Compare the proxy's pools with the approved ones."""
    try:
        rig_state = context.bot_data.get(STATE_KEY)
        if rig_state is None:
            return
        settings = rig_state.settings
        pools = poolguard.parse(await proxy_api.fetch_config(rig_state))
        if pools is None:
            return  # Unreachable or no pool list: cannot tell, so say nothing.

        chat_id = settings.telegram_id
        state = state_of(context.bot_data)
        approved = poolguard.load_baseline(settings.home)

        if approved is None:
            if poolguard.save_baseline(settings.home, pools):
                state.changed = False
                await guards.notify(
                    context.bot,
                    chat_id,
                    f"{constants.GREEN_CIRCLE} <b>Wallet guard is on</b>\n"
                    f"xmrig-proxy currently mines to:{_describe(pools)}\n\n"
                    f"Check that this is yours. You will be alerted if it changes.",
                    silent=True,
                )
            return

        if pools == approved:
            if INCIDENT_KEY in incidents.get(context.bot_data).open:
                await incidents.resolve(
                    context,
                    chat_id,
                    INCIDENT_KEY,
                    f"{constants.GREEN_CIRCLE} <b>Pool settings are back to the "
                    f"approved ones</b>{_describe(pools)}",
                )
                statestore.save_state(context.bot_data)
            context.bot_data[GUARD_STATE_KEY] = GuardState(changed=False)
            return

        state.changed = True
        current = poolguard.fingerprint(pools)
        if current == state.alerted and time.time() - state.alerted_at < REMIND_SECS:
            return
        logger.warning("[poolguard] xmrig-proxy's pools differ from the approved ones")
        delivered = await incidents.raise_alert(
            context,
            chat_id,
            INCIDENT_KEY,
            f"{constants.RED_CIRCLE} <b>xmrig-proxy's wallet or pool changed</b>\n\n"
            f"<b>Now:</b>{_describe(pools)}\n\n<b>Approved:</b>{_describe(approved)}\n\n"
            f"If you did not change this, someone may be mining to their own "
            f"wallet. Correct the proxy's config and change its access token.",
            reply_markup=keyboards.pool_approve(current),
        )
        if delivered:  # Otherwise the next check tries again.
            state.alerted, state.alerted_at = current, time.time()
        statestore.save_state(context.bot_data)
    except Exception:
        logger.exception("[poolguard] tick failed; the job continues")


async def on_pool_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Approve: accept the change this button was shown for."""
    query = update.callback_query
    if query is None or query.data is None:
        return
    if not await guards.acknowledge(query):
        await guards.reject_late_press(update, context)
        return

    shown = query.data.split(":")[-1]
    rig_state = get_state(context)
    pools = poolguard.parse(await proxy_api.fetch_config(rig_state))
    if pools is None:
        await guards.send(
            update, context, "xmrig-proxy is not answering, so nothing was approved. Try again."
        )
        return
    if poolguard.fingerprint(pools) != shown:
        # Never approve something the operator has not seen.
        await guards.edit(
            query,
            context,
            f"{constants.ORANGE_CIRCLE} The pool settings have changed since this alert. "
            f"Nothing was approved; the next check reports what is in use now.",
        )
        return
    if not poolguard.save_baseline(rig_state.settings.home, pools):
        await guards.send(update, context, "Could not save the approval. See bot_log.log.")
        return

    incidents.discard(context.bot_data, INCIDENT_KEY)
    context.bot_data[GUARD_STATE_KEY] = GuardState(changed=False)
    statestore.save_state(context.bot_data)
    await guards.edit(
        query,
        context,
        f"{constants.GREEN_CIRCLE} <b>Pool change approved</b>{_describe(pools)}",
    )


def schedule(application) -> None:
    """Register the recurring check, if enabled."""
    settings = application.bot_data[STATE_KEY].settings
    if not settings.pool_guard:
        logger.info("Wallet guard is disabled in config")
        return
    application.job_queue.run_repeating(
        tick,
        interval=settings.pool_guard_check_secs,
        first=45,
        name=JOB_NAME,
        job_kwargs=jobs.job_kwargs(),
    )
    logger.info("Wallet guard checks every %d seconds", settings.pool_guard_check_secs)
