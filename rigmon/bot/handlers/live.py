"""/live — a pinned status message that keeps itself up to date.

``/live`` sends the status, pins it, and from then on edits that same message
every ``IntervalSecs`` (default 60): miners online and offline, hashrate, CPU and VRM
temperature, node sync, unpaid balance and the XMR price. You rarely need to
type /miners again.

``/live off``, or the Stop button, unpins it and stops updating.

Which message to edit is kept in ``config_watcher.ini`` under
``[LiveStatus]``, not in the state file: the state file is discarded after six
hours offline, and the live status should survive a long outage.

Pool and price data change slowly and come from public APIs, so they are
refreshed at most every ten minutes; everything else is read on each update.
"""

from __future__ import annotations

import asyncio
import logging
import time

from telegram import Update
from telegram.ext import ContextTypes

from rigmon import constants
from rigmon import settings as settings_module
from rigmon.bot import formatting, guards, jobs, keyboards
from rigmon.bot.handlers import poolwatch
from rigmon.bot.state import STATE_KEY
from rigmon.infra import ini
from rigmon.services import earnings, moneroocean, price, proxy_api, temperature

logger = logging.getLogger(__name__)

JOB_NAME = "live"
SECTION = "LiveStatus"
DEFAULT_INTERVAL_SECS = 60
MIN_INTERVAL_SECS = 30
POOL_CACHE_KEY = "live_pool_cache"
POOL_CACHE_SECS = 600

STOPPED_TEXT = "<i>Live status stopped. Send /live to start it again.</i>"
REPLACED_TEXT = "<i>Live status moved to a newer message.</i>"
GONE_TEXT = (
    f"{constants.ORANGE_CIRCLE} Live status stopped: its message was deleted or "
    "can no longer be edited. Send /live to start it again."
)


# --- Where the live message is ------------------------------------------------

def location() -> tuple[int, int] | None:
    """(chat id, message id) of the live message, or None when it is off."""
    chat_id = ini.read_int(settings_module.WATCHER_CONFIG, SECTION, "ChatId", 0)
    message_id = ini.read_int(settings_module.WATCHER_CONFIG, SECTION, "MessageId", 0)
    if chat_id and message_id:
        return chat_id, message_id
    return None


def _remember(chat_id: int, message_id: int) -> None:
    ini.set_value(settings_module.WATCHER_CONFIG, SECTION, "ChatId", str(chat_id))
    ini.set_value(settings_module.WATCHER_CONFIG, SECTION, "MessageId", str(message_id))


def _forget() -> None:
    ini.set_value(settings_module.WATCHER_CONFIG, SECTION, "MessageId", "")


def interval_secs() -> int:
    return max(
        MIN_INTERVAL_SECS,
        ini.read_int(
            settings_module.WATCHER_CONFIG, SECTION, "IntervalSecs", DEFAULT_INTERVAL_SECS
        ),
    )


# --- Content ------------------------------------------------------------------

async def _pool_data(context, settings) -> tuple[float | None, float | None]:
    """Unpaid balance and XMR price, refreshed at most every ten minutes."""
    cache = context.bot_data.setdefault(
        POOL_CACHE_KEY, {"at": 0.0, "unpaid": None, "price": None}
    )
    if time.time() - cache["at"] >= POOL_CACHE_SECS:
        ask_pool = poolwatch.status_of(context.bot_data).has_moneroocean
        raw, eur = await asyncio.gather(
            moneroocean.get_raw_stats(settings) if ask_pool else asyncio.sleep(0),
            price.get_monero_price_eur(),
        )
        record = earnings.compute(raw, eur)
        if record is not None or not ask_pool:
            cache["unpaid"] = record.due_xmr if record is not None else None
        if eur is not None:
            cache["price"] = eur
        cache["at"] = time.time()
    return cache["unpaid"], cache["price"]


async def content(context: ContextTypes.DEFAULT_TYPE) -> str:
    """The live status text, with an 'Updated' line."""
    rig_state = context.bot_data[STATE_KEY]
    settings = rig_state.settings
    summary, workers, node, temps, pool = await asyncio.gather(
        proxy_api.fetch_summary(rig_state),
        proxy_api.fetch_workers(rig_state),
        proxy_api.fetch_node_info(rig_state),
        asyncio.to_thread(temperature.read_all, settings),
        _pool_data(context, settings),
    )
    unpaid, eur = pool
    body = formatting.live_status(
        summary=summary,
        workers=workers,
        node=node,
        cpu_c=temps.cpu_celsius,
        vrm_c=temps.vrm_celsius,
        unpaid_xmr=unpaid,
        price_eur=eur,
        pools=poolwatch.status_of(context.bot_data),
    )
    return f"{body}\n\n{formatting.updated_line()} · {formatting.every(interval_secs())}"


# --- The recurring update -----------------------------------------------------

async def tick(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Edit the live message. Does nothing while live status is off."""
    try:
        where = location()
        if where is None:
            return
        text = await content(context)
        result = await guards.edit_by_id(
            context.bot, where[0], where[1], text, reply_markup=keyboards.live_menu()
        )
        if result == guards.EDIT_GONE:
            # Deleted in the chat, or no longer editable. Say so: otherwise
            # the pinned message just stops changing and looks frozen.
            logger.warning("[live] the live message is gone; live status turned off")
            _forget()
            await guards.unpin(context.bot, *where)
            await guards.notify(context.bot, where[0], GONE_TEXT, silent=True)
    except Exception:
        logger.exception("[live] tick failed; the job continues")


def schedule(application) -> None:
    """Always scheduled; a tick with live status off returns immediately."""
    interval = interval_secs()
    application.job_queue.run_repeating(
        tick, interval=interval, first=20, name=JOB_NAME, job_kwargs=jobs.job_kwargs()
    )
    logger.info("Live status job scheduled every %d seconds", interval)


# --- /live and its buttons ----------------------------------------------------

async def _stop(context) -> bool:
    """Unpin and freeze the current live message. False if none was running."""
    where = location()
    if where is None:
        return False
    _forget()
    await guards.unpin(context.bot, *where)
    await guards.edit_by_id(context.bot, where[0], where[1], STOPPED_TEXT)
    return True


async def live(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/live — start (or move) the pinned live status. /live off stops it."""
    argument = context.args[0].lower() if context.args else ""
    if argument in {"off", "stop"}:
        stopped = await _stop(context)
        await guards.send(
            update,
            context,
            "Live status stopped." if stopped else "Live status was not running.",
        )
        return

    chat = update.effective_chat
    if chat is None:
        return

    # Only one live message: retire the previous one.
    previous = location()
    if previous is not None:
        _forget()
        await guards.unpin(context.bot, *previous)
        await guards.edit_by_id(context.bot, previous[0], previous[1], REPLACED_TEXT)

    message = await guards.send_and_get(
        context.bot, chat.id, await content(context), reply_markup=keyboards.live_menu()
    )
    if message is None:
        await guards.send(update, context, "Could not send the live status. See bot_log.log.")
        return

    _remember(chat.id, message.message_id)
    if not await guards.pin(context.bot, chat.id, message.message_id):
        await guards.send(
            update,
            context,
            f"{constants.ORANGE_CIRCLE} Live status started but could not be pinned. "
            f"It still updates {formatting.every(interval_secs())}.",
        )


async def on_live_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Refresh and Stop under the live message."""
    query = update.callback_query
    if query is None or query.data is None:
        return
    await guards.acknowledge(query)

    action = query.data.split(":")[1] if ":" in query.data else ""
    where = location()
    pressed = query.message.message_id if query.message is not None else None
    if where is None or pressed != where[1]:
        # A button on an old live message.
        await guards.edit(query, context, REPLACED_TEXT if where else STOPPED_TEXT)
        return

    if action == "stop":
        await _stop(context)
        return

    if action == "refresh":
        await guards.edit(
            query, context, await content(context), reply_markup=keyboards.live_menu()
        )
