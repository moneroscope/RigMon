"""Building Telegram HTML messages.

Two security-relevant details:

* Every dynamic value goes through :func:`esc`. Fields like ``rig_id``,
  ``user`` and ``agent`` are supplied by whoever connects to the proxy. The old
  code interpolated them raw into ``parse_mode="html"``; a miner named ``<b``
  produced a 400 from Telegram, which then hit the recursive error path in
  ``send_msg`` and could take the handler down.
* :func:`split_message` breaks on line boundaries. The old code sliced the raw
  string every 4096 characters, cutting through tags and multi-byte characters
  and producing the same 400.

Symbols in :mod:`rigmon.constants` are literal Unicode, never HTML numeric
entities. :func:`esc` would turn the leading ``&`` of an entity into ``&amp;``,
and inline keyboard labels are plain text where Telegram does not parse
entities at all.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from html import escape

from rigmon import constants
from rigmon.bot import clock
from rigmon.domain.models import Miner, NodeInfo, RigSummary, WorkerStats
from rigmon.services import history
from rigmon.settings import WEEKDAYS as WEEKDAY_NAMES


def esc(value: object) -> str:
    """HTML-escape any value for safe inclusion in a message."""
    return escape(str(value), quote=False)


def title(text: str) -> str:
    """The first line of a menu, and of every section."""
    return f"<b>{esc(text)}</b>"


def field(label: str, value: object) -> str:
    return f"\n<b>{esc(label)}:</b> {esc(value)}"


def updated_line(moment: datetime | None = None) -> str:
    """'Updated 2:20:05 PM' in the rig's local time.

    Shown under refreshable views. It tells you how fresh the numbers are, and
    it guarantees a refresh always changes the text: Telegram rejects an edit
    that changes nothing.
    """
    moment = moment or datetime.now()
    return f"<i>Updated {clock.time_of(moment, seconds=True)}</i>"


# Opening tags of every HTML element Telegram turns into a formatting entity.
_ENTITY_TAG = re.compile(
    r"<(?:b|strong|i|em|u|ins|s|strike|del|a|code|pre|tg-spoiler|tg-emoji|span|blockquote)[\s>]",
    re.IGNORECASE,
)


def entity_count(html: str) -> int:
    """How many formatting entities Telegram will see in this HTML."""
    return len(_ENTITY_TAG.findall(html))


def split_message(
    text: str,
    limit: int = constants.SAFE_MESSAGE_CHARS,
    max_entities: int = constants.SAFE_MESSAGE_ENTITIES,
) -> list[str]:
    """Split on line boundaries so tags stay intact and formatting survives.

    Two budgets per chunk: characters, and formatting entities. Telegram
    renders only the first 100 entities of a message and shows the rest as
    plain text, so a long but short-enough message still came out half
    unformatted.

    A single line longer than the limit is hard-split as a last resort; that
    cannot happen with the formatters in this module.
    """
    if not text:
        return []
    if len(text) <= limit and entity_count(text) <= max_entities:
        return [text]

    chunks: list[str] = []
    current = ""
    current_entities = 0
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current, current_entities = "", 0
            chunks.append(line[:limit])
            line = line[limit:]
        line_entities = entity_count(line)
        if current and (
            len(current) + len(line) + 1 > limit
            or current_entities + line_entities > max_entities
        ):
            chunks.append(current)
            current, current_entities = line, line_entities
        else:
            current = f"{current}\n{line}" if current else line
            current_entities += line_entities
    if current:
        chunks.append(current)
    # A split at a blank line leaves leading or trailing newlines behind.
    return [chunk.strip("\n") for chunk in chunks if chunk.strip()]


@dataclass(frozen=True, slots=True)
class Block:
    """A unit of a message that must never be split across two messages.

    ``section`` names what the block belongs to, so a message that starts
    mid-section can say so. ``opens_section`` marks the block carrying the
    section title, which needs no such label.
    """

    text: str
    section: str = ""
    opens_section: bool = False


def pack_blocks(
    blocks: list[Block],
    *,
    limit: int = constants.SAFE_MESSAGE_CHARS,
    max_entities: int = constants.SAFE_MESSAGE_ENTITIES,
    separator: str = "\n\n",
) -> list[str]:
    """Group whole blocks into as few messages as both budgets allow.

    Line-based splitting cut a miner in half — its shares landed at the top of
    the next message, under nothing. Here a miner is one block and always
    arrives whole. A message that begins partway through a section starts with
    "<section> (continued)".

    A block too large for a message on its own (it cannot happen with the
    formatters here) falls back to :func:`split_message`.
    """
    chunks: list[str] = []
    parts: list[str] = []
    size = 0
    entities = 0

    def flush() -> None:
        nonlocal parts, size, entities
        if parts:
            chunks.append(separator.join(parts))
        parts, size, entities = [], 0, 0

    for block in blocks:
        text = block.text.strip("\n")
        if not text:
            continue
        cost = entity_count(text)
        if parts and (
            size + len(separator) + len(text) > limit or entities + cost > max_entities
        ):
            flush()

        if not parts and chunks and block.section and not block.opens_section:
            text = f"<i>{esc(block.section)} (continued)</i>\n{text}"
            cost += 1

        if not parts and (len(text) > limit or cost > max_entities):
            chunks.extend(split_message(text, limit, max_entities))
            continue

        size += len(text) + (len(separator) if parts else 0)
        entities += cost
        parts.append(text)

    flush()
    return chunks


# --- Numbers ---------------------------------------------------------------

def split_preformatted(
    body: str, header: str = "", limit: int = constants.SAFE_MESSAGE_CHARS
) -> list[str]:
    """Split text and wrap each chunk in its own <pre> block.

    Wrapping first and splitting afterwards leaves an unclosed <pre> in one
    chunk and an orphan </pre> in the next, and Telegram rejects both with
    "can't parse entities". The tag has to be applied per chunk.
    """
    escaped = esc(body)
    room = limit - len(header) - len("<pre></pre>") - 8
    chunks = split_message(escaped, limit=max(256, room))
    if not chunks:
        return []

    messages = [f"<pre>{chunk}</pre>" for chunk in chunks]
    if header:
        messages[0] = f"{header}\n{messages[0]}"
    return messages


def short_duration(seconds: float) -> str:
    """A compact span with its two largest units: '45 s', '12 min', '2 h 5 min',
    '3 d 4 h'. Easier to read at a glance than '2 hours, 5 minutes, 13 seconds'.
    """
    total = max(0, int(seconds))
    if total < 60:
        return f"{total} s"
    days, remainder = divmod(total, 86_400)
    hours, remainder = divmod(remainder, 3600)
    minutes = remainder // 60
    if days:
        return f"{days} d {hours} h" if hours else f"{days} d"
    if hours:
        return f"{hours} h {minutes} min" if minutes else f"{hours} h"
    return f"{minutes} min"


def ago(seconds: float | None) -> str:
    """'just now', '12 min ago', '2 h 5 min ago', '3 d 4 h ago'."""
    if seconds is None:
        return "never"
    if seconds < 60:
        return "just now"
    return f"{short_duration(seconds)} ago"


def _epoch_secs(timestamp: int | None) -> float | None:
    """A Unix timestamp in seconds, from seconds or milliseconds."""
    if not timestamp:
        return None
    value = int(timestamp)
    return value / 1000 if value > 10**11 else float(value)


def last_seen(timestamp: int | None, now: float | None = None) -> str:
    """How long ago a worker last submitted a share.

    xmrig-proxy reports this in milliseconds since the epoch.
    """
    import time

    seconds = _epoch_secs(timestamp)
    if seconds is None:
        return "never"
    elapsed = (time.time() if now is None else now) - seconds
    return ago(max(0.0, elapsed))


def verdict(dot: str, text: str) -> str:
    """The first line of every status screen: a dot and one sentence.

    Read it and you know whether the rest needs reading.
    """
    return f"{dot} <b>{esc(text)}</b>"


def fleet_counts(up: int, down: int, hashrate: float = 0.0) -> str:
    """'3 online · 1 offline · 18.40 kH/s'. Zeros are left out."""
    text = f"{up} online" if up else "Nothing is mining"
    if down:
        text += f" · {down} offline"
    if up and hashrate > 0:
        text += f" · {hashrate:.2f} kH/s"
    return text


def fleet_verdict(workers: list[WorkerStats] | None, now: float | None = None) -> str:
    """'🟢 5 online · 18.40 kH/s', '🟠 4 online · 1 offline', or red.

    A rig counts as offline only if it mined in the last 24 hours; see
    :func:`recently_down`.
    """
    if workers is None:
        return verdict(constants.RED_CIRCLE, PROXY_DOWN)
    up = [worker for worker in workers if worker.is_online]
    down = recently_down(workers, now)
    text = fleet_counts(len(up), len(down), sum(worker.hashrate_10m for worker in up))
    if not up:
        return verdict(constants.RED_CIRCLE, text)
    return verdict(constants.ORANGE_CIRCLE if down else constants.GREEN_CIRCLE, text)


# Names listed on the Offline line before the rest become "+2 more".
MAX_OFFLINE_NAMES = 3


def watched_verdict(up: int, offline: list[str], hashrate: float) -> str:
    """'🟢 Online: 3 · 15.00 kH/s' and, if any are off, '🔴 Offline: 1 · rig-d'.

    For the monitored miners only. A line whose count is zero is left out.
    """
    lines = []
    if up:
        text = f"Online: {up}"
        if hashrate > 0:
            text += f" · {hashrate:.2f} kH/s"
        lines.append(verdict(constants.GREEN_CIRCLE, text))
    if offline:
        names = ", ".join(short_wallet(name) for name in offline[:MAX_OFFLINE_NAMES])
        if len(offline) > MAX_OFFLINE_NAMES:
            names += f" +{len(offline) - MAX_OFFLINE_NAMES} more"
        lines.append(verdict(constants.RED_CIRCLE, f"Offline: {len(offline)} · {names}"))
    return "\n".join(lines)


def bytes_to_gib(value: int) -> float:
    return round(value / (1024**3), 2)


def temperature_badge(
    celsius: float | None,
    good_max: float = constants.CPU_TEMP_GOOD_MAX,
    warn_max: float = constants.CPU_TEMP_WARN_MAX,
) -> str:
    """Colour-code a temperature.

    Thresholds are parameters so CPU and VRM share one implementation and one
    colour scheme, while using the bands appropriate to each.
    """
    if celsius is None:
        return f"N/A {constants.RED_CIRCLE}"
    if celsius <= good_max:
        circle = constants.GREEN_CIRCLE
    elif celsius <= warn_max:
        circle = constants.ORANGE_CIRCLE
    else:
        circle = constants.RED_CIRCLE
    return f"{celsius} {constants.CELSIUS} {circle}"


def vrm_badge(celsius: float | None) -> str:
    """Colour-code a VRM temperature, using VRM bands."""
    return temperature_badge(
        celsius, constants.VRM_TEMP_GOOD_MAX, constants.VRM_TEMP_WARN_MAX
    )


# --- Message bodies ---------------------------------------------------------


def help_text(version: str) -> str:
    """Body of /help.

    Mirrors the Telegram menu, with the shortcuts listed separately so the
    main list stays readable.
    """
    return (
        f"{title('RigMon')}\n"
        "\n<b>/health</b> — is everything OK"
        "\n<b>/miners</b> — online and offline miners"
        "\n<b>/rig</b> — hashrate, temperatures and node"
        "\n<b>/earnings</b> — balance and expected income"
        "\n<b>/forecast</b> — income over time · <code>/forecast 5.325</code> how "
        "long 5.325 XMR takes"
        "\n<b>/history</b> — outages, hashrate and events · <code>/history 30</code> a "
        "whole month"
        "\n<b>/live</b> — a pinned status that updates itself · <code>/live off</code>"
        "\n<b>/proc</b> — start, stop and restart programs"
        "\n<b>/watcher</b> — which miners to monitor"
        "\n<b>/updater</b> — update or roll back a program"
        "\n<b>/settings</b> — API access, alerts, check intervals, reports"
        "\n<b>/power</b> — shut down or restart the rig"
        "\n<b>/debug</b> — log, sensors, reset state"
        "\n\n<b>Shortcuts</b> (not in the menu)"
        "\n<code>/n</code> node · <code>/s</code> rig · <code>/a</code> online · "
        "<code>/o</code> offline"
        "\n<code>/home</code> every screen as buttons · <code>/keyboard</code> quick "
        "buttons on, <code>/keyboard off</code> to hide them"
        "\n<code>/watch NAME</code> and <code>/unwatch NAME</code> edit the monitored "
        "miners"
        "\n<code>/interval watcher 180</code> sets any interval the buttons omit"
        "\n<code>/log 50</code> shows more lines"
        f"\n\n<b>Version:</b> {esc(version)}"
    )


LIVE_DOWN_NAMES_SHOWN = 5
# An offline worker counts as "down" only if it mined this recently.
# xmrig-proxy keeps every worker it has ever seen until the proxy restarts, so
# a rig you renamed or retired would otherwise hold the dot at orange forever.
LIVE_DOWN_WINDOW_SECS = 24 * 3600


def _last_share_secs(worker: WorkerStats) -> float | None:
    """The worker's last share as a Unix time in seconds, or None if never.

    xmrig-proxy reports milliseconds; seconds are accepted too.
    """
    return _epoch_secs(worker.last_hash)


def recently_down(
    workers: list[WorkerStats] | None,
    now: float | None = None,
    window_secs: int = LIVE_DOWN_WINDOW_SECS,
) -> list[WorkerStats]:
    """Offline workers that submitted a share within the window, by name."""
    import time

    now = time.time() if now is None else now
    down = []
    for worker in workers or []:
        if worker.is_online:
            continue
        last = _last_share_secs(worker)
        if last is not None and now - last <= window_secs:
            down.append(worker)
    return sorted(down, key=lambda worker: worker.name.lower())


PROXY_DOWN = "xmrig-proxy is not answering"


def live_status(
    *,
    summary: RigSummary | None,
    workers: list[WorkerStats] | None,
    node: NodeInfo | None,
    cpu_c: float | None,
    vrm_c: float | None,
    unpaid_xmr: float | None,
    price_eur: float | None,
    now: float | None = None,
    pools=None,
) -> str:
    """The pinned live status: everything important, small enough to glance at.

    The dot is red when nothing is mining or the proxy cannot be reached,
    orange when something needs a look (a rig offline in the last 24 hours,
    the node not synced or unreachable, mining on a backup pool), and green
    otherwise.
    """
    import time

    now = time.time() if now is None else now
    up = [worker for worker in workers or [] if worker.is_online]
    down = recently_down(workers, now)

    if summary is None:
        first = verdict(constants.RED_CIRCLE, PROXY_DOWN)
    elif workers is None:
        first = verdict(constants.ORANGE_CIRCLE, f"{summary.hashrate_10m:.2f} kH/s")
    else:
        dot = constants.GREEN_CIRCLE
        if not up:
            dot = constants.RED_CIRCLE
        elif (
            down
            or node is None
            or node.synchronized is False
            or (pools is not None and pools.on_backup)
        ):
            dot = constants.ORANGE_CIRCLE
        first = verdict(dot, fleet_counts(len(up), len(down), summary.hashrate_10m))

    names = [
        f"{short_wallet(worker.name)}, {ago(now - (_last_share_secs(worker) or now))}"
        for worker in down[:LIVE_DOWN_NAMES_SHOWN]
    ]
    if len(down) > len(names):
        names.append(f"+{len(down) - len(names)} more")
    rows = [("" if index else "Offline", name) for index, name in enumerate(names)]

    if summary is not None:
        rows += _pool_row(pools)
    rows.append(("CPU", temperature_badge(cpu_c)))
    if vrm_c is not None:
        rows.append(("VRM", vrm_badge(vrm_c)))
    if node is None:
        rows.append(("Node", f"not answering {constants.RED_CIRCLE}"))
    elif node.synchronized is False:
        rows.append(("Node", f"not synced {constants.RED_CIRCLE}"))
    elif node.synchronized is None:
        rows.append(("Node", "unknown"))
    else:
        rows.append(("Node", f"synced {constants.GREEN_CIRCLE}"))
    if unpaid_xmr is not None:
        rows.append(("Unpaid", _amount(unpaid_xmr, price_eur)))
    if price_eur is not None:
        rows.append(("1 XMR", _eur(price_eur)))
    return f"{first}\n\n{_rows(rows)}"


def _xmr(amount: float) -> str:
    """Every XMR amount in the bot: five decimals."""
    return f"{amount:.5f} XMR"


def _eur(amount: float) -> str:
    """Every euro amount in the bot: two decimals."""
    return f"{amount:.2f} €"


def _with_eur(amount: float, price_eur: float | None) -> str:
    if price_eur is None:
        return _xmr(amount)
    return f"{_xmr(amount)} (≈ {_eur(amount * price_eur)})"


def _amount(xmr: float, price_eur: float | None) -> str:
    """'0.01230 XMR · 3.84 €', or XMR alone while the price is unknown."""
    return _xmr(xmr) if price_eur is None else f"{_xmr(xmr)} · {_eur(xmr * price_eur)}"


def forecast_message(
    rate,
    price_eur: float | None,
    *,
    basis: str = "",
    goal=None,
    inputs: dict[str, str] | None = None,
) -> str:
    """Body of /forecast, with or without a target amount.

    ``basis`` says what the income is calculated from, as on /earnings.
    ``inputs`` describes what was found and missing. It is shown only when
    no rate could be worked out, so the message says why.
    """
    from rigmon.services.forecast import describe_duration

    if rate is None:
        message = verdict(constants.RED_CIRCLE, "No forecast: missing data")
        message += (
            "\n\nA forecast needs a hashrate (from xmrig-proxy or the pool) and "
            "the network difficulty (from your node or MoneroOcean), or earnings "
            "history from the pool."
        )
        if inputs:
            message += f"\n\n{title('What was found')}"
            for name, value in inputs.items():
                missing = value.startswith(("missing", "none"))
                dot = constants.RED_CIRCLE if missing else constants.GREEN_CIRCLE
                message += f"\n{dot} {esc(name)}: {esc(value)}"
        return f"{message}\n\nCheck /health and /rig.\n\n{updated_line()}"

    daily = f"About {_xmr(rate.daily_xmr)} a day"
    if price_eur is not None:
        daily += f" · {_eur(rate.daily_xmr * price_eur)}"
    income = [
        ("Day", rate.daily_xmr),
        ("Week", rate.weekly_xmr),
        ("Month", rate.monthly_xmr),
        ("Year", rate.yearly_xmr),
    ]
    blocks = [
        verdict(constants.GREEN_CIRCLE, daily),
        f"{title('Expected income')}\n{_money_table(income, price_eur)}"
        + (f"\n<i>{esc(basis)}</i>" if basis else ""),
    ]
    if goal is None:
        blocks.append("<i>How long an amount takes: /forecast 5.325</i>")
    else:
        rows = [("From zero", describe_duration(goal.days_to_mine))]
        if goal.days_to_total is not None:
            reached = goal.days_to_total == 0
            rows.append(
                ("With total", "already reached" if reached
                 else describe_duration(goal.days_to_total))
            )
        blocks.append(
            f"{title(f'Target: {_amount(goal.amount_xmr, price_eur)}')}\n{_rows(rows, 13)}"
        )
    blocks.append(updated_line())
    return "\n\n".join(blocks)


def backup_pool(main: str, now: str) -> str:
    """The alert while xmrig-proxy mines on a backup pool."""
    return (
        f"{verdict(constants.ORANGE_CIRCLE, 'Mining on the backup pool')}\n"
        f"{esc(main)} is not answering. Now mining on {esc(now)}."
    )


def main_pool_back(main: str) -> str:
    return verdict(constants.GREEN_CIRCLE, f"{main} is back")


def _pool_row(pools) -> list[tuple[str, str]]:
    """The pool being mined on; no row when that is not known."""
    if pools is None or pools.current is None:
        return []
    if pools.on_backup:
        return [("Pool", f"{pools.current.name} (backup) {constants.ORANGE_CIRCLE}")]
    return [("Pool", f"{pools.current.name} {constants.GREEN_CIRCLE}")]


def p2pool_payout_message(amount_xmr: float, count: int, price_eur: float | None) -> str:
    """The notification sent when p2pool found a block and paid you."""
    message = (
        f"{constants.MONEY_BAG} <b>Payout received: {esc(_with_eur(amount_xmr, price_eur))}</b>"
    )
    if count > 1:
        message += field("Payments in this period", count)
    return f"{message}\nFrom p2pool, straight to your wallet."


def payout_message(payout, price_eur: float | None) -> str:
    """The notification sent when MoneroOcean pays out."""
    amount = _with_eur(payout.amount_xmr, price_eur)
    message = f"{constants.MONEY_BAG} <b>Payout received: {esc(amount)}</b>"
    if payout.transactions and payout.transactions > 1:
        message += field("Payments in this period", payout.transactions)
    message += field("Total paid", _with_eur(payout.total_paid_xmr, price_eur))
    if payout.payout_number:
        message += field("Payout number", payout.payout_number)
    return message


_SEVERITY = {
    constants.GREEN_CIRCLE: 0,
    constants.ORANGE_CIRCLE: 1,
    constants.RED_CIRCLE: 2,
}


def rig_verdict(
    info: NodeInfo | None,
    summary: RigSummary | None,
    cpu_temp: float | None,
    *,
    show_node: bool = True,
    show_rig: bool = True,
    on_backup: bool = False,
) -> str:
    """'🟢 Node synced · 18.40 kH/s · CPU 57.6 °C', or the worst problem first."""
    dot = constants.GREEN_CIRCLE
    problems: list[str] = []
    fine: list[str] = []

    def worse(candidate: str) -> None:
        nonlocal dot
        if _SEVERITY[candidate] > _SEVERITY[dot]:
            dot = candidate

    if show_node:
        if info is None:
            worse(constants.RED_CIRCLE)
            problems.append("node is not answering")
        elif info.synchronized is False:
            worse(constants.RED_CIRCLE)
            problems.append("node is not synced")
        else:
            fine.append("Node synced" if info.synchronized else "Node answering")

    if show_rig:
        if summary is None:
            worse(constants.RED_CIRCLE)
            problems.append("xmrig-proxy is not answering")
        else:
            fine.append(f"{summary.hashrate_10m:.2f} kH/s")
            if on_backup:
                worse(constants.ORANGE_CIRCLE)
                problems.append("mining on the backup pool")
        if cpu_temp is not None:
            reading = f"CPU {cpu_temp} {constants.CELSIUS}"
            if cpu_temp > constants.CPU_TEMP_WARN_MAX:
                worse(constants.RED_CIRCLE)
                problems.append(f"{reading}, hot")
            elif cpu_temp > constants.CPU_TEMP_GOOD_MAX:
                worse(constants.ORANGE_CIRCLE)
                problems.append(f"{reading}, warm")
            else:
                fine.append(reading)

    if problems:
        text = "; ".join(problems)
        return verdict(dot, text[:1].upper() + text[1:])
    return verdict(dot, " · ".join(fine) or "All normal")


# --- /earnings ------------------------------------------------------------------

MINER_NAME_WIDTH = 14


def _money_table(rows: list[tuple[str, float]], price_eur: float | None) -> str:
    """Amounts in columns: XMR, and euros when the price is known."""
    lines = [f"{'':<6}{'XMR':>11}" + (f"{'€':>10}" if price_eur is not None else "")]
    for label, xmr in rows:
        line = f"{label:<6}{xmr:>11.5f}"
        if price_eur is not None:
            line += f"{xmr * price_eur:>10.2f}"
        lines.append(line)
    return "<pre>" + "\n".join(lines) + "</pre>"


def _short_name(name: str) -> str:
    if len(name) <= MINER_NAME_WIDTH:
        return name
    return name[: MINER_NAME_WIDTH - 1] + "…"


def _pool_miners(miners: list[tuple[str, float | None]]) -> str:
    """One line per miner: hashrate at the pool and share of the total."""
    total = sum(rate or 0 for _, rate in miners)
    width = max(len(_short_name(name)) for name, _ in miners)
    lines = []
    for name, rate in sorted(miners, key=lambda item: item[1] or 0, reverse=True):
        label = f"{_short_name(name):<{width}}"
        if rate is None:
            lines.append(f"{label}  no answer")
            continue
        share = rate / total * 100 if total else 0
        lines.append(f"{label}  {rate / 1000:>6.2f} kH/s  {share:>3.0f} %")
    return "<pre>" + esc("\n".join(lines)) + "</pre>"


def _pool_blocks(
    miners: list[tuple[str, float | None]], shares: tuple[int, int] | None
) -> list[Block]:
    parts = []
    if miners:
        parts.append("<b>Miners at the pool</b>\n" + _pool_miners(miners))
    if shares is not None:
        parts.append(f"Shares: {shares[0]:,} valid · {shares[1]:,} invalid")
    return [Block("\n".join(parts), opens_section=True)] if parts else []


POOL_DOWN = "MoneroOcean is not answering"


def _p2pool_payouts(periods: list[tuple[int, int, float]], price_eur: float | None) -> str:
    """p2pool's payouts: (days, number, XMR) for each period."""
    rows = [
        (f"{days} days", f"{count} · {_amount(xmr, price_eur)}" if count else "none")
        for days, count, xmr in periods
    ]
    return section("Paid by p2pool", rows)


def earnings_messages(
    record,
    rate,
    price_eur: float | None,
    *,
    basis: str = "",
    missing: dict[str, str] | None = None,
    miners: list[tuple[str, float | None]] | None = None,
    shares: tuple[int, int] | None = None,
    no_balance: str = "",
    p2pool=None,
) -> list[str]:
    """/earnings: balance, expected income and the miners at the pool.

    ``no_balance`` says why there is no balance to show, for a rig that does
    not use MoneroOcean. ``p2pool`` holds its payouts, None when not in use.

    ``rate`` is the one /forecast uses, so the two always agree. ``missing``
    says what was not available when there is none.
    """
    if no_balance:
        if rate is None:
            top = verdict(constants.ORANGE_CIRCLE, "Income cannot be estimated right now")
        else:
            top = verdict(constants.GREEN_CIRCLE, f"Expected {_xmr(rate.daily_xmr)} per day")
        blocks = [Block(top), Block(f"<b>Balance</b>\n{esc(no_balance)}")]
    elif record is None:
        blocks = [Block(verdict(constants.RED_CIRCLE, POOL_DOWN))]
    else:
        text = f"Unpaid {_xmr(record.due_xmr)}"
        if price_eur is not None:
            text += f" · {_eur(record.due_xmr * price_eur)}"
        rows = [
            ("Unpaid", record.due_xmr),
            ("Paid", record.paid_xmr),
            ("Total", record.total_xmr),
        ]
        count = record.payout_count
        blocks = [
            Block(verdict(constants.GREEN_CIRCLE, text)),
            Block(
                f"<b>Balance</b>\n{_money_table(rows, price_eur)}"
                f"\n{count:,} payout{'s' if count != 1 else ''}"
            ),
        ]

    if p2pool is not None:
        blocks.append(Block(_p2pool_payouts(p2pool, price_eur)))

    income = "<b>Expected income</b>\n"
    if rate is None:
        income += "Cannot be estimated right now."
        for name, reason in (missing or {}).items():
            income += f"\n{constants.BULLET} {esc(name)}: {esc(reason)}"
    else:
        rows = [
            ("Day", rate.daily_xmr),
            ("Week", rate.weekly_xmr),
            ("Month", rate.monthly_xmr),
        ]
        income += f"{_money_table(rows, price_eur)}\n<i>{esc(basis)}</i>"
    blocks.append(Block(income))

    if miners:
        blocks += _pool_blocks(miners, shares)
    price = f"1 XMR = {_eur(price_eur)}" if price_eur is not None else "XMR price not available"
    blocks.append(Block(f"<i>{price}</i>\n{updated_line()}"))
    return pack_blocks(blocks)


# --- /rig, /n and /s --------------------------------------------------------------

def _rows(rows: list[tuple[str, str]], width: int = 10) -> str:
    """Labels and values in two columns."""
    lines = (f"{label:<{width}}{value}" for label, value in rows)
    return "<pre>" + esc("\n".join(lines)) + "</pre>"


def section(heading: str, rows: list[tuple[str, str]], width: int = 10) -> str:
    """A section title with an aligned block of labels and values under it."""
    return f"{title(heading)}\n{_rows(rows, width)}"


def every(seconds: int) -> str:
    """'every 5 min'. Exact: 90 seconds is 'every 90 s', not 'every 1 min'."""
    return f"every {short_duration(seconds) if seconds % 60 == 0 else f'{seconds} s'}"


def programs_message(
    statuses: dict[str, bool],
    *,
    configured: set[str],
    supervised: set[str],
    held: frozenset[str] = frozenset(),
    can_start_node: bool = True,
) -> str:
    """/proc: which programs run, and which restart by themselves.

    A stopped program without a configured folder is not used on this rig, so
    it does not count as a problem.
    """
    counted = [name for name, running in statuses.items() if running or name in configured]
    running_count = sum(statuses[name] for name in counted)
    if not running_count:
        first = verdict(constants.RED_CIRCLE, "No programs running")
    elif running_count == len(counted):
        first = verdict(constants.GREEN_CIRCLE, f"All {running_count} programs running"
                        if running_count > 1 else "1 program running")
    else:
        first = verdict(
            constants.ORANGE_CIRCLE, f"{running_count} of {len(counted)} programs running"
        )

    lines = []
    for name, running in statuses.items():
        if running:
            dot, text = constants.GREEN_CIRCLE, "running"
        elif name in configured:
            dot, text = constants.RED_CIRCLE, "stopped"
        else:
            dot, text = constants.BLACK_CIRCLE, "not configured"
        lines.append(f"{dot} {name:<13}{text}")
    message = f"{first}\n\n<pre>{esc(chr(10).join(lines))}</pre>"

    automatic = [name for name in statuses if name in supervised and name not in held]
    paused = [name for name in statuses if name in supervised and name in held]
    if automatic:
        message += f"\nRestarts by itself: {esc(', '.join(automatic))}"
    if paused:
        message += f"\nStopped here, so not restarted: {esc(', '.join(paused))}"
    if not can_start_node:
        message += (
            f"\n\n{constants.ORANGE_CIRCLE} monerod and p2pool cannot be started from "
            "here: set MonerodPackage in the [p2pool] section of your updater config."
        )
    return f"{message}\n\n{updated_line()}"


# More names than this would not fit in one message.
MONITORED_SHOWN = 60


def monitoring_message(
    miners: list[tuple[str, bool | None]],
    *,
    active: bool,
    interval_secs: int,
    down_after: int,
) -> str:
    """/watcher: whether monitoring is on, and each monitored miner.

    The state of a miner is None while xmrig-proxy does not answer.
    """
    count = len(miners)
    text = f"Monitoring is {'on' if active else 'off'}"
    text += f" · {count} miner{'s' if count != 1 else ''}" if count else " · no miners added"
    dot = constants.RED_CIRCLE
    if active:
        dot = constants.GREEN_CIRCLE if count else constants.ORANGE_CIRCLE
    message = verdict(dot, text)

    if count:
        shown = [(short_wallet(name), up) for name, up in miners[:MONITORED_SHOWN]]
        width = max(len(name) for name, _ in shown) + 3
        states = {
            True: (constants.GREEN_CIRCLE, "online"),
            False: (constants.RED_CIRCLE, "offline"),
            None: (constants.BLACK_CIRCLE, "unknown"),
        }
        lines = [f"{states[up][0]} {name:<{width}}{states[up][1]}" for name, up in shown]
        message += f"\n\n<pre>{esc(chr(10).join(lines))}</pre>"
        if count > len(shown):
            message += f"\n+{count - len(shown)} more"
        if any(up is None for _, up in miners):
            message += f"\n{PROXY_DOWN}."
    else:
        message += (
            "\n\nPress <b>Add miner</b>, or send <code>/watch NAME</code>. "
            "/miners shows the names in use."
        )
    checks = f"{down_after} missed check{'s' if down_after != 1 else ''}"
    return (
        f"{message}\n\nChecked {every(interval_secs)} · alert after {checks}"
        f"\n\n{updated_line()}"
    )


def thresholds(config) -> str:
    """The alert limits as a table. ``config`` is AlertSettings."""

    def degrees(value: float) -> str:
        return f"{value:g} {constants.CELSIUS}"

    disk = config.disk_warn_gib
    rows = [
        ("", "Warning", "Critical", "Clear"),
        ("CPU", *map(degrees, (config.temp_warn_c, config.temp_critical_c, config.temp_clear_c))),
        ("VRM", *map(degrees, (config.vrm_warn_c, config.vrm_critical_c, config.vrm_clear_c))),
        # Critical at half the warning; see check_disk in services/health.py.
        ("Disk", f"{disk:g} GB", f"{disk / 2:g} GB", "–"),
    ]
    lines = [f"{name:<5}{a:>8}{b:>10}{c:>8}" for name, a, b, c in rows]
    return f"{title('Alert thresholds')}\n<pre>{esc(chr(10).join(lines))}</pre>"


def _hashrate_block(summary: RigSummary | None, pools=None) -> Block:
    if summary is None:
        return Block(f"<b>Hashrate</b>\n{esc(constants.ERROR_CONNECTION)}")
    rates = [
        ("10 min", f"{summary.hashrate_10m:.2f}"),
        ("1 hour", f"{summary.hashrate_1h:.2f}"),
        ("24 hours", f"{summary.hashrate_24h:.2f}"),
    ]
    width = max(len(rate) for _, rate in rates)
    shares = f"Shares: {summary.accepted:,} accepted · {summary.rejected:,} rejected"
    if summary.invalid:
        shares += f" · {summary.invalid:,} invalid"
    if summary.expired:
        shares += f" · {summary.expired:,} expired"
    return Block(
        "<b>Hashrate</b>\n"
        + _rows(_pool_row(pools) + [(label, f"{rate:>{width}} kH/s") for label, rate in rates])
        + f"\nMiners: {summary.miners_now} active · {summary.miners_max} peak\n{shares}"
    )


def _computer_block(
    summary: RigSummary | None,
    *,
    uptime_secs: float | None,
    free_disk_gib: float | None,
    cpu_temp: float | None,
    vrm_temp: float | None,
    has_vrm: bool,
) -> Block:
    rows = [("CPU", temperature_badge(cpu_temp))]
    if has_vrm:
        rows.append(("VRM", vrm_badge(vrm_temp)))
    # The memory figures come from xmrig-proxy, which runs on this computer.
    if summary is not None and summary.memory_total:
        free, total = bytes_to_gib(summary.memory_free), bytes_to_gib(summary.memory_total)
        rows.append(("Memory", f"{free:.1f} of {total:.1f} GB free"))
    disk = "N/A"
    if free_disk_gib is not None:
        disk = f"{free_disk_gib:,.{0 if free_disk_gib >= 10 else 1}f} GB free"
    rows.append(("Disk", disk))
    rows.append(("Uptime", short_duration(uptime_secs) if uptime_secs else "N/A"))
    return Block("<b>Computer</b>\n" + _rows(rows))


def _node_block(info: NodeInfo | None) -> Block:
    if info is None:
        return Block(
            "<b>Node</b>\n" + _rows([("Status", f"not answering {constants.RED_CIRCLE}")])
        )
    status = {
        True: f"synced {constants.GREEN_CIRCLE}",
        False: f"not synced {constants.RED_CIRCLE}",
    }.get(info.synchronized, "unknown")
    rows = [("Status", status)]
    if info.height is not None:
        rows.append(("Height", f"{info.height:,}"))
    return Block("<b>Node</b>\n" + _rows(rows))


def rig_messages(
    info: NodeInfo | None,
    summary: RigSummary | None,
    *,
    uptime_secs: float | None,
    free_disk_gib: float | None,
    cpu_temp: float | None,
    vrm_temp: float | None = None,
    has_vrm: bool = False,
    show_node: bool = True,
    show_rig: bool = True,
    pools=None,
) -> list[str]:
    """/rig, and its node part (/n) or rig part (/s) alone."""
    blocks = [
        Block(
            rig_verdict(
                info,
                summary,
                cpu_temp,
                show_node=show_node,
                show_rig=show_rig,
                on_backup=pools is not None and pools.on_backup,
            )
        )
    ]
    if show_rig:
        blocks.append(_hashrate_block(summary, pools))
        blocks.append(
            _computer_block(
                summary,
                uptime_secs=uptime_secs,
                free_disk_gib=free_disk_gib,
                cpu_temp=cpu_temp,
                vrm_temp=vrm_temp,
                has_vrm=has_vrm,
            )
        )
    if show_node:
        blocks.append(_node_block(info))
    footer = updated_line()
    if show_rig and summary is not None:
        proxy = f"xmrig-proxy {summary.version}".rstrip()
        footer = f"<i>{esc(proxy)}, up {short_duration(summary.uptime_secs)}</i>\n{footer}"
    blocks.append(Block(footer))
    return pack_blocks(blocks)


# --- /health ----------------------------------------------------------------------

def health_messages(report) -> list[str]:
    """/health: the verdict, what is wrong in full sentences, then every check."""
    top = verdict(report.overall.symbol, report.summary)
    for check in report.problems:
        text = check.problem or f"{check.name}: {check.detail}"
        top += f"\n{check.status.symbol} {esc(text)}"
    blocks = [Block(top)]
    for section, checks in report.by_section():
        lines = [f"{check.status.symbol} {check.name:<11}{check.detail}" for check in checks]
        blocks.append(Block(f"<b>{esc(section)}</b>\n<pre>" + esc("\n".join(lines)) + "</pre>"))
    blocks.append(Block(updated_line()))
    return pack_blocks(blocks)


# --- /miners, /a and /o -------------------------------------------------------------

# A wallet address of any coin: far longer than anyone would name a rig.
_WALLET = re.compile(r"[0-9A-Za-z]{40,}")
_AGENT = re.compile(r"([^\s/]+)/(\S+)")


def short_wallet(text: str) -> str:
    """'48abcd…wxyz' for a wallet address. Other names stay as they are, and
    so does anything around the address, such as a '.worker' suffix."""
    return _WALLET.sub(lambda match: f"{match[0][:6]}…{match[0][-4:]}", text)


def _version(agent: str) -> str:
    """'XMRig 6.24.0', without the system and compiler details."""
    match = _AGENT.match(agent)
    return f"{match[1]} {match[2]}" if match else agent[:30]


def _card(title: str, groups: list[list[tuple[str, str]]]) -> Block:
    """One miner. Being one block, it is never split between messages."""
    body = "\n\n".join(
        "\n".join(f"{label:<12}{value}" for label, value in group if value)
        for group in groups
        if any(value for _, value in group)
    )
    return Block(f"{title}\n<pre>{esc(body)}</pre>")


def _share_rows(stats: WorkerStats) -> list[tuple[str, str]]:
    return [
        ("Accepted", f"{stats.accepted:,}"),
        ("Rejected", f"{stats.rejected:,}"),
        ("Invalid", f"{stats.invalid:,}"),
    ]


def _online_card(miner: Miner, mark: str) -> Block:
    name = miner.display_name
    title = f"{short_wallet(name)}{mark} · {miner.stats.hashrate_10m:.2f} kH/s"
    return _card(
        verdict(constants.GREEN_CIRCLE, title),
        [
            [
                # Without a rig name the heading already is the user.
                ("User", short_wallet(miner.user) if miner.user != name else ""),
                ("IP", miner.ip),
                ("Version", _version(miner.agent)),
            ],
            [
                ("Avg 1 h", f"{miner.stats.hashrate_1h:.2f} kH/s"),
                ("Avg 24 h", f"{miner.stats.hashrate_24h:.2f} kH/s"),
            ],
            _share_rows(miner.stats),
        ],
    )


def _offline_card(worker: WorkerStats, mark: str) -> Block:
    hashes = f"{worker.hashes:,}" if worker.hashes else ""
    return _card(
        verdict(constants.RED_CIRCLE, f"{short_wallet(worker.name)}{mark} · offline"),
        [
            [("Last share", last_seen(worker.last_hash)), ("IP", worker.ip)],
            [*_share_rows(worker), ("Hashes", hashes)],
        ],
    )


def offline_workers(workers: list[WorkerStats] | None) -> list[WorkerStats]:
    """The workers that are not connected, most productive first."""
    return sorted(
        (worker for worker in workers or [] if not worker.is_online),
        key=lambda worker: worker.accepted,
        reverse=True,
    )


def miners_messages(
    miners: list[Miner] | None,
    workers: list[WorkerStats] | None,
    *,
    show_active: bool = True,
    show_offline: bool = True,
    summary: str | None = None,
    watched: list[str] | None = None,
) -> list[str]:
    """/miners, /a and /o as ready-to-send messages, split only between miners.

    The verdict opens every view, so /a and /o answer "is everything mining?"
    first too. ``summary`` replaces the one that counts every rig. Miners that
    are not in ``watched`` get a '*', unless nothing is watched at all.
    """
    wanted = {name.lower() for name in watched or []}
    unmarked = True

    def mark(*names: str) -> str:
        nonlocal unmarked
        if not wanted or wanted & {name.lower() for name in names}:
            return ""
        unmarked = False
        return " *"

    blocks = [Block(summary or fleet_verdict(workers))]
    if miners is None or workers is None:
        blocks.append(Block(esc(constants.ERROR_CONNECTION)))
    if show_active:
        fastest = sorted(miners or [], key=lambda miner: miner.stats.hashrate_10m, reverse=True)
        blocks += [_online_card(miner, mark(miner.rig_id, miner.user)) for miner in fastest]
        if miners == [] and not show_offline:
            blocks.append(Block("No online miners."))
    if show_offline:
        offline = offline_workers(workers)
        blocks += [_offline_card(worker, mark(worker.name)) for worker in offline]
        if workers is not None and not offline and not show_active:
            blocks.append(Block("No offline miners."))
    footer = updated_line()
    if not unmarked:
        footer = f"<i>* not monitored</i>\n{footer}"
    blocks.append(Block(footer))
    return pack_blocks(blocks)


def wallets(
    miners: list[Miner] | None,
    workers: list[WorkerStats] | None,
    *,
    show_active: bool = True,
    show_offline: bool = True,
) -> dict[str, list[str]]:
    """Every full wallet address in a miner view, with the miners using it."""
    found: dict[str, list[str]] = {}

    def collect(name: str, *texts: str) -> None:
        for text in texts:
            for address in _WALLET.findall(text):
                names = found.setdefault(address, [])
                if short_wallet(name) not in names:
                    names.append(short_wallet(name))

    if show_active:
        for miner in miners or []:
            collect(miner.display_name, miner.rig_id, miner.user)
    if show_offline:
        for worker in offline_workers(workers):
            collect(worker.name, worker.name)
    return found


def wallets_messages(found: dict[str, list[str]]) -> list[str]:
    """The full addresses. Telegram copies one when it is tapped."""
    if not found:
        return ["No wallet addresses to show right now."]
    blocks = [Block("<b>Wallets</b>\n<i>Tap an address to copy it.</i>")]
    blocks += [
        Block(f"<b>{esc(', '.join(names))}</b>\n<code>{esc(address)}</code>")
        for address, names in found.items()
    ]
    return pack_blocks(blocks)


# --- /history --------------------------------------------------------------------

HISTORY_MAX_EVENTS = 15
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

EVENT_LABELS = {
    history.KEY_RIG: "Rig offline",
    history.KEY_INTERNET: "Internet down",
    history.KEY_PAYOUT: "Payout",
    "proxy": "Proxy offline",
    "cpu": "CPU too hot",
    "vrm": "VRM too hot",
    "cpu-sensor": "No CPU sensor",
    "pools": "Pool changed",
    "backup-pool": "On backup pool",
    history.KEY_P2POOL_PAYOUT: "p2pool payout",
}
NAMED_EVENTS = {
    history.PREFIX_MINER: "offline",
    history.PREFIX_RESTARTED: "restarted",
    history.PREFIX_START_FAILED: "not started",
    "process:": "kept stopping",
}


def _event_label(key: str) -> str:
    for prefix, what in NAMED_EVENTS.items():
        if key.startswith(prefix):
            name = key[len(prefix) :]
            return f"{name if len(name) <= 11 else name[:10] + '…'} {what}"
    return EVENT_LABELS.get(key, key)


def _event_value(event: history.Event) -> str:
    if event.end is None:
        return "ongoing"
    if event.value is not None:
        return f"{event.value:.5f} XMR"
    return short_duration(event.end - event.start) if event.end > event.start else ""


def _history_table(report: history.Report) -> str:
    daily = report.period_days <= 7
    lines = []
    for row in report.rows:
        if daily:
            label = f"{WEEKDAYS[row.first.weekday()]} {row.first:%d}"
        elif row.first == row.last:
            label = clock.day(row.first)
        else:
            label = f"{clock.day(row.first)}–{clock.day(row.last)}"
        khs = "–" if row.khs is None else f"{row.khs:.2f}"
        outage = short_duration(row.outage_secs) if row.outage_secs > 0 else "–"
        lines.append((label, khs, outage))
    width = max(len(label) for label, _, _ in lines)
    header = ("", "kH/s", "Outage")
    table = "\n".join(f"{a:<{width}}{b:>8}{c:>13}" for a, b, c in [header, *lines])
    return f"{title('Per day' if daily else 'Per week')}\n<pre>{esc(table)}</pre>"


def _event_list(events: list[history.Event]) -> str:
    if not events:
        return f"{title('Events')}\nNone."
    shown = [
        (clock.day_and_time(datetime.fromtimestamp(item.start)), _event_label(item.key), _event_value(item))
        for item in events[:HISTORY_MAX_EVENTS]
    ]
    # Single spaces between the columns: a line has to fit on a phone.
    times = max(len(moment) for moment, _, _ in shown)
    width = max(len(label) for _, label, _ in shown)
    values = max(len(value) for _, _, value in shown)
    lines = (
        f"{moment:<{times}} {label:<{width}} {value:>{values}}".rstrip()
        for moment, label, value in shown
    )
    text = f"{title('Events')}\n<pre>{esc(chr(10).join(lines))}</pre>"
    if len(events) > len(shown):
        text += f"\n<i>The newest {len(shown)} of {len(events)}.</i>"
    return text


def history_message(report: history.Report) -> str:
    """/history: outages in one line, a table per day or week, then the events."""
    period = f"{report.period_days} days"
    if report.outage_count:
        dot = constants.RED_CIRCLE if report.ongoing else constants.ORANGE_CIRCLE
        plural = "outage" if report.outage_count == 1 else "outages"
        summary = f"{report.outage_count} {plural} · {short_duration(report.outage_secs)}"
    else:
        dot, summary = constants.GREEN_CIRCLE, "no outages"
    blocks = [verdict(dot, f"{period}: {summary}"), _history_table(report), _event_list(report.events)]
    if report.since is not None:
        blocks.append(f"<i>Recorded since {clock.day(report.since)}</i>")
    blocks.append(updated_line())
    return "\n\n".join(blocks)


# --- Reports -----------------------------------------------------------------------


def internet_back(period: str) -> str:
    """Sent once the connection works again."""
    return f"{verdict(constants.GREEN_CIRCLE, 'Internet is back')}\nIt was down for {period}"


def weekly_message(week: history.Weekly) -> str:
    """The weekly summary."""
    dot = constants.ORANGE_CIRCLE if week.outage_count else constants.GREEN_CIRCLE
    rows = []
    if week.khs is None:
        rows.append(("Hashrate", "not recorded"))
    else:
        change = ""
        if week.previous_khs:
            change = f" ({(week.khs / week.previous_khs - 1) * 100:+.0f} %)"
        rows.append(("Hashrate", f"{week.khs:.2f} kH/s{change}"))
    for label, row in (("Best", week.best), ("Lowest", week.lowest)):
        if row is not None:
            rows.append((label, f"{row.khs:.2f} kH/s on {WEEKDAYS[row.first.weekday()]}"))
    if week.outage_count:
        rows.append(("Outages", f"{week.outage_count} · {short_duration(week.outage_secs)}"))
        if week.outage_count > 1:
            rows.append(("Longest", short_duration(week.longest_secs)))
    else:
        rows.append(("Outages", "none"))
    rows.append(
        ("Payouts", f"{week.payouts} · {week.paid_xmr:.5f} XMR" if week.payouts else "none")
    )
    if week.restarts:
        rows.append(("Restarts", f"{week.restarts} automatic"))
    note = "Every event: /history"
    if week.previous_khs and week.khs is not None:
        note = f"In brackets: compared with the week before. {note}"
    return (
        f"{verdict(dot, f'Week {clock.day(week.first)}–{clock.day(week.last)}')}\n"
        f"{_rows(rows)}\n<i>{note}</i>"
    )


def reports_message(*, internet: bool, weekly: bool, day: int, at: tuple[int, int]) -> str:
    """/settings, Reports."""
    when = f"{WEEKDAY_NAMES[day]} {clock.clock(*at)}" if weekly else "off"
    rows = [("Internet outages", "on" if internet else "off"), ("Weekly summary", when)]
    return (
        f"{section('Reports', rows, 18)}\n"
        "<b>Internet outages</b>: a message when the connection is back, with how long "
        "it was down\n"
        "<b>Weekly summary</b>: hashrate, outages and payouts of the last 7 days. Pick the "
        "day below; the time is WeeklySummaryTime in config.ini."
    )
