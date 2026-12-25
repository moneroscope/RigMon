"""Static values: API endpoints, HTML entities, price sources.

The old ``constants.py`` stored its field mappings as JSON *strings* that were
re-parsed with ``json.loads()`` on every call — once per field per miner in the
hot path. They are plain dicts now.
"""

from __future__ import annotations

from typing import Final

# --- xmrig-proxy / monerod endpoints ---------------------------------------
INFO_ENDPOINT: Final = "/get_info"
WORKERS_ENDPOINT: Final = "/1/workers"
MINERS_ENDPOINT: Final = "/1/miners"
SUMMARY_ENDPOINT: Final = "/2/summary"
CONFIG_ENDPOINT: Final = "/2/config"

LOCALHOST_IP: Final = "127.0.0.1"
ANY_IP: Final = "0.0.0.0"

# --- Telegram --------------------------------------------------------------
# Telegram's documented per-message limit.
MAX_MESSAGE_CHARS: Final = 4096
# What we actually split to. The margin covers wrapper tags added after a split
# (a <pre> block, for example) and any entity expansion, so a chunk that fits
# our limit still fits Telegram's after formatting.
SAFE_MESSAGE_CHARS: Final = 3800
# Telegram applies at most 100 formatting entities per message (each <b>, <u>,
# <i>, <a>, <code>, <pre> counts, and <u><b> counts twice). Beyond that the
# text still arrives but renders as plain text, which is why /miners lost its
# formatting from roughly the sixth miner onward. Split below it, with margin
# for a continuation label.
MAX_MESSAGE_ENTITIES: Final = 100
SAFE_MESSAGE_ENTITIES: Final = 90

# --- Symbols used in messages and button labels -----------------------------
# Literal Unicode, not HTML numeric entities. Entities broke in two ways:
#
#   * Message bodies pass dynamic values through html.escape(), which turns
#     "&" into "&amp;", so "&#176;C" reached Telegram as literal text rather
#     than a degree sign.
#   * Inline keyboard labels are plain text. Telegram never parses entities
#     there, so a button reading "Disable watcher &#128308;" showed exactly
#     that.
#
# Real characters survive escaping untouched and render identically in both
# places. Keep it that way: do not reintroduce "&#...;" here.
RIGHTWARDS_ARROW: Final = "\u2192"          # →
ARROWHEAD: Final = "\u27a4"                 # ➤
BULLET: Final = "\u2022"                    # •
CELSIUS: Final = "\u00b0C"                  # °C
GREEN_CIRCLE: Final = "\U0001f7e2"          # 🟢
ORANGE_CIRCLE: Final = "\U0001f7e0"         # 🟠
RED_CIRCLE: Final = "\U0001f534"            # 🔴
BLACK_CIRCLE: Final = "\u26ab"              # ⚫
CHECK_MARK: Final = "\u2705"                # ✅
CROSS_MARK: Final = "\u274c"                # ❌
REFRESH: Final = "\U0001f504"               # refresh arrows
MONEY_BAG: Final = "\U0001f4b0"             # money bag

BOOL_SYMBOL: Final[dict[bool, str]] = {True: CHECK_MARK, False: CROSS_MARK}

# --- Field name mappings ----------------------------------------------------
NODE_INFO_LABELS: Final[dict[str, str]] = {
    "adjusted_time": "Time (UTC)",
    "height": "Height",
    "mainnet": "Mainnet",
    "restricted": "Restricted",
    "status": "Status",
    "synchronized": "Synchronized",
}

MINER_INFO_LABELS: Final[dict[str, str]] = {
    "ip": "IP Address",
    "miner_id": "ID",
    "user": "User",
    "rig_id": "Rig ID",
    "state": "State",
    "agent": "Version",
}

# --- Temperature badge thresholds (degrees Celsius) -------------------------
# Green at or below GOOD_MAX, orange up to WARN_MAX, red above.
CPU_TEMP_GOOD_MAX: Final = 68.0
CPU_TEMP_WARN_MAX: Final = 76.0

# VRM MOSFETs run hotter than the die by design; 70C on a VRM is unremarkable
# where it would be notable on a CPU.
VRM_TEMP_GOOD_MAX: Final = 80.0
VRM_TEMP_WARN_MAX: Final = 95.0

# --- Monero price sources, tried in order -----------------------------------
XMR_PRICE_SOURCES: Final[tuple[tuple[str, str], ...]] = (
    ("coingecko", "https://api.coingecko.com/api/v3/simple/price?ids=monero&vs_currencies=eur"),
    ("cryptocompare", "https://min-api.cryptocompare.com/data/price?fsym=XMR&tsyms=EUR"),
)

# --- MoneroOcean statistic formatting ---------------------------------------
ATOMIC_UNITS_PER_XMR: Final = 1_000_000_000_000

MONEROOCEAN_FIELDS: Final[tuple[dict[str, object], ...]] = (
    {"key": "identifer", "label": "Miner Name", "divisor": None, "round": None, "unit": None},
    {"key": "amtPaid", "label": "XMR Paid", "divisor": ATOMIC_UNITS_PER_XMR, "round": 6, "unit": "XMR"},
    {"key": "amtDue", "label": "XMR Total Due", "divisor": ATOMIC_UNITS_PER_XMR, "round": 6, "unit": "XMR"},
    {"key": "txnCount", "label": "Total Payouts (Tx)", "divisor": None, "round": None, "unit": None},
    {"key": "hash2", "label": "Pay Hashrate", "divisor": 1000, "round": 2, "unit": "KH/s"},
    {"key": "hash", "label": "Raw Hashrate", "divisor": 1000, "round": 2, "unit": "KH/s"},
    {"key": "validShares", "label": "Valid Shares", "divisor": None, "round": None, "unit": None},
    {"key": "invalidShares", "label": "Invalid Shares", "divisor": None, "round": None, "unit": None},
)

# --- User-facing error text -------------------------------------------------
ERROR_CONNECTION: Final = (
    "Request failed. Check that the endpoint URL, port and bearer token are correct."
)
