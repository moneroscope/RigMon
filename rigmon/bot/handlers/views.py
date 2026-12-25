"""The Refresh button under /miners, /a, /o and /health.

Refreshing re-renders the view into the same message, so the chat does not
fill up with copies. When the new content no longer fits in one message — a
long /miners list — it is sent below instead, and the old message loses its
button so only the newest copy can be refreshed.
"""

from __future__ import annotations

import logging

from telegram import Update
from telegram.ext import ContextTypes

from rigmon.bot import formatting, guards, keyboards
from rigmon.bot.handlers import diagnostics, status

logger = logging.getLogger(__name__)


async def _content(context: ContextTypes.DEFAULT_TYPE, view: str) -> list[str] | None:
    if view == diagnostics.HEALTH_VIEW:
        return formatting.split_message(await diagnostics.health_content(context))
    if view in status.MINER_VIEWS:
        return await status.miners_content(context, view)
    return None


async def on_view_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Re-render a status view in place."""
    query = update.callback_query
    if query is None or query.data is None:
        return
    await query.answer()

    parts = query.data.split(":")
    view = parts[1] if len(parts) > 1 else ""

    chunks = await _content(context, view)
    if not chunks:
        # A button from a view that no longer exists. Leave the message as it
        # is rather than replacing it with an error.
        logger.warning("[refresh] unknown view %r", view)
        await guards.clear_keyboard(query)
        return

    markup = keyboards.refresh_button(view)
    if len(chunks) == 1:
        await guards.edit(query, context, chunks, reply_markup=markup)
        return

    # Editing can only replace the one message the button sits on. Sending
    # the whole view below keeps it in order instead of leaving earlier parts
    # stale above.
    await guards.clear_keyboard(query)
    await guards.reply(update, context, chunks, reply_markup=markup)
