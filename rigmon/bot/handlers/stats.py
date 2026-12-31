"""/earnings and /forecast.

/earnings and /forecast calculate from the same sources, so the income they
show always agrees.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from telegram import Update
from telegram.ext import ContextTypes

from rigmon.bot import formatting, guards, keyboards
from rigmon.bot.state import get_state
from rigmon.services import earnings as earnings_service
from rigmon.services import forecast as forecast_service
from rigmon.services import moneroocean, price, proxy_api

logger = logging.getLogger(__name__)


# Refreshable views in this module, by the name the Refresh button carries.
EARNINGS_VIEW = "earnings"
# Its button also carries the amount, as in "forecast:5.325".
FORECAST_VIEW = "forecast"


@dataclass(frozen=True)
class _Sources:
    """Everything /earnings and /forecast calculate from."""

    record: earnings_service.Earnings | None
    rate: forecast_service.Rate | None
    price_eur: float | None
    raw: dict | None
    # Averaging window of the proxy hashrate, such as "24-hour".
    window: str
    inputs: dict[str, str]


async def earnings_content(context: ContextTypes.DEFAULT_TYPE) -> list[str]:
    """Ready-to-send messages for /earnings."""
    state = get_state(context)
    settings = state.settings
    sources, miners = await asyncio.gather(
        _load(state), moneroocean.get_miner_hashrates(settings)
    )
    return formatting.earnings_messages(
        sources.record,
        sources.rate,
        sources.price_eur,
        basis=_basis(sources),
        missing={
            name: value.removeprefix("missing: ")
            for name, value in sources.inputs.items()
            if value.startswith("missing: ")
        },
        miners=miners,
        shares=moneroocean.shares(sources.raw),
    )


def _basis(sources: _Sources) -> str:
    """One line saying what the expected income is calculated from."""
    rate = sources.rate
    if rate is None:
        return ""
    if rate.source == forecast_service.SOURCE_REALISED:
        return "From what the pool has credited so far"
    speed = f"At {(rate.hashrate_hs or 0) / 1000:.2f} kH/s"
    if rate.source == forecast_service.SOURCE_PROXY:
        return f"{speed}, {sources.window} average"
    return f"{speed}, reported by the pool"


async def earnings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/earnings — balance, expected income and the miners at the pool."""
    await guards.reply(
        update,
        context,
        await earnings_content(context),
        reply_markup=keyboards.refresh_button(EARNINGS_VIEW),
    )


FORECAST_USAGE = (
    "Usage: <code>/forecast</code> for daily, weekly, monthly and yearly "
    "estimates, or <code>/forecast 5.325</code> for how long 5.325 XMR takes. "
    "A comma works too: <code>/forecast 5,325</code>."
)


async def forecast_content(context: ContextTypes.DEFAULT_TYPE, amount: float | None) -> str:
    """The /forecast message, with a target when there is an amount."""
    sources = await _load(get_state(context))
    goal = None
    if sources.rate is not None and amount is not None:
        record = sources.record
        goal = forecast_service.target(
            amount, sources.rate, record.total_xmr if record else None
        )
    return formatting.forecast_message(
        sources.rate,
        sources.price_eur,
        basis=_basis(sources),
        goal=goal,
        inputs=sources.inputs,
    )


async def forecast(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/forecast [amount] — expected income, and how long an amount takes."""
    amount = None
    view = FORECAST_VIEW
    if context.args:
        amount = forecast_service.parse_amount(" ".join(context.args))
        if amount is None:
            await guards.send(update, context, FORECAST_USAGE)
            return
        # Refresh keeps the amount.
        view += f":{amount:.12g}"
    await guards.reply(
        update,
        context,
        await forecast_content(context, amount),
        reply_markup=keyboards.refresh_button(view),
    )


async def _load(state) -> _Sources:
    """Fetch it all at once and work out the best available rate."""
    settings = state.settings
    summary, node, raw, network, eur = await asyncio.gather(
        proxy_api.fetch_summary(state),
        proxy_api.fetch_node_info(state),
        moneroocean.get_raw_stats(settings),
        moneroocean.get_network_stats(),
        price.get_monero_price_eur(),
    )

    record = earnings_service.compute(raw, eur)
    proxy_hs, window = _proxy_hashrate(summary)
    pool_hs = forecast_service.hashrate_from_pool(raw)
    node_difficulty = node.difficulty if node else None
    pool_difficulty = forecast_service.difficulty_from(network)
    # Your own node first; MoneroOcean's view of the network otherwise.
    difficulty = node_difficulty or pool_difficulty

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
    return _Sources(
        record=record,
        rate=rate,
        price_eur=eur,
        raw=raw,
        window=window,
        inputs=inputs,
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


def _proxy_hashrate(summary) -> tuple[float | None, str]:
    """The steadiest available proxy hashrate in H/s, and its window.

    The 24-hour average smooths out restarts; fall back to shorter windows
    only when the proxy has not been up long enough to report it.
    """
    if summary is None:
        return None, ""
    for khs, window in (
        (summary.hashrate_24h, "24-hour"),
        (summary.hashrate_10h, "10-hour"),
        (summary.hashrate_1h, "1-hour"),
        (summary.hashrate_10m, "10-minute"),
        (summary.hashrate_1m, "1-minute"),
    ):
        if khs and khs > 0:
            return khs * 1000, window
    return None, ""
