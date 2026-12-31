"""The recurring auto-restart job for xmrig and xmrig-proxy.

Acts on the decisions from ``services/supervisor.py``. Opt-in via
``[Supervisor] Enabled``. Each restart runs under the shared maintenance lock,
so it cannot overlap an update or a /proc action, and its quiet window stops
the watcher reporting every rig DOWN while they reconnect to a restarted
proxy.

Skipped entirely while:

* an update, rollback or /proc action is running, or just finished;
* the CPU is at CRITICAL temperature — restarting the heat source is the last
  thing wanted there.
"""

from __future__ import annotations

import asyncio
import logging
import time

from telegram.ext import ContextTypes

from rigmon import constants
from rigmon.bot import (
    formatting,
    guards,
    historylog,
    incidents,
    jobs,
    maintenance,
    statestore,
)
from rigmon.bot.state import STATE_KEY
from rigmon.services import alerts, history, processes, supervisor

logger = logging.getLogger(__name__)

JOB_NAME = "supervisor"


async def tick(context: ContextTypes.DEFAULT_TYPE) -> None:
    """One supervision pass. Exceptions are contained so the job survives."""
    try:
        rig_state = context.bot_data.get(STATE_KEY)
        if rig_state is None:
            return
        settings = rig_state.settings
        config = settings.supervisor
        if not config.enabled:
            return

        window = maintenance.get(context.bot_data)
        if window.quiet():
            return

        alert_state = context.bot_data.get(statestore.ALERT_STATE_KEY)
        if alert_state is not None and alert_state.temp_level is alerts.TempLevel.CRITICAL:
            logger.info("[supervisor] CPU is critical; not restarting anything")
            return

        configured = [name for name in config.processes if name in settings.software]
        if not configured:
            return

        def collect() -> dict[str, bool]:
            found = processes.running_images([f"{name}.exe" for name in configured])
            return {name: found[f"{name}.exe"] for name in configured}

        running = await asyncio.to_thread(collect)
        state = statestore.supervisor_state(context.bot_data)
        before = state.to_dict()
        now = time.time()
        decisions = supervisor.evaluate(state, running, now, config)

        chat_id = settings.telegram_id
        for decision in decisions:
            if decision.kind == supervisor.RESTART:
                if not await _restart(context, settings, decision, chat_id):
                    state.refund(decision.name, now, config.missing_checks)
            elif decision.kind == supervisor.GAVE_UP:
                await incidents.raise_alert(
                    context,
                    chat_id,
                    f"process:{decision.name}",
                    f"{constants.RED_CIRCLE} <b>{formatting.esc(decision.name)}</b> keeps "
                    f"stopping. Restarted {decision.count} times in the last "
                    f"{config.window_secs // 60} minutes, so auto-restart has given up "
                    f"on it.\n\nCheck its console window or log, then start it from "
                    f"/proc. Auto-restart resumes once it is running again.",
                )
            elif decision.kind == supervisor.RECOVERED:
                await incidents.resolve(
                    context,
                    chat_id,
                    f"process:{decision.name}",
                    f"{constants.GREEN_CIRCLE} <b>{formatting.esc(decision.name)}</b> is "
                    f"running again. Auto-restart is back on for it.",
                )

        if state.to_dict() != before:
            statestore.save_state(context.bot_data)
    except Exception:
        logger.exception("[supervisor] tick failed; the job continues")


async def _restart(context, settings, decision: supervisor.Decision, chat_id: int) -> bool:
    """Try one restart. False if it was skipped, so the caller can refund it."""
    name = decision.name
    window = maintenance.get(context.bot_data)
    if window.busy:
        # An update or /proc action started while the process list was being
        # read. Leave it alone; the next eligible check tries again.
        logger.info("[supervisor] %s restart skipped: %s is running", name, window.label)
        return False

    executable = settings.software[name].executable
    async with window.hold(f"auto-restart of {name}", maintenance.quiet_secs_for(settings)):
        started = await asyncio.to_thread(processes.start_program, executable)

    prefix = history.PREFIX_RESTARTED if started else history.PREFIX_START_FAILED
    historylog.record(context.bot_data, f"{prefix}{name}")

    config = settings.supervisor
    budget = (
        f"restart {decision.count} of {config.max_restarts} allowed per "
        f"{config.window_secs // 60} min"
    )
    if started:
        logger.warning("[supervisor] restarted %s (%s)", name, budget)
        await guards.notify(
            context.bot,
            chat_id,
            f"{constants.ORANGE_CIRCLE} <b>{formatting.esc(name)}</b> had stopped and "
            f"was restarted automatically ({budget}).",
            silent=True,
        )
    else:
        logger.error("[supervisor] could not restart %s", name)
        await guards.notify(
            context.bot,
            chat_id,
            f"{constants.RED_CIRCLE} <b>{formatting.esc(name)}</b> had stopped and the "
            f"automatic restart failed ({budget}). See bot_log.log.",
        )
    # Attempted, successful or not: it counts against the crash-loop budget.
    return True


def schedule(application) -> None:
    """Register the recurring job, if enabled."""
    config = application.bot_data[STATE_KEY].settings.supervisor
    if not config.enabled:
        logger.info("Auto-restart supervisor is disabled in config")
        return
    application.job_queue.run_repeating(
        tick,
        interval=config.check_interval_secs,
        first=60,
        name=JOB_NAME,
        job_kwargs=jobs.job_kwargs(),
    )
    logger.info(
        "Supervisor job scheduled every %d seconds for %s",
        config.check_interval_secs,
        ", ".join(config.processes),
    )
