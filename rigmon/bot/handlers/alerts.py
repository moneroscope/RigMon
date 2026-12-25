"""The recurring alarm check, and the /alerts status command.

Wraps the pure state machines in ``services/alerts.py``. As with the watcher,
the whole body is inside a try/except so one bad tick cannot end monitoring for
the rest of the process lifetime.
"""

from __future__ import annotations

import asyncio
import logging

from telegram import Update
from telegram.ext import ContextTypes

from rigmon import constants
from rigmon.bot import formatting, guards, incidents, jobs, maintenance, statestore
from rigmon.bot.state import STATE_KEY, get_state
from rigmon.bot.statestore import ALERT_STATE_KEY, save_state
from rigmon.services import alerts, processes, proxy_api, sensors, temperature

logger = logging.getLogger(__name__)

JOB_NAME = "alerts"


async def tick(context: ContextTypes.DEFAULT_TYPE) -> None:
    """One alarm pass: read the CPU, probe the proxy, send anything raised."""
    try:
        rig_state = context.bot_data.get(STATE_KEY)
        if rig_state is None:
            return

        config = rig_state.settings.alerts
        if not config.enabled:
            return

        state: alerts.AlertState = context.bot_data.setdefault(
            ALERT_STATE_KEY, alerts.AlertState()
        )
        chat_id = rig_state.settings.telegram_id

        reading, summary = await asyncio.gather(
            asyncio.to_thread(temperature.read_all, rig_state.settings),
            proxy_api.fetch_summary(rig_state),
        )
        celsius = reading.cpu_celsius

        raised: list[alerts.Alert] = []
        raised += alerts.evaluate_temperature(state, celsius, config)
        raised += alerts.evaluate_vrm(state, reading.vrm_celsius, config)
        if maintenance.get(context.bot_data).quiet():
            # The proxy is restarting on purpose. Counting these failures
            # would page you about an outage you caused. If it does not come
            # back, counting resumes once the quiet window ends.
            logger.info("[alerts] maintenance window; proxy availability not evaluated")
        else:
            raised += alerts.evaluate_proxy(state, summary is not None, config)

        for alert in raised:
            await _announce(context, chat_id, alert)
            if alert.trigger_shutdown:
                await _critical_shutdown(context, chat_id)

        # The peak temperature changes on most ticks, so save unconditionally
        # rather than only when an alarm fires.
        save_state(context.bot_data)
    except Exception:
        logger.exception("[alerts] tick failed; the job continues")


async def _announce(context, chat_id: int, alert: alerts.Alert) -> None:
    """Problems ring; easing and recovery quietly update the same message."""
    if alert.phase == alerts.RESOLVED:
        await incidents.resolve(context, chat_id, alert.key, alert.text)
    elif alert.phase == alerts.EASED:
        await incidents.ease(context, chat_id, alert.key, alert.text)
    else:
        await incidents.raise_alert(context, chat_id, alert.key, alert.text)


async def _critical_shutdown(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> None:
    """Stop the heat source, then power off after a cancellable delay.

    xmrig goes first: it is what is producing the heat, and stopping it starts
    the CPU cooling during the 30 seconds before power-off instead of after.
    It is marked as stopped on purpose, so if you /cancel_power the supervisor
    does not put it straight back to work on a CPU that just hit critical.
    """
    logger.critical("Critical temperature reached; stopping xmrig and shutting down")

    statestore.supervisor_state(context.bot_data).hold("xmrig")
    statestore.save_state(context.bot_data)

    stopped = await asyncio.to_thread(processes.kill_xmrig)
    if not stopped:
        await guards.notify(
            context.bot,
            chat_id,
            f"{constants.ORANGE_CIRCLE} Could not stop xmrig. The shutdown goes ahead.",
        )

    scheduled = await asyncio.to_thread(
        processes.shutdown_computer, alerts.CRITICAL_SHUTDOWN_DELAY_SECS
    )
    if not scheduled:
        await guards.notify(
            context.bot,
            chat_id,
            f"{constants.RED_CIRCLE} <b>The shutdown command failed.</b> Is the bot "
            f"running elevated? The rig is still on"
            + (" with xmrig stopped." if stopped else " and xmrig is still running."),
        )


def schedule(application) -> None:
    """Register the recurring alarm job."""
    config = application.bot_data[STATE_KEY].settings.alerts
    if not config.enabled:
        logger.info("Alerts are disabled in config")
        return
    application.job_queue.run_repeating(
        tick,
        interval=config.check_interval_secs,
        first=30,
        name=JOB_NAME,
        job_kwargs=jobs.job_kwargs(),
    )
    logger.info("Alert job scheduled every %d seconds", config.check_interval_secs)


def alerts_body(settings, bot_data: dict) -> str:
    """Render the alarm status. Shared by /alerts and the /settings menu."""
    config = settings.alerts
    state: alerts.AlertState = bot_data.get(ALERT_STATE_KEY, alerts.AlertState())

    message = formatting.headline("Alerts")
    enabled = (
        f"Enabled {constants.GREEN_CIRCLE}"
        if config.enabled
        else f"Disabled {constants.RED_CIRCLE}"
    )
    message += formatting.field("Status", enabled)
    message += formatting.field("Check interval", f"{config.check_interval_secs}s")

    message += "\n\n<b><u>Temperature:</u></b>"
    message += formatting.field("Warn above", f"{config.temp_warn_c} {constants.CELSIUS}")
    message += formatting.field("Clear below", f"{config.temp_clear_c} {constants.CELSIUS}")
    message += formatting.field(
        "Critical above", f"{config.temp_critical_c} {constants.CELSIUS}"
    )
    message += formatting.field("Critical action", config.temp_critical_action)
    message += formatting.field("Current level", state.temp_level.value)
    if state.peak_temp_c is not None:
        message += formatting.field(
            "Peak since start", f"{state.peak_temp_c} {constants.CELSIUS}"
        )

    message += formatting.field("Sensor", sensors.chosen_sensor() or "auto")
    message += formatting.field("Library", sensors.library_name() or "not loaded")

    message += "\n\n<b><u>VRM:</u></b>"
    message += formatting.field("Warn above", f"{config.vrm_warn_c} {constants.CELSIUS}")
    message += formatting.field("Clear below", f"{config.vrm_clear_c} {constants.CELSIUS}")
    message += formatting.field(
        "Critical above", f"{config.vrm_critical_c} {constants.CELSIUS}"
    )
    message += formatting.field("Current level", state.vrm_level.value)
    if state.peak_vrm_c is not None:
        message += formatting.field(
            "Peak since start", f"{state.peak_vrm_c} {constants.CELSIUS}"
        )
    if settings.cpu_sensor_names:
        message += formatting.field(
            "Config override", ", ".join(settings.cpu_sensor_names)
        )

    message += "\n\n<b><u>Proxy:</u></b>"
    message += formatting.field("Alert after", f"{config.proxy_down_after_checks} failures")
    message += formatting.field("Consecutive failures", state.consecutive_proxy_failures)
    message += formatting.field(
        "Currently reported down", "yes" if state.proxy_reported_down else "no"
    )

    supervisor_config = getattr(settings, "supervisor", None)
    if supervisor_config is not None:
        message += "\n\n<b><u>Auto-restart:</u></b>"
        if not supervisor_config.enabled:
            message += formatting.field("Status", f"Disabled {constants.RED_CIRCLE}")
            message += "\n<i>Turn on with [Supervisor] Enabled = True in config.ini.</i>"
        else:
            supervisor = statestore.supervisor_state(bot_data)
            message += formatting.field("Status", f"Enabled {constants.GREEN_CIRCLE}")
            message += formatting.field("Watching", ", ".join(supervisor_config.processes))
            message += formatting.field(
                "Limit",
                f"{supervisor_config.max_restarts} restarts per "
                f"{supervisor_config.window_secs // 60} min",
            )
            if supervisor.held:
                message += formatting.field(
                    "Paused (stopped on purpose)", ", ".join(sorted(supervisor.held))
                )
            if supervisor.gave_up:
                message += formatting.field(
                    "Gave up on", ", ".join(sorted(supervisor.gave_up))
                )

    window = maintenance.get(bot_data)
    if window.busy:
        message += f"\n\n{constants.ORANGE_CIRCLE} Maintenance running: {formatting.esc(window.label)}"
    elif window.quiet():
        message += (
            f"\n\n{constants.ORANGE_CIRCLE} Monitoring quiet for another "
            f"{int(window.quiet_remaining())}s after maintenance."
        )
    return message


async def alerts_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/alerts — hidden shortcut; the menu route is /settings."""
    settings = get_state(context).settings
    message = alerts_body(settings, context.bot_data)
    message += "\n\n<i>Thresholds live in [Alerts] in config.ini.</i>"
    await guards.send(update, context, message)
