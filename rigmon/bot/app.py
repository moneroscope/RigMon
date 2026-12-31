"""Application assembly.

Handler registration only — no business logic. Note that authorisation is
applied in two layers: the gate handler in group -1 rejects anything from an
unknown user before any other handler sees it, and each handler additionally
carries a user filter. The old code filtered standalone commands but left the
ConversationHandler entry points and ``/cancel`` fallbacks open.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import time
from datetime import datetime

from telegram import BotCommand, Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    TypeHandler,
    filters,
)

from rigmon import constants, version
from rigmon.bot import clock, guards, jobs, keyboards
from rigmon.bot.handlers import admin, diagnostics, stats, status
from rigmon.bot.handlers import alerts as alert_handlers
from rigmon.bot.handlers import heartbeat as heartbeat_handlers
from rigmon.bot.handlers import history as history_handlers
from rigmon.bot.handlers import home as home_handlers
from rigmon.bot.handlers import intervals as interval_handlers
from rigmon.bot.handlers import live as live_handlers
from rigmon.bot.handlers import payouts as payout_handlers
from rigmon.bot.handlers import poolguard as poolguard_handlers
from rigmon.bot.handlers import poolwatch as poolwatch_handlers
from rigmon.bot.handlers import processes as proc_handlers
from rigmon.bot.handlers import reports as report_handlers
from rigmon.bot.handlers import settings as settings_handlers
from rigmon.bot.handlers import supervisor as supervisor_handlers
from rigmon.bot.handlers import updater as updater_handlers
from rigmon.bot.handlers import views as view_handlers
from rigmon.bot.handlers import watcher as watcher_handlers
from rigmon.bot.state import set_state
from rigmon.bot.statestore import restore_state, save_state
from rigmon.infra import aio, http
from rigmon.services import processes, proxy_api, sensors, temperature
from rigmon.settings import Settings

logger = logging.getLogger(__name__)

# (command, handler, menu description).
#
# These appear in Telegram's "/" menu, the ones you open most at the top.
# Everything else is a hidden shortcut: it still works, but does not clutter
# the list.
#
# The single-letter shortcuts are kept deliberately — they are fast to type on
# a phone, and each renders one section of the merged command it belongs to, so
# they cannot drift out of sync.
MENU_COMMANDS: list[tuple[str, object, str]] = [
    ("health", diagnostics.health_check, "Is everything OK"),
    ("miners", status.miners, "Online and offline miners"),
    ("rig", status.rig, "Hashrate, temperatures and node"),
    ("earnings", stats.earnings, "Balance and expected income"),
    ("forecast", stats.forecast, "Income over time, or time to an amount"),
    ("history", history_handlers.show, "Outages, hashrate and events"),
    ("live", live_handlers.live, "A pinned status that updates itself"),
    ("proc", proc_handlers.proc_menu, "Start, stop and restart programs"),
    ("watcher", watcher_handlers.watcher_menu, "Which miners to monitor"),
    ("updater", updater_handlers.updater_menu, "Update or roll back a program"),
    ("settings", settings_handlers.settings_menu, "API access, alerts, intervals, reports"),
    ("power", admin.power_menu, "Shut down or restart the rig"),
    ("debug", diagnostics.debug_menu, "Log, sensors, reset state"),
]

# Still registered, absent from the menu.
HIDDEN_COMMANDS: list[tuple[str, object, str]] = [
    ("start", home_handlers.start, ""),
    ("help", home_handlers.help_command, ""),
    # Home is reachable from /start, the quick keyboard and the Home button
    # under every screen.
    ("home", home_handlers.home, ""),
    ("keyboard", home_handlers.keyboard, ""),
    # Single-letter shortcuts into one section of a merged command.
    ("a", status.active_miners, ""),
    ("o", status.offline_miners, ""),
    ("n", status.node_info, ""),
    ("s", status.rig_summary, ""),
    # Superseded by a menu, kept so existing habits and docs keep working.
    ("api", admin.api_menu, ""),
    ("alerts", settings_handlers.alerts_shortcut, ""),
    ("interval", interval_handlers.interval, ""),
    ("log", diagnostics.show_log, ""),
    ("cancel_power", admin.cancel_power, ""),
    # Watch list editing needs a typed name, so it stays a command.
    ("watch", watcher_handlers.watch_add, ""),
    ("unwatch", watcher_handlers.watch_remove, ""),
]

COMMANDS: list[tuple[str, object, str]] = MENU_COMMANDS + HIDDEN_COMMANDS


def build(settings: Settings) -> Application:
    """Construct the application with all handlers registered."""
    application = ApplicationBuilder().token(settings.telegram_token).build()

    clock.use(twelve_hour=settings.twelve_hour)
    sensors.configure(
        settings.sensor_library_folder, auto_unblock=settings.auto_unblock_sensor_dlls
    )

    state = proxy_api.RigState(settings=settings, api_closed=True)
    set_state(application.bot_data, state)
    restore_state(application.bot_data)

    allowed = guards.allowed_filter(settings.telegram_id)

    # Group -1 runs before everything else and stops unauthorised updates.
    application.add_handler(TypeHandler(Update, guards.make_gate(settings.telegram_id)), group=-1)

    for name, callback, _ in COMMANDS:
        application.add_handler(CommandHandler(name, callback, filters=allowed))

    callbacks = [
        (keyboards.NS_API, admin.on_api_callback),
        (keyboards.NS_POWER, admin.on_power_callback),
        (keyboards.NS_UPDATER, updater_handlers.on_updater_callback),
        (keyboards.NS_WATCHER, watcher_handlers.on_watcher_callback),
        (keyboards.NS_PROC, proc_handlers.on_proc_callback),
        (keyboards.NS_ROLLBACK, updater_handlers.on_rollback_callback),
        (keyboards.NS_SETTINGS, settings_handlers.on_settings_callback),
        (keyboards.NS_DEBUG, diagnostics.on_debug_callback),
        (keyboards.NS_VIEW, view_handlers.on_view_callback),
        (keyboards.NS_WALLETS, view_handlers.on_wallets_callback),
        (keyboards.NS_LIVE, live_handlers.on_live_callback),
        (keyboards.NS_HOME, home_handlers.on_home_callback),
        (keyboards.NS_POOL, poolguard_handlers.on_pool_callback),
    ]
    for namespace, callback in callbacks:
        # These can take minutes: a clean monerod stop, a download. Run them in
        # the background so other commands, /cancel_power above all, still
        # answer. The maintenance lock keeps two from running at once.
        slow = namespace in {
            keyboards.NS_PROC, keyboards.NS_UPDATER, keyboards.NS_ROLLBACK, keyboards.NS_POWER,
        }
        application.add_handler(
            CallbackQueryHandler(callback, pattern=rf"^{namespace}:", block=not slow)
        )

    # Taps on the quick keyboard arrive as plain messages carrying the button
    # label. Matched exactly, and registered before the watcher's name
    # capture so a tap is never taken as a miner name.
    application.add_handler(
        MessageHandler(
            allowed & filters.Text(list(keyboards.quick_labels())),
            home_handlers.on_quick_button,
        )
    )

    # Captures the miner name typed after pressing Add in /watcher. Registered
    # last so it only sees messages no command handler claimed, and it no-ops
    # unless the flag in user_data is set.
    application.add_handler(
        MessageHandler(allowed & filters.TEXT & ~filters.COMMAND, watcher_handlers.on_name_message)
    )

    application.add_error_handler(guards.on_error)

    application.post_init = _post_init
    application.post_shutdown = _post_shutdown

    watcher_handlers.schedule(application)
    alert_handlers.schedule(application)
    supervisor_handlers.schedule(application)
    payout_handlers.schedule(application)
    live_handlers.schedule(application)
    heartbeat_handlers.schedule(application)
    poolguard_handlers.schedule(application)
    poolwatch_handlers.schedule(application)
    history_handlers.schedule(application)
    report_handlers.schedule(application)
    return application


async def _post_init(application: Application) -> None:
    """Resolve API state and greet the operator once polling is up."""
    # First, so a network blip during start-up is not logged as a traceback.
    aio.install_exception_filter()

    state = application.bot_data["rig_state"]
    settings: Settings = state.settings

    detected = await proxy_api.detect_api_closed(state)
    if detected is not None:
        state.api_closed = detected
        logger.info("xmrig-proxy API detected as %s", "closed" if detected else "open")
    else:
        logger.warning("Could not determine the API state; assuming closed")

    # The original code read the CPU temperature at startup because the
    # WinRing0 driver must be claimed before XMRig starts, or XMRig cannot
    # apply the MSR mod and hashrate drops. The handle is cached from here on
    # rather than reopened per reading.
    elevated = processes.is_elevated()
    if elevated is False:
        logger.warning(
            "Not running as administrator. CPU temperature will be unavailable "
            "and the power commands will fail. Use the elevated shortcut."
        )

    temps = await asyncio.to_thread(temperature.read_all, settings)
    reading = temps.cpu
    if reading is not None:
        logger.info("CPU temperature at startup: %s", reading)
        if temps.vrm is not None:
            logger.info("VRM temperature at startup: %s", temps.vrm)
    else:
        logger.warning(
            "CPU temperature unavailable from any source. Run /debug, or "
            "python -m rigmon.diagnose."
        )

    # Registers the "/" menu in Telegram automatically. The old config.py had
    # a comment block listing these for manual pasting into BotFather, which
    # drifted out of date the moment a command changed.
    try:
        await application.bot.set_my_commands(
            [BotCommand(name, description) for name, _, description in MENU_COMMANDS]
        )
        logger.info("Registered the Telegram command menu")
    except Exception:
        logger.exception("Could not register the command menu")

    # If XMRig already holds the WinRing0 driver, our sensor read cannot claim
    # it, XMRig's MSR mod was never applied, and the rig runs at a fraction of
    # its hashrate. The old code noted this requirement in a log line nobody
    # reads; it is worth an actual message.
    if settings.environment == "PROD":
        text = (
            f"{constants.GREEN_CIRCLE} RigMon v{version.__version__} up at "
            f"{clock.time_of(datetime.now())}"
        )
        if reading is not None:
            text += f"\nCPU: {reading.celsius}{constants.CELSIUS}"
        if temps.vrm is not None:
            text += f"\nVRM: {temps.vrm.celsius}{constants.CELSIUS}"
        if elevated is False:
            text += (
                f"\n\n{constants.RED_CIRCLE} <b>Not running as administrator.</b>\n"
                f"CPU temperature is unavailable and /power will fail. "
                f"Restart via the elevated shortcut."
            )
        application.job_queue.run_once(
            announce,
            0,
            data={"chat_id": settings.telegram_id, "text": text, "attempt": 1},
            name=STARTUP_JOB_NAME,
            job_kwargs=jobs.job_kwargs(),
        )


# The start-up message is how you find out the rig rebooted, and right after
# a boot is exactly when the network may not be up yet. It used to be one
# attempt; now it keeps trying for about ten minutes.
STARTUP_JOB_NAME = "startup-message"
STARTUP_RETRY_SECS = 30
STARTUP_MAX_ATTEMPTS = 20


async def announce(context) -> None:
    """Send the start-up message, rescheduling itself until it gets through."""
    data = context.job.data
    message = await guards.send_and_get(context.bot, data["chat_id"], data["text"])
    if message is not None:
        if data["attempt"] > 1:
            logger.info("Start-up message delivered on attempt %d", data["attempt"])
        return

    if data["attempt"] >= STARTUP_MAX_ATTEMPTS:
        logger.error(
            "Gave up on the start-up message after %d attempts", data["attempt"]
        )
        return

    data["attempt"] += 1
    logger.warning(
        "Start-up message not delivered; retrying in %ds (attempt %d of %d)",
        STARTUP_RETRY_SECS,
        data["attempt"],
        STARTUP_MAX_ATTEMPTS,
    )
    context.job_queue.run_once(
        announce,
        STARTUP_RETRY_SECS,
        data=data,
        name=STARTUP_JOB_NAME,
        job_kwargs=jobs.job_kwargs(),
    )


async def _post_shutdown(application: Application) -> None:
    """Persist state, then release the HTTP client and hardware handle."""
    save_state(application.bot_data)
    await http.aclose()
    await asyncio.to_thread(sensors.close)
    logger.info("Shutdown complete")


TELEGRAM_HOST = "api.telegram.org"
NETWORK_WAIT_FIRST_SECS = 5
NETWORK_WAIT_MAX_SECS = 60
NETWORK_LOG_EVERY = 10


def wait_for_network(
    host: str = TELEGRAM_HOST,
    *,
    resolve=socket.getaddrinfo,
    sleep=time.sleep,
) -> int:
    """Block until ``host`` resolves. Returns how many attempts failed first.

    Real failure: started at boot, or during an outage, the bot's first call
    to Telegram failed with "getaddrinfo failed", python-telegram-bot gave up,
    and RigMon exited with code 1 — then sat at "Press any key", so nothing
    restarted it. A bot without Telegram can do nothing useful, so it waits
    instead: every 5 seconds at first, backing off to once a minute, saying
    so on the console and in the log.
    """
    failures = 0
    delay = NETWORK_WAIT_FIRST_SECS
    while True:
        try:
            resolve(host, 443)
        except OSError as exc:
            failures += 1
            if failures == 1 or failures % NETWORK_LOG_EVERY == 0:
                logger.warning(
                    "Waiting for the network: cannot resolve %s (%s). Attempt %d; "
                    "retrying every %d s until it answers. Check the internet "
                    "connection, DNS, or the VPN if the rig uses one.",
                    host,
                    exc,
                    failures,
                    delay,
                )
            sleep(delay)
            delay = min(NETWORK_WAIT_MAX_SECS, delay * 2)
            continue
        if failures:
            logger.info("Network is up: %s resolves after %d failed attempts", host, failures)
        return failures


def run(settings: Settings) -> None:
    """Build and run the bot until interrupted."""
    wait_for_network()
    application = build(settings)
    logger.info(
        "Starting RigMon v%s (%s environment)", version.__version__, settings.environment
    )
    # bootstrap_retries=-1: if Telegram itself is briefly unreachable at start
    # (a 502, a timeout) after DNS is fine, keep retrying the start-up
    # handshake instead of exiting. An invalid token still stops it at once.
    application.run_polling(allowed_updates=Update.ALL_TYPES, bootstrap_retries=-1)
