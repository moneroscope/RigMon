"""/earnings — payouts and pool statistics, with /stats as a shortcut.

Previously two commands hitting the same MoneroOcean endpoints separately.
One fetch now serves both views.
"""

from __future__ import annotations

import asyncio
import logging

from telegram import Update
from telegram.ext import ContextTypes

from rigmon.bot import formatting, guards
from rigmon.bot.state import get_state
from rigmon.services import earnings as earnings_service
from rigmon.services import forecast as forecast_service
from rigmon.services import moneroocean, price, proxy_api

logger = logging.getLogger(__name__)


async def _render(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    show_money: bool,
    show_pool: bool,
) -> None:
    settings = get_state(context).settings

    raw, overall, per_miner, eur = await asyncio.gather(
        moneroocean.get_raw_stats(settings),
        moneroocean.get_overall_stats(settings),
        moneroocean.get_per_miner_stats(settings),
        price.get_monero_price_eur(),
    )
    record = earnings_service.compute(raw, eur)

    message = formatting.earnings_view(
        record, overall, per_miner, show_money=show_money, show_pool=show_pool
    )
    if show_pool and not settings.moneroocean_miners:
        message += (
            "\n\n<i>No per-miner names configured. "
            "Add them under [MoneroOcean] Miners in config.ini.</i>"
        )
    await guards.send(update, context, message)


async def earnings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/earnings — payouts, income estimates and pool statistics."""
    await _render(update, context, show_money=True, show_pool=True)


async def pool_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/stats — shortcut to the pool statistics section only."""
    await _render(update, context, show_money=False, show_pool=True)


FORECAST_USAGE = (
    "Usage: <code>/forecast</code> for daily, weekly, monthly and yearly "
    "estimates, or <code>/forecast 5.325</code> for how long 5.325 XMR takes. "
    "A comma works too: <code>/forecast 5,325</code>."
)


async def forecast(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/forecast [amount] — expected earnings, and the date an amount is reached."""
    goal_amount = None
    if context.args:
        goal_amount = forecast_service.parse_amount(" ".join(context.args))
        if goal_amount is None:
            await guards.send(update, context, FORECAST_USAGE)
            return

    state = get_state(context)
    settings = state.settings
    summary, node, raw, network, eur = await asyncio.gather(
        proxy_api.fetch_summary(state),
        proxy_api.fetch_node_info(state),
        moneroocean.get_raw_stats(settings),
        moneroocean.get_network_stats(),
        price.get_monero_price_eur(),
    )

    record = earnings_service.compute(raw, eur)
    proxy_hs = _proxy_hashrate_hs(summary)
    pool_hs = forecast_service.hashrate_from_pool(raw)
    node_difficulty = node.difficulty if node else None
    pool_difficulty = forecast_service.difficulty_from(network)
    # Your own node first; MoneroOcean's view of the network otherwise.
    difficulty = node_difficulty or pool_difficulty
    difficulty_source = (
        "your node" if node_difficulty else "MoneroOcean" if pool_difficulty else ""
    )

    rate = forecast_service.choose_rate(
        proxy_hashrate_hs=proxy_hs,
        pool_hashrate_hs=pool_hs,
        difficulty=difficulty,
        realised_daily_xmr=record.daily_xmr if record else None,
    )

    inputs = _describe_inputs(
        summary=summary,
        proxy_hs=proxy_hs,
        node=node,
        node_difficulty=node_difficulty,
        pool_difficulty=pool_difficulty,
        raw=raw,
        pool_hs=pool_hs,
        record=record,
    )
    logger.info(
        "[forecast] %s; rate: %s",
        "; ".join(f"{name}: {value}" for name, value in inputs.items()),
        f"{rate.daily_xmr:.6f} XMR/day from {rate.source}" if rate else "none",
    )

    goal = None
    if rate is not None and goal_amount is not None:
        goal = forecast_service.target(
            goal_amount, rate, record.total_xmr if record else None
        )

    await guards.send(
        update,
        context,
        formatting.forecast_message(
            rate,
            eur,
            goal=goal,
            unpaid_xmr=record.due_xmr if record else None,
            difficulty_source=difficulty_source,
            inputs=inputs,
        ),
    )


def _describe_inputs(
    *, summary, proxy_hs, node, node_difficulty, pool_difficulty, raw, pool_hs, record
) -> dict[str, str]:
    """What /forecast found and did not find, in words.

    Shown when no rate can be worked out, and logged every time, so "no rate"
    always comes with the reason.
    """
    if proxy_hs:
        proxy = f"{proxy_hs / 1000:.2f} kH/s"
    elif summary is None:
        proxy = "missing: xmrig-proxy did not answer"
    else:
        proxy = "missing: the proxy reports 0 kH/s"

    if node_difficulty:
        from_node = f"{node_difficulty:,}"
    elif node is None:
        from_node = "missing: monerod did not answer"
    else:
        from_node = "missing: monerod answered without a difficulty"

    from_pool = f"{pool_difficulty:,}" if pool_difficulty else "missing: MoneroOcean did not answer"

    if pool_hs:
        pool = f"{pool_hs / 1000:.2f} kH/s"
    elif raw is None:
        pool = "missing: MoneroOcean did not answer for your wallet"
    else:
        pool = "missing: the pool reports no hashrate for your wallet"

    history = "available" if record is not None and record.daily_xmr else "none"

    return {
        "Proxy hashrate": proxy,
        "Difficulty from your node": from_node,
        "Difficulty from MoneroOcean": from_pool,
        "Pool hashrate": pool,
        "Pool earnings history": history,
    }


def _proxy_hashrate_hs(summary) -> float | None:
    """The steadiest available proxy hashrate, in H/s.

    The 24-hour average smooths out restarts; fall back to shorter windows
    only when the proxy has not been up long enough to report it.
    """
    if summary is None:
        return None
    for khs in (
        summary.hashrate_24h,
        summary.hashrate_10h,
        summary.hashrate_1h,
        summary.hashrate_10m,
        summary.hashrate_1m,
    ):
        if khs and khs > 0:
            return khs * 1000
    return None
