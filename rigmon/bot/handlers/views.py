"""The Refresh button under /miners, /a, /o, /rig, /n, /s, /health, /earnings,
/forecast and /history.

Refreshing re-renders the view into the same message, so the chat does not
fill up with copies. When the new content no longer fits in one message — a
long /miners list — it is sent below instead, and the old message loses its
button so only the newest copy can be refreshed.
"""

from __future__ import annotations

import logging

from telegram import InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from rigmon.bot import guards, keyboards
from rigmon.bot.handlers import diagnostics, history, stats, status
from rigmon.services import forecast

logger = logging.getLogger(__name__)


async def _content(
    context: ContextTypes.DEFAULT_TYPE, view: str
) -> tuple[list[str], InlineKeyboardMarkup | None]:
    """The messages of a view and the buttons under them; nothing if unknown.

    ``view`` is what the button carried, such as "miners" or "forecast:5.325".
    """
    name, _, argument = view.partition(":")
    if view in status.MINER_VIEWS:
        return await status.miners_content(context, view)
    if name == history.HISTORY_VIEW:
        return history.content(context, argument)
    if view == diagnostics.HEALTH_VIEW:
        chunks = await diagnostics.health_content(context)
    elif view in status.RIG_VIEWS:
        chunks = await status.rig_content(context, view)
    elif view == stats.EARNINGS_VIEW:
        chunks = await stats.earnings_content(context)
    elif name == stats.FORECAST_VIEW:
        chunks = [await stats.forecast_content(context, forecast.parse_amount(argument))]
    else:
        return [], None
    return chunks, keyboards.refresh_button(view)


async def on_view_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Re-render a status view in place."""
    query = update.callback_query
    if query is None or query.data is None:
        return
    await guards.acknowledge(query)

    view = query.data.partition(":")[2]
    chunks, markup = await _content(context, view)
    if not chunks:
        # A button from a view that no longer exists. Leave the message as it
        # is rather than replacing it with an error.
        logger.warning("[refresh] unknown view %r", view)
        await guards.clear_keyboard(query)
        return

    if len(chunks) == 1:
        await guards.edit(query, context, chunks, reply_markup=markup)
        return

    # Editing can only replace the one message the button sits on. Sending
    # the whole view below keeps it in order instead of leaving earlier parts
    # stale above.
    await guards.clear_keyboard(query)
    await guards.reply(update, context, chunks, reply_markup=markup)


async def on_wallets_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Send the full wallet addresses below; the miner list stays as it is."""
    query = update.callback_query
    if query is None or query.data is None:
        return
    await guards.acknowledge(query)
    view = query.data.partition(":")[2]
    if view in status.MINER_VIEWS:
        await guards.reply(update, context, await status.wallets_content(context, view))
