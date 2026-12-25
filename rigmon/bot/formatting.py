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
from datetime import datetime, timezone
from html import escape

from rigmon import constants
from rigmon.domain.models import Miner, NodeInfo, RigSummary, WorkerStats


def esc(value: object) -> str:
    """HTML-escape any value for safe inclusion in a message."""
    return escape(str(value), quote=False)


def headline(title: str, status: str = "") -> str:
    """Section title, with an optional status symbol after the closing bullet.

    The symbol sits outside the bold/underline so it renders as a plain dot
    rather than an underlined one.
    """
    line = f"{constants.BULLET} <u><b>{esc(title)}</b></u> {constants.BULLET}"
    return f"{line} {status}" if status else line


def field(label: str, value: object) -> str:
    return f"\n<b>{esc(label)}:</b> {esc(value)}"


def updated_line(moment: datetime | None = None) -> str:
    """'Updated HH:MM:SS' in the rig's local time.

    Shown under refreshable views. It tells you how fresh the numbers are, and
    it guarantees a refresh always changes the text: Telegram rejects an edit
    that changes nothing.
    """
    moment = moment or datetime.now()
    return f"<i>Updated {moment.strftime('%H:%M:%S')}</i>"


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
    section headline, which needs no such label.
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


def format_duration(seconds: float) -> str:
    """Render a second count as 'D Days HH Hours MM Minutes'."""
    if seconds < 0:
        return "N/A"
    total = int(seconds)
    days, remainder = divmod(total, 86_400)
    hours, remainder = divmod(remainder, 3600)
    minutes = remainder // 60
    return f"{days} Days {hours:02d} Hours {minutes:02d} Minutes"


def format_timedelta(delta_seconds: float) -> str:
    """Render an elapsed period, omitting leading zero units."""
    total = int(delta_seconds)
    if total <= 0:
        return "0 seconds"
    days, remainder = divmod(total, 86_400)
    hours, remainder = divmod(remainder, 3600)
    minutes, seconds = divmod(remainder, 60)

    parts: list[str] = []
    for value, label in ((days, "days"), (hours, "hours"), (minutes, "minutes"), (seconds, "seconds")):
        if value > 0 or parts:
            parts.append(f"{value} {label}")
    return ", ".join(parts) if parts else "0 seconds"


def format_utc(timestamp: int | None) -> str:
    """Format a Unix timestamp as UTC.

    ``datetime.utcfromtimestamp`` was deprecated in 3.12; this is the
    timezone-aware replacement.
    """
    if timestamp is None:
        return "N/A"
    try:
        moment = datetime.fromtimestamp(int(timestamp), tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return "N/A"
    return moment.strftime("%H:%M:%S %d.%m.%Y")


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


def fleet_verdict(workers: list[WorkerStats] | None, now: float | None = None) -> str:
    """'🟢 5 rigs mining · 18.40 kH/s', '🟠 4 rigs mining · 1 down', or red.

    A rig counts as down only if it mined in the last 24 hours; see
    :func:`recently_down`.
    """
    if workers is None:
        return verdict(constants.RED_CIRCLE, "xmrig-proxy is not answering")
    up = [worker for worker in workers if worker.is_online]
    down = recently_down(workers, now)
    if not up:
        text = "Nothing is mining"
        if down:
            text += f" · {len(down)} down"
        return verdict(constants.RED_CIRCLE, text)

    hashrate = sum(worker.hashrate_1m for worker in up)
    text = f"{len(up)} rig{'s' if len(up) != 1 else ''} mining"
    if down:
        text += f" · {len(down)} down"
    if hashrate > 0:
        text += f" · {hashrate:.2f} kH/s"
    return verdict(constants.ORANGE_CIRCLE if down else constants.GREEN_CIRCLE, text)


def bytes_to_gib(value: int) -> float:
    return round(value / (1024**3), 2)


def hashrate_line(stats: WorkerStats | RigSummary) -> str:
    """Render the five hashrate windows on one line."""
    return (
        f"\n{constants.RIGHTWARDS_ARROW} <b>1m:</b> {stats.hashrate_1m} kH/s | "
        f"<b>10m:</b> {stats.hashrate_10m} kH/s | "
        f"<b>1h:</b> {stats.hashrate_1h} kH/s | "
        f"<b>10h:</b> {stats.hashrate_10h} kH/s | "
        f"<b>24h:</b> {stats.hashrate_24h} kH/s"
    )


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


def ip_line(ip: str) -> str:
    """Link non-local addresses to a lookup service; hide local ones."""
    if not ip:
        return ""
    if ip == constants.LOCALHOST_IP or ip.startswith(("192.", "10.", "172.")):
        return ""
    safe_ip = esc(ip)
    return f"\n<b>IP Address:</b> <a href='https://whatismyipaddress.com/ip/{safe_ip}'>{safe_ip}</a>"


# --- Message bodies ---------------------------------------------------------

def node_info(info: NodeInfo | None, price_eur: float | None) -> str:
    """Body of the /n command."""
    message = headline("Node Info")
    price = f"{price_eur}€" if price_eur is not None else "N/A"
    message += field("XMR Price", price)

    if info is None:
        return message + "\n" + constants.ERROR_CONNECTION

    message += field(constants.NODE_INFO_LABELS["height"], info.height)
    message += field(constants.NODE_INFO_LABELS["adjusted_time"], format_utc(info.adjusted_time))
    for key, value in (
        ("mainnet", info.mainnet),
        ("restricted", info.restricted),
        ("synchronized", info.synchronized),
    ):
        label = constants.NODE_INFO_LABELS[key]
        if isinstance(value, bool):
            message += f"\n<b>{esc(label)}:</b> {constants.BOOL_SYMBOL[value]}"
        else:
            message += field(label, value)

    if info.status is not None:
        symbol = constants.CHECK_MARK if str(info.status).upper() == "OK" else esc(info.status)
        message += f"\n<b>{esc(constants.NODE_INFO_LABELS['status'])}:</b> {symbol}"
    return message


ACTIVE_SECTION = "Active Miners"
OFFLINE_SECTION = "Offline Miners"


def _active_miner_entry(miner: Miner) -> str:
    """One active miner, complete. Never split across messages."""
    entry = f"{constants.ARROWHEAD} <b>{esc(miner.display_name)}</b>"
    entry += ip_line(miner.ip)
    if miner.user:
        entry += field(constants.MINER_INFO_LABELS["user"], miner.user)
    if miner.agent:
        entry += field(constants.MINER_INFO_LABELS["agent"], miner.agent)
    if miner.state:
        entry += field(constants.MINER_INFO_LABELS["state"], miner.state)
    entry += "\n<b><u>Hashrate:</u></b>" + hashrate_line(miner.stats)
    entry += "\n<b><u>Shares:</u></b>"
    entry += (
        f"\n{constants.RIGHTWARDS_ARROW} <b>Accepted:</b> {miner.stats.accepted} | "
        f"<b>Rejected:</b> {miner.stats.rejected} | "
        f"<b>Invalid:</b> {miner.stats.invalid}"
    )
    return entry


def _offline_worker_entry(worker: WorkerStats) -> str:
    """One offline worker, complete. Never split across messages."""
    entry = f"{constants.ARROWHEAD} <b>{esc(worker.name)}</b>"
    entry += ip_line(worker.ip)
    entry += field("Last share", last_seen(worker.last_hash))
    entry += "\n<b><u>Shares:</u></b>"
    entry += (
        f"\n{constants.RIGHTWARDS_ARROW} <b>Accepted:</b> {worker.accepted} | "
        f"<b>Rejected:</b> {worker.rejected} | "
        f"<b>Invalid:</b> {worker.invalid}"
    )
    if worker.hashes:
        entry += field("Total hashes", f"{worker.hashes:,}")
    return entry


def _section_blocks(title: str, status: str, entries: list[str], empty: str) -> list[Block]:
    """A headline plus entries, as blocks. The headline rides with the first
    entry so a section title is never left alone at the bottom of a message."""
    head = headline(title, status)
    if not entries:
        return [Block(f"{head}\n{empty}", title, opens_section=True)]
    blocks = [Block(f"{head}\n\n{entries[0]}", title, opens_section=True)]
    blocks += [Block(entry, title) for entry in entries[1:]]
    return blocks


def active_miner_blocks(miners: list[Miner] | None) -> list[Block]:
    count = len(miners) if miners else 0
    dot = constants.GREEN_CIRCLE if count else constants.RED_CIRCLE
    if miners is None:
        return _section_blocks(ACTIVE_SECTION, dot, [], constants.ERROR_CONNECTION)
    return _section_blocks(
        ACTIVE_SECTION,
        dot,
        [_active_miner_entry(miner) for miner in miners],
        "No active miners.",
    )


def offline_worker_blocks(workers: list[WorkerStats] | None) -> list[Block]:
    # Always red. The dot labels the section — this is the "down" list — and
    # does not report a status. A green dot on "Offline Miners" read as if the
    # offline rigs were fine, so it no longer changes with the contents.
    dot = constants.RED_CIRCLE
    if workers is None:
        return _section_blocks(OFFLINE_SECTION, dot, [], constants.ERROR_CONNECTION)
    offline = sorted(
        (worker for worker in workers if not worker.is_online),
        key=lambda worker: worker.accepted,
        reverse=True,
    )
    return _section_blocks(
        OFFLINE_SECTION,
        dot,
        [_offline_worker_entry(worker) for worker in offline],
        "No offline miners.",
    )


def _join(blocks: list[Block]) -> str:
    return "\n\n".join(block.text for block in blocks)


def active_miners(miners: list[Miner] | None) -> str:
    """Body of the active section of /miners, as one string."""
    return _join(active_miner_blocks(miners))


def offline_workers(workers: list[WorkerStats] | None) -> str:
    """Body of the offline section of /miners, as one string."""
    return _join(offline_worker_blocks(workers))


def rig_summary(
    summary: RigSummary | None,
    *,
    uptime_secs: float | None,
    free_disk_gib: float | None,
    cpu_temp: float | None,
    cpu_sensor: str | None = None,
    vrm_temp: float | None = None,
    vrm_sensor: str | None = None,
) -> str:
    """Body of the /s command."""
    message = headline("Rig Summary")
    if summary is None:
        return message + "\n" + constants.ERROR_CONNECTION

    message += field("ID", summary.proxy_id)
    message += field("Worker ID", summary.worker_id)
    message += field("Proxy Uptime", format_duration(summary.uptime_secs))
    message += field("Version", summary.version)

    message += "\n<b><u>Miners:</u></b>"
    message += (
        f"\n{constants.RIGHTWARDS_ARROW} <b>Active:</b> {summary.miners_now} | "
        f"<b>Peak:</b> {summary.miners_max}"
    )
    message += "\n<b><u>Shares:</u></b>"
    message += (
        f"\n{constants.RIGHTWARDS_ARROW} <b>Accepted:</b> {summary.accepted} | "
        f"<b>Rejected:</b> {summary.rejected} | "
        f"<b>Invalid:</b> {summary.invalid} | "
        f"<b>Expired:</b> {summary.expired}"
    )
    message += "\n<b><u>Hashrate:</u></b>" + hashrate_line(summary)

    message += "\n\n" + headline("Rig Performance")
    message += field("Windows Uptime", format_duration(uptime_secs) if uptime_secs else "N/A")
    disk = f"{free_disk_gib} GB" if free_disk_gib is not None else "N/A"
    message += field("Free Disk Space", disk)
    message += "\n<b><u>Temperature:</u></b>"
    message += f"\n{constants.RIGHTWARDS_ARROW} <b>CPU:</b> {temperature_badge(cpu_temp)}"
    if cpu_sensor:
        message += f" <i>({esc(cpu_sensor)})</i>"
    if vrm_temp is not None or vrm_sensor:
        message += f"\n{constants.RIGHTWARDS_ARROW} <b>VRM MOS:</b> {vrm_badge(vrm_temp)}"
        if vrm_sensor:
            message += f" <i>({esc(vrm_sensor)})</i>"
    message += "\n<b><u>Memory:</u></b>"
    message += (
        f"\n{constants.RIGHTWARDS_ARROW} <b>Free:</b> {bytes_to_gib(summary.memory_free)} GB | "
        f"<b>Total:</b> {bytes_to_gib(summary.memory_total)} GB"
    )
    return message


def moneroocean_stats(
    overall: dict[str, str], per_miner: list[dict[str, str]]
) -> str:
    """Body of the /stats command."""
    message = headline("MoneroOcean Statistics")
    if not overall:
        return message + "\nOverall statistics are not available."

    for label, value in overall.items():
        message += field(label, value)

    if per_miner:
        message += "\n\n" + headline("Per Miner")
        for stats in per_miner:
            message += "\n"
            for label, value in stats.items():
                message += field(label, value)
    return message


def help_text(version: str) -> str:
    """Body of /start.

    Mirrors the Telegram menu: ten commands, with the shortcuts listed
    separately so the main list stays readable.
    """
    return (
        f"{headline('RigMon')}\n"
        "\n<b>/health</b> — is everything OK"
        "\n<b>/miners</b> — active and offline miners"
        "\n<b>/rig</b> — node status and rig performance"
        "\n<b>/earnings</b> — payouts, estimates and pool stats"
        "\n<b>/proc</b> — start, stop and restart processes"
        "\n<b>/watcher</b> — miner up/down monitoring"
        "\n<b>/updater</b> — update or roll back software"
        "\n<b>/settings</b> — API access, alerts, intervals"
        "\n<b>/power</b> — shut down or restart the rig"
        "\n<b>/debug</b> — log, sensors, reset state"
        "\n\n<b><u>Shortcuts</u></b> (not in the menu)"
        "\n<code>/n</code> node · <code>/s</code> rig · <code>/a</code> active · "
        "<code>/o</code> offline · <code>/stats</code> pool"
        "\n<code>/home</code> every screen as buttons · <code>/keyboard</code> quick "
        "buttons on, <code>/keyboard off</code> to hide them"
        "\n<code>/live</code> pins a status that updates itself · <code>/live off</code>"
        "\n<code>/forecast</code> earnings estimate · <code>/forecast 5.325</code> "
        "when you reach 5.325 XMR"
        "\n<code>/watch NAME</code> and <code>/unwatch NAME</code> edit the watch list"
        "\n<code>/interval watcher 180</code> sets any interval the buttons omit"
        "\n<code>/log 50</code> tails more lines"
        f"\n\n<b>Version:</b> {esc(version)}"
    )


def earnings(record) -> str:
    """Body of the /earnings command."""
    message = headline("Earnings")
    if record is None:
        return message + "\nMoneroOcean statistics are not available."

    price = f"{record.price_eur}€" if record.has_price else "N/A"
    message += field("XMR Price", price)

    message += "\n\n<b><u>Balance:</u></b>"
    message += _xmr_line("Unpaid", record.due_xmr, record)
    message += _xmr_line("Paid out", record.paid_xmr, record)
    message += _xmr_line("Lifetime total", record.total_xmr, record)
    message += field("Payouts", record.payout_count)

    if record.pay_hashrate:
        message += field("Pay hashrate", f"{round(record.pay_hashrate / 1000, 2)} kH/s")

    if record.daily_xmr is not None:
        message += "\n\n<b><u>Estimated income:</u></b>"
        message += _xmr_line("Per day", record.daily_xmr, record)
        message += _xmr_line("Per month", record.monthly_xmr, record)
        message += (
            "\n\n<i>Estimates extrapolate from realised earnings so far. They "
            "assume the current hashrate and network difficulty hold.</i>"
        )
    else:
        message += (
            "\n\n<i>Not enough history from the pool to project income yet. "
            "/forecast estimates it from your hashrate instead.</i>"
        )
    return message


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
) -> str:
    """The pinned live status: everything important, small enough to glance at.

    The dot is red when nothing is mining or the proxy cannot be reached,
    orange when something needs a look (a rig down in the last 24 hours, the
    node not synced or unreachable), and green otherwise.
    """
    up = [worker for worker in workers or [] if worker.is_online]
    down = recently_down(workers, now)

    if summary is None or (workers is not None and not up):
        dot = constants.RED_CIRCLE
    elif down or node is None or node.synchronized is False:
        dot = constants.ORANGE_CIRCLE
    else:
        dot = constants.GREEN_CIRCLE

    message = headline("Live status", dot)

    if summary is None:
        message += f"\n<b>Hashrate:</b> {esc(constants.ERROR_CONNECTION)}"
    else:
        message += (
            f"\n<b>Hashrate:</b> {summary.hashrate_1m} kH/s "
            f"· 1h {summary.hashrate_1h} · 24h {summary.hashrate_24h}"
        )

    if workers is None:
        message += "\n<b>Rigs:</b> unknown"
    else:
        message += f"\n<b>Rigs:</b> {len(up)} up · {len(down)} down"
        if down:
            import time

            clock = time.time() if now is None else now
            names = [
                f"{worker.name} ({ago(clock - (_last_share_secs(worker) or clock))})"
                for worker in down[:LIVE_DOWN_NAMES_SHOWN]
            ]
            more = len(down) - len(names)
            listed = ", ".join(names) + (f" +{more} more" if more else "")
            message += f"\n{constants.RIGHTWARDS_ARROW} Down: {esc(listed)}"

    temperature = f"\n<b>CPU:</b> {temperature_badge(cpu_c)}"
    if vrm_c is not None:
        temperature += f" · <b>VRM:</b> {vrm_badge(vrm_c)}"
    message += temperature

    if node is None:
        message += "\n<b>Node:</b> unreachable"
    elif node.synchronized is False:
        message += f"\n<b>Node:</b> not synced (height {esc(node.height)})"
    else:
        height = f"{node.height:,}" if isinstance(node.height, int) else esc(node.height)
        message += f"\n<b>Node:</b> synced at {height}"

    if unpaid_xmr is not None:
        message += f"\n<b>Unpaid:</b> {esc(_with_eur(unpaid_xmr, price_eur))}"
    if price_eur is not None:
        message += f"\n<b>XMR:</b> {price_eur:,.2f}€"
    return message


def _xmr(amount: float) -> str:
    """XMR with sensible precision: small rates need more digits."""
    if amount < 0.01:
        return f"{amount:.6f} XMR"
    if amount < 10:
        return f"{amount:.4f} XMR"
    return f"{amount:,.2f} XMR"


def _with_eur(amount: float, price_eur: float | None) -> str:
    if price_eur is None:
        return _xmr(amount)
    return f"{_xmr(amount)} (≈ {amount * price_eur:,.2f}€)"


_RATE_SOURCES = {
    "proxy": "your {hashrate} (24h average, xmrig-proxy) at network difficulty {difficulty}",
    "pool": "the pool's reported {hashrate} at network difficulty {difficulty}",
    "realised": "what the pool has credited you so far",
}


def _difficulty(value: int | None) -> str:
    if not value:
        return "unknown"
    for unit, size in (("T", 10**12), ("G", 10**9), ("M", 10**6)):
        if value >= size:
            return f"{value / size:.1f} {unit}"
    return str(value)


def forecast_message(
    rate,
    price_eur: float | None,
    *,
    goal=None,
    unpaid_xmr: float | None = None,
    now: datetime | None = None,
    difficulty_source: str = "",
    inputs: dict[str, str] | None = None,
) -> str:
    """Body of /forecast, with or without a target amount.

    ``inputs`` describes what was found and missing. It is shown only when
    no rate could be worked out, so the message says why.
    """
    from rigmon.services import forecast as fc

    if rate is None:
        message = verdict(constants.RED_CIRCLE, "No forecast: missing data") + "\n\n"
    else:
        message = verdict(
            constants.GREEN_CIRCLE, f"About {_with_eur(rate.daily_xmr, price_eur)} a day"
        ) + "\n\n"
    message += headline("Forecast")
    if rate is None:
        message += (
            "\n\nNo rate to forecast from. It needs a hashrate (from "
            "xmrig-proxy or the pool) and the network difficulty (from your "
            "node or MoneroOcean), or earnings history from the pool."
        )
        if inputs:
            message += "\n\n<b><u>What was found:</u></b>"
            for name, value in inputs.items():
                symbol = constants.RED_CIRCLE if value.startswith(("missing", "none")) else constants.GREEN_CIRCLE
                message += f"\n{symbol} <b>{esc(name)}:</b> {esc(value)}"
        message += "\n\nCheck /health and /rig."
        return message

    hashrate = f"{rate.hashrate_hs / 1000:.2f} kH/s" if rate.hashrate_hs else "hashrate"
    basis = _RATE_SOURCES.get(rate.source, rate.source).format(
        hashrate=hashrate, difficulty=_difficulty(rate.difficulty)
    )
    if difficulty_source and rate.difficulty:
        basis += f" (difficulty from {difficulty_source})"

    message += field("Per day", _with_eur(rate.daily_xmr, price_eur))
    message += field("Per week", _with_eur(rate.weekly_xmr, price_eur))
    message += field("Per month", _with_eur(rate.monthly_xmr, price_eur))
    message += field("Per year", _with_eur(rate.yearly_xmr, price_eur))
    message += f"\n<i>Based on {esc(basis)}.</i>"

    if goal is not None:
        message += "\n\n<b><u>Target:</u></b> " + esc(_with_eur(goal.amount_xmr, price_eur))
        when = fc.eta(goal.days_to_mine, now)
        line = f"Mining it from now takes {fc.describe_duration(goal.days_to_mine)}"
        if when:
            line += f", around {when.strftime('%d %b %Y')}"
        message += f"\n{constants.RIGHTWARDS_ARROW} {esc(line)}."

        if goal.current_total_xmr is not None:
            total = _xmr(goal.current_total_xmr)
            if goal.days_to_total == 0:
                message += (
                    f"\n{constants.RIGHTWARDS_ARROW} "
                    f"{esc(f'Your total earned ({total}) is already above it.')}"
                )
            else:
                when = fc.eta(goal.days_to_total, now)
                line = (
                    f"Your total earned ({total}) reaches it in "
                    f"{fc.describe_duration(goal.days_to_total)}"
                )
                if when:
                    line += f", around {when.strftime('%d %b %Y')}"
                message += f"\n{constants.RIGHTWARDS_ARROW} {esc(line)}."

    if unpaid_xmr is not None:
        message += field("Unpaid at the pool", _with_eur(unpaid_xmr, price_eur))

    message += (
        "\n\n<i>Estimate. Assumes today's hashrate and difficulty hold, and the "
        "0.6 XMR block reward. Pool and transaction fees are left out. EUR at "
        "today's price.</i>"
    )
    if goal is None:
        message += "\n<i>Add an amount for a target date: /forecast 5.325</i>"
    return message


def payout_message(payout, price_eur: float | None) -> str:
    """The notification sent when MoneroOcean pays out."""
    amount = f"{payout.amount_xmr:.6f} XMR"
    if price_eur is not None:
        amount += f" (≈ {round(payout.amount_xmr * price_eur, 2)}€)"
    message = f"{constants.MONEY_BAG} <b>Payout received: {esc(amount)}</b>"
    if payout.transactions and payout.transactions > 1:
        message += field("Payments in this period", payout.transactions)
    total = f"{payout.total_paid_xmr:.6f} XMR"
    if price_eur is not None:
        total += f" (≈ {round(payout.total_paid_xmr * price_eur, 2)}€)"
    message += field("Total paid", total)
    if payout.payout_number:
        message += field("Payout number", payout.payout_number)
    return message


def _xmr_line(label: str, xmr: float | None, record) -> str:
    """Render an XMR amount with its EUR equivalent when a price is known."""
    if xmr is None:
        return field(label, "N/A")
    eur = record.eur(xmr)
    if eur is None:
        return field(label, f"{xmr} XMR")
    return field(label, f"{xmr} XMR ({eur}€)")


def miners_view(
    miners: list[Miner] | None,
    workers: list[WorkerStats] | None,
    *,
    show_active: bool = True,
    show_offline: bool = True,
) -> str:
    """Combined body for /miners, and for the /a and /o shortcuts.

    One function drives all three so the two shortcuts cannot drift from the
    merged view. Handlers send :func:`miners_messages` instead, which splits
    between miners; this single-string form is for inspection and tests.
    """
    return _join(_miners_blocks(miners, workers, show_active, show_offline))


def _miners_blocks(miners, workers, show_active: bool, show_offline: bool) -> list[Block]:
    # The verdict line opens every miner view, so /a and /o answer "is
    # everything mining?" first too.
    blocks: list[Block] = [Block(fleet_verdict(workers), opens_section=True)]
    if show_active:
        blocks += active_miner_blocks(miners)
    if show_offline:
        blocks += offline_worker_blocks(workers)
    return blocks


def miners_messages(
    miners: list[Miner] | None,
    workers: list[WorkerStats] | None,
    *,
    show_active: bool = True,
    show_offline: bool = True,
) -> list[str]:
    """/miners as ready-to-send messages, split only between miners.

    Each message stays under Telegram's character limit and under its
    formatting-entity limit, so every miner is formatted and arrives whole,
    however many there are.
    """
    return pack_blocks(_miners_blocks(miners, workers, show_active, show_offline))


def rig_view(
    info: NodeInfo | None,
    price_eur: float | None,
    summary: RigSummary | None,
    *,
    uptime_secs: float | None,
    free_disk_gib: float | None,
    cpu_temp: float | None,
    cpu_sensor: str | None = None,
    vrm_temp: float | None = None,
    vrm_sensor: str | None = None,
    show_node: bool = True,
    show_rig: bool = True,
) -> str:
    """Combined body for /rig, and for the /n and /s shortcuts."""
    sections: list[str] = [
        rig_verdict(info, summary, cpu_temp, show_node=show_node, show_rig=show_rig)
    ]
    if show_node:
        sections.append(node_info(info, price_eur))
    if show_rig:
        sections.append(
            rig_summary(
                summary,
                uptime_secs=uptime_secs,
                free_disk_gib=free_disk_gib,
                cpu_temp=cpu_temp,
                cpu_sensor=cpu_sensor,
                vrm_temp=vrm_temp,
                vrm_sensor=vrm_sensor,
            )
        )
    return "\n\n".join(sections)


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
            worse(constants.ORANGE_CIRCLE)
            problems.append("node is not synced")
        else:
            fine.append("Node synced")

    if show_rig:
        if summary is None:
            worse(constants.RED_CIRCLE)
            problems.append("xmrig-proxy is not answering")
        else:
            fine.append(f"{summary.hashrate_1m:.2f} kH/s")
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


def earnings_verdict(record) -> str:
    """'🟢 Unpaid 0.0123 XMR (≈ 1.85€) · 1.5000 XMR paid so far'."""
    if record is None:
        return verdict(constants.RED_CIRCLE, "Pool statistics are not available")
    price = record.price_eur if record.has_price else None
    text = f"Unpaid {_with_eur(record.due_xmr, price)} · {_xmr(record.paid_xmr)} paid so far"
    return verdict(constants.GREEN_CIRCLE, text)


def earnings_view(
    record,
    overall: dict[str, str],
    per_miner: list[dict[str, str]],
    *,
    show_money: bool = True,
    show_pool: bool = True,
) -> str:
    """Combined body for /earnings, and for the /stats shortcut."""
    sections: list[str] = []
    if show_money:
        sections.append(earnings_verdict(record))
    if show_money:
        sections.append(earnings(record))
    if show_pool:
        sections.append(moneroocean_stats(overall, per_miner))
    return "\n\n".join(sections)
