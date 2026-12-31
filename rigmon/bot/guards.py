"""Authorisation and safe message delivery.

The old code applied ``filters.User`` to standalone CommandHandlers but not to
the three ConversationHandler entry points or their ``/cancel`` fallbacks, so
any stranger who found the bot could run ``/api`` and learn whether the mining
API was currently exposed to the internet. Authorisation is enforced in two
places now: a gate handler in group -1 that drops unauthorised updates before
any other handler runs, and per-handler filters as a second layer.
"""

from __future__ import annotations

import asyncio
import logging
import warnings
from datetime import timedelta

from telegram import LinkPreviewOptions, Update
from telegram.error import (
    BadRequest,
    Conflict,
    Forbidden,
    InvalidToken,
    NetworkError,
    RetryAfter,
    TelegramError,
    TimedOut,
)
from telegram.ext import ApplicationHandlerStop, ContextTypes, filters

from rigmon.bot import formatting

logger = logging.getLogger(__name__)

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


def _check_parse_mode(parse_mode: str | None, where: str) -> None:
    """Warn if a call site asks for something other than the HTML we send."""
    if parse_mode is not None and parse_mode.upper() != "HTML":
        logger.warning(
            "[%s] parse_mode=%r ignored; all messages are sent as HTML",
            where,
            parse_mode,
        )


def _as_chunks(message) -> list[str]:
    """Normalise a message into ready-to-send chunks.

    Accepts a plain string, which gets split, or a sequence of strings that are
    already complete messages. The second form matters for content whose tags
    must close within each message — a <pre> block cannot span a split — and
    passing such a list where a string was expected previously stringified the
    list itself, so the chat showed ``['line\nline']``.
    """
    if message is None:
        return []
    if isinstance(message, (list, tuple)):
        return [str(part).strip() for part in message if str(part).strip()]
    return formatting.split_message(str(message).strip())

# Transient failures are worth retrying; everything else is not. Dropping a
# temperature alarm because Telegram happened to rate-limit us is the failure
# mode this exists to prevent.
MAX_SEND_ATTEMPTS = 3
NETWORK_RETRY_DELAY_SECS = 2.0
# Cap on how long we will honour a 429. Beyond this the alarm is stale anyway.
MAX_RETRY_AFTER_SECS = 60.0


def _retry_after_secs(exc: RetryAfter) -> float:
    """Read RetryAfter as seconds, whichever type PTB gives us.

    PTB 22.2 deprecated the numeric form; a future major version makes it a
    timedelta. Handling both means the upgrade does not silently break the one
    path that matters least often and hurts most when it fails.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        value = exc.retry_after
    if isinstance(value, timedelta):
        return value.total_seconds()
    try:
        return float(value)
    except (TypeError, ValueError):
        return NETWORK_RETRY_DELAY_SECS


async def _deliver(
    bot,
    chat_id: int,
    text: str,
    label: str,
    reply_markup=None,
    *,
    silent: bool = False,
    sent: list | None = None,
) -> bool:
    """Send one chunk, retrying transient errors. Returns False if it never sent.

    ``RetryAfter`` carries the exact wait Telegram wants; honour it rather than
    guessing. Network blips get a fixed short delay. Anything else — a bad
    parse, a blocked chat, a bad chat ID — will not improve with retries and is
    logged once.

    ``silent`` delivers without sound. The sent message is appended to
    ``sent`` for callers that need its id.
    """
    for attempt in range(1, MAX_SEND_ATTEMPTS + 1):
        try:
            message = await bot.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode="HTML",
                link_preview_options=NO_PREVIEW,
                reply_markup=reply_markup,
                disable_notification=silent,
            )
            if sent is not None:
                sent.append(message)
            return True
        except RetryAfter as exc:
            wait = min(_retry_after_secs(exc) + 0.5, MAX_RETRY_AFTER_SECS)
            if attempt == MAX_SEND_ATTEMPTS:
                logger.error("[%s] still rate-limited after %d attempts", label, attempt)
                return False
            logger.warning("[%s] rate-limited; waiting %.1fs", label, wait)
            await asyncio.sleep(wait)
        except (BadRequest, Forbidden, InvalidToken) as exc:
            # Permanent. Note this clause must precede NetworkError: in PTB,
            # BadRequest subclasses NetworkError, so catching the transient
            # case first would retry a message that can never parse.
            logger.error("[%s] delivery failed permanently: %s", label, exc)
            return False
        except (TimedOut, NetworkError) as exc:
            if attempt == MAX_SEND_ATTEMPTS:
                logger.error("[%s] network failure after %d attempts: %s", label, attempt, exc)
                return False
            logger.warning("[%s] network failure, retrying: %s", label, exc)
            await asyncio.sleep(NETWORK_RETRY_DELAY_SECS)
        except TelegramError as exc:
            logger.error("[%s] delivery failed: %s", label, exc)
            return False
    return False


def allowed_filter(telegram_id: int) -> filters.BaseFilter:
    """Filter matching only the configured operator."""
    return filters.User(user_id=telegram_id)


def make_gate(telegram_id: int):
    """Build a handler for group -1 that stops unauthorised updates.

    Registered as a TypeHandler so it sees every update type, including
    callback queries from inline keyboards.
    """

    async def gate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = update.effective_user
        if user is not None and user.id == telegram_id:
            return
        if user is not None and user.id == getattr(context.bot, "id", None):
            # Telegram's "pinned a message" notice, when /live pins its message.
            raise ApplicationHandlerStop
        logger.warning(
            "Rejected update from user_id=%s username=%s",
            getattr(user, "id", "unknown"),
            getattr(user, "username", "unknown"),
        )
        raise ApplicationHandlerStop

    return gate


async def send(update: Update, context: ContextTypes.DEFAULT_TYPE, message: str) -> None:
    """Send a message, splitting it safely and never recursing on failure.

    The old ``send_msg`` called itself from its own except block, so a
    persistent failure — a blocked chat, a rate limit, malformed HTML —
    recursed until RecursionError.
    """
    chunks = _as_chunks(message)
    if not chunks:
        logger.warning("[send] empty message suppressed")
        return

    chat = update.effective_chat
    if chat is None:
        logger.warning("[send] no chat on update")
        return

    for chunk in chunks:
        if not await _deliver(context.bot, chat.id, chunk, "send"):
            return


async def reply(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    message: str,
    reply_markup=None,
    parse_mode: str | None = None,
) -> None:
    """Reply to a command, splitting if needed and keeping the keyboard.

    Menu handlers used ``update.message.reply_html`` directly, which does not
    split. Anything variable-length — a sensor list, a process list — would
    exceed 4096 and fail with Message_too_long.

    The keyboard is attached to the last chunk so it appears below the whole
    message rather than in the middle of it.

    ``parse_mode`` is accepted and ignored: everything here is sent as HTML.
    It exists so a call site carrying the argument over from
    ``reply_html``/``edit_message_text`` cannot raise TypeError at runtime.
    """
    _check_parse_mode(parse_mode, "reply")
    chat = update.effective_chat
    if chat is None:
        return

    chunks = _as_chunks(message)
    if not chunks:
        return

    for index, chunk in enumerate(chunks):
        is_last = index == len(chunks) - 1
        delivered = await _deliver(
            context.bot,
            chat.id,
            chunk,
            "reply",
            reply_markup=reply_markup if is_last else None,
        )
        if not delivered:
            # Stop, as send() does. Carrying on would deliver a message with
            # a missing middle, and the keyboard under a partial view.
            return


async def edit(
    query,
    context: ContextTypes.DEFAULT_TYPE,
    message: str,
    reply_markup=None,
    parse_mode: str | None = None,
) -> None:
    """Update a menu message, spilling into new messages when too long.

    A message can only be edited in place, so oversized content cannot be
    handled by editing alone: the first chunk replaces the menu message and the
    rest are sent as follow-ups, with the keyboard on the last.

    ``parse_mode`` is accepted and ignored; see :func:`reply`.
    """
    _check_parse_mode(parse_mode, "edit")
    chunks = _as_chunks(message)
    if not chunks:
        return

    single = len(chunks) == 1
    try:
        await query.edit_message_text(
            chunks[0],
            parse_mode="HTML",
            link_preview_options=NO_PREVIEW,
            reply_markup=reply_markup if single else None,
        )
    except BadRequest as exc:
        # "Message is not modified" is harmless and common when a refresh
        # produces identical text.
        if "not modified" not in str(exc).lower():
            logger.error("[edit] %s", exc)
            return
    except TelegramError as exc:
        logger.error("[edit] %s", exc)
        return

    if single:
        return

    chat_id = query.message.chat_id if query.message else None
    if chat_id is None:
        return
    for index, chunk in enumerate(chunks[1:], start=1):
        is_last = index == len(chunks) - 1
        await _deliver(
            context.bot,
            chat_id,
            chunk,
            "edit-overflow",
            reply_markup=reply_markup if is_last else None,
        )


# --- Messages the bot keeps editing (the pinned live status) ---------------

EDIT_OK = "ok"
EDIT_UNCHANGED = "unchanged"
EDIT_GONE = "gone"
EDIT_FAILED = "failed"


async def send_and_get(bot, chat_id: int, text: str, reply_markup=None):
    """Send one message and return it, so its id can be kept. None on failure.

    One retry on a network blip or rate limit. The caller is an interactive
    command, so a long retry loop would only delay telling the operator.
    """
    for attempt in (1, 2):
        try:
            return await bot.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode="HTML",
                link_preview_options=NO_PREVIEW,
                reply_markup=reply_markup,
            )
        except RetryAfter as exc:
            if attempt == 2:
                logger.error("[send_and_get] rate-limited: %s", exc)
                return None
            await asyncio.sleep(min(_retry_after_secs(exc) + 0.5, MAX_RETRY_AFTER_SECS))
        except (BadRequest, Forbidden, InvalidToken) as exc:
            logger.error("[send_and_get] %s", exc)
            return None
        except (TimedOut, NetworkError) as exc:
            if attempt == 2:
                logger.error("[send_and_get] network failure: %s", exc)
                return None
            await asyncio.sleep(NETWORK_RETRY_DELAY_SECS)
        except TelegramError as exc:
            logger.error("[send_and_get] %s", exc)
            return None
    return None


async def edit_by_id(
    bot, chat_id: int, message_id: int, text: str, reply_markup=None
) -> str:
    """Edit a message the bot sent earlier, by id.

    Returns one of EDIT_OK, EDIT_UNCHANGED, EDIT_GONE (deleted, or too old to
    edit, so stop trying) or EDIT_FAILED (try again next time). No retries:
    the callers run on a timer and will simply try again.
    """
    try:
        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            parse_mode="HTML",
            link_preview_options=NO_PREVIEW,
            reply_markup=reply_markup,
        )
        return EDIT_OK
    except BadRequest as exc:
        reason = str(exc).lower()
        if "not modified" in reason:
            return EDIT_UNCHANGED
        if "not found" in reason or "can't be edited" in reason:
            return EDIT_GONE
        logger.error("[edit_by_id] %s", exc)
        return EDIT_FAILED
    except Forbidden as exc:
        logger.error("[edit_by_id] %s", exc)
        return EDIT_GONE
    except TelegramError as exc:
        logger.warning("[edit_by_id] %s", exc)
        return EDIT_FAILED


async def pin(bot, chat_id: int, message_id: int) -> bool:
    """Pin a message silently. False if Telegram refused."""
    try:
        await bot.pin_chat_message(
            chat_id=chat_id, message_id=message_id, disable_notification=True
        )
        return True
    except TelegramError as exc:
        logger.warning("[pin] %s", exc)
        return False


async def unpin(bot, chat_id: int, message_id: int) -> None:
    """Unpin a message; already unpinned or deleted is fine."""
    try:
        await bot.unpin_chat_message(chat_id=chat_id, message_id=message_id)
    except TelegramError as exc:
        logger.info("[unpin] %s", exc)


async def acknowledge(query) -> bool:
    """Stop the spinner on a pressed button. False if that did not work.

    Telegram holds button presses while the bot is offline and delivers them
    all at once afterwards, minutes late. It then refuses the acknowledgement
    with "query is too old", which used to crash the handler. A network
    failure counts as well: how old the press is cannot be told then.

    Handlers that only show something can ignore the result. Those that change
    something must not act on False; see :func:`reject_late_press`.
    """
    try:
        await query.answer()
        return True
    except TelegramError as exc:
        logger.warning("[acknowledge] button press not confirmed: %s", exc)
        return False


async def reject_late_press(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Say that a press was ignored, so nobody waits for it to take effect."""
    await send(
        update,
        context,
        "That button press reached me late because of a connection problem, so "
        "I did nothing. Press it again if you still want it.",
    )


async def clear_keyboard(query) -> None:
    """Remove the inline keyboard from the message a button was pressed on.

    Used when a refreshed view no longer fits in one message and is sent
    again below: the old copy loses its button, so only the newest one can be
    refreshed.
    """
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            logger.warning("[clear_keyboard] %s", exc)
    except TelegramError as exc:
        logger.warning("[clear_keyboard] %s", exc)


async def notify(
    bot, chat_id: int, message: str, *, silent: bool = False, reply_markup=None
) -> int | None:
    """Send an unsolicited message. Returns the id of the last part, or None.

    ``silent`` is for good news and routine events: the message arrives
    without a sound, so that a sound always means something needs you.
    """
    sent: list = []
    chunks = _as_chunks(message)
    for index, chunk in enumerate(chunks):
        markup = reply_markup if index == len(chunks) - 1 else None
        if not await _deliver(
            bot, chat_id, chunk, "notify", reply_markup=markup, silent=silent, sent=sent
        ):
            return None
    return getattr(sent[-1], "message_id", None) if sent else None


# Conditions that persist and are retried automatically by PTB's polling loop.
# Each retry reaches the error handler, so logging a traceback per occurrence
# buries everything else in the file. These are counted and summarised instead.
_conflict_count = 0
_network_count = 0
CONFLICT_LOG_EVERY = 60
NETWORK_LOG_EVERY = 30


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Application-wide error handler.

    Without this, an unhandled exception in a handler vanishes into PTB's own
    logger and the operator sees nothing at all.
    """
    global _conflict_count, _network_count

    if isinstance(context.error, (TimedOut, NetworkError)) and not isinstance(
        context.error, BadRequest
    ):
        # Polling failures. PTB retries on its own, so these usually resolve
        # without intervention; the job here is to say what happened without
        # flooding the log. DNS is called out separately because it points at
        # the machine rather than at Telegram.
        _network_count += 1
        text = str(context.error)
        is_dns = "getaddrinfo" in text or "Name or service not known" in text
        if _network_count == 1 or _network_count % NETWORK_LOG_EVERY == 0:
            if is_dns:
                logger.error(
                    "Cannot resolve api.telegram.org (occurrence %d). This is DNS "
                    "on this machine, not Telegram. Check the network connection "
                    "and, if the rig reaches the internet through a VPN, whether "
                    "that tunnel is up. Polling retries automatically.",
                    _network_count,
                )
            else:
                logger.error(
                    "Network error talking to Telegram (occurrence %d): %s. "
                    "Polling retries automatically.",
                    _network_count,
                    text,
                )
        return

    if _network_count:
        logger.info("Telegram reachable again after %d network errors", _network_count)
        _network_count = 0

    if isinstance(context.error, Conflict):
        _conflict_count += 1
        if _conflict_count == 1 or _conflict_count % CONFLICT_LOG_EVERY == 0:
            logger.error(
                "Another bot instance is polling this token (occurrence %d). "
                "Telegram allows only one. Commands will be answered by "
                "whichever instance wins each poll, so this one may appear "
                "dead. Stop the other process, or give it a different token. "
                "Check for an old main.py, a startup shortcut, or a scheduled "
                "task.",
                _conflict_count,
            )
        # Do not attempt a chat message: the send would race the other instance
        # and add noise to a chat that is already behaving oddly.
        return

    logger.error("Unhandled exception while processing an update", exc_info=context.error)
    if isinstance(update, Update) and update.effective_chat is not None:
        try:
            await context.bot.send_message(
                chat_id=update.effective_chat.id,
                text="An internal error occurred. Check bot_log.log for details.",
            )
        except TelegramError:
            pass
