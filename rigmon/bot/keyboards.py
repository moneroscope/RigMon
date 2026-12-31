"""Inline keyboards and the callback-data scheme.

These replace three near-identical ConversationHandlers whose only job was to
read a typed ``/xmrig`` and dispatch on it. Buttons remove the state machine,
the "invalid command" branch, and the possibility of a user getting stuck
mid-conversation because they never sent ``/cancel``.

Callback data is ``namespace:action[:argument]``. Telegram caps it at 64
bytes, which is ample here. Handlers match on the namespace prefix via
``CallbackQueryHandler(pattern=...)``.
"""

from __future__ import annotations

import hashlib

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup

from rigmon import constants

# Namespaces
NS_UPDATER = "upd"
NS_API = "api"
NS_WATCHER = "wat"
NS_POWER = "pwr"
NS_PROC = "proc"
NS_ROLLBACK = "rb"
NS_SETTINGS = "set"
NS_DEBUG = "dbg"
NS_VIEW = "view"
NS_WALLETS = "wal"
NS_LIVE = "live"
NS_HOME = "home"
NS_POOL = "pool"

CANCEL = "cancel"

UPDATABLE = ("monerod", "p2pool", "xmrig", "xmrig-proxy")


# The last row says where you are: Home under a main menu, Back and Home in a
# submenu, Cancel only where a button would act.


def _cancel_row(namespace: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton("Cancel", callback_data=f"{namespace}:{CANCEL}")]


HOME_LABEL = "🏠 Home"

# (screen, label) for the Home grid, three to a row. The screen names are what
# the buttons carry; handlers/home.py maps them to the commands.
HOME_BUTTONS: tuple[tuple[str, str], ...] = (
    ("miners", "⛏ Miners"),
    ("health", "❤️ Health"),
    ("rig", "🖥 Rig"),
    ("earnings", "💰 Earnings"),
    ("forecast", "📈 Forecast"),
    ("history", "🗓 History"),
    ("live", "📌 Live"),
    ("proc", "⚙️ Programs"),
    ("watcher", "🔔 Watcher"),
    ("updater", "⬆️ Updater"),
    ("settings", "🛠 Settings"),
    ("power", "🔌 Power"),
    ("debug", "🐞 Debug"),
)

# The always-visible keyboard under the message box: the screens you open
# most, one tap from anywhere in the chat.
QUICK_SCREENS: tuple[str, ...] = ("miners", "health", "earnings", "live")


def home_button() -> InlineKeyboardButton:
    return InlineKeyboardButton(HOME_LABEL, callback_data=f"{NS_HOME}:menu")


def _back_row(callback: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton("Back", callback_data=callback), home_button()]


def _refresh(callback: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(f"{constants.REFRESH} Refresh", callback_data=callback)


def _pairs(buttons: list[InlineKeyboardButton]) -> list[list[InlineKeyboardButton]]:
    return [buttons[index : index + 2] for index in range(0, len(buttons), 2)]


def home_menu() -> InlineKeyboardMarkup:
    """The Home grid: every screen, one tap each."""
    buttons = [
        InlineKeyboardButton(label, callback_data=f"{NS_HOME}:{screen}")
        for screen, label in HOME_BUTTONS
    ]
    return InlineKeyboardMarkup(
        [buttons[index : index + 3] for index in range(0, len(buttons), 3)]
    )


def quick_labels() -> dict[str, str]:
    """label -> screen for the always-visible keyboard, plus Home."""
    labels = dict(HOME_BUTTONS)
    mapping = {labels[screen]: screen for screen in QUICK_SCREENS}
    mapping[HOME_LABEL] = "menu"
    return mapping


def quick_keyboard() -> ReplyKeyboardMarkup:
    """The persistent keyboard that replaces the phone keyboard's top row.

    Tapping a button sends its label as a message; the bot matches the exact
    label, so these never collide with a typed miner name.
    """
    labels = list(quick_labels())
    return ReplyKeyboardMarkup(
        [labels[:3], labels[3:]],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Tap a button or type a command",
    )


def refresh_button(view: str) -> InlineKeyboardMarkup:
    """Refresh and Home under a status view such as /miners or /health.

    Refreshing re-renders the same view in the same message, rather than
    sending another copy under it. ``view`` may carry an argument, as in
    ``forecast:5.325``.
    """
    return InlineKeyboardMarkup([[_refresh(f"{NS_VIEW}:{view}"), home_button()]])


def history_menu(days: int) -> InlineKeyboardMarkup:
    """The two periods of /history, then Refresh and Home."""
    periods = [
        InlineKeyboardButton(f"{period} days", callback_data=f"{NS_VIEW}:history:{period}")
        for period in (7, 30)
    ]
    return InlineKeyboardMarkup([periods, [_refresh(f"{NS_VIEW}:history:{days}"), home_button()]])


def miners_buttons(view: str, *, wallets: bool) -> InlineKeyboardMarkup:
    """Refresh and Home, with one button for every full wallet address."""
    rows = list(refresh_button(view).inline_keyboard)
    if wallets:
        button = InlineKeyboardButton("Full wallets", callback_data=f"{NS_WALLETS}:{view}")
        rows.insert(0, (button,))
    return InlineKeyboardMarkup(rows)


def live_menu() -> InlineKeyboardMarkup:
    """Buttons under the pinned live status."""
    return InlineKeyboardMarkup(
        [[
            _refresh(f"{NS_LIVE}:refresh"),
            InlineKeyboardButton("Stop", callback_data=f"{NS_LIVE}:stop"),
        ]]
    )


def updater_menu(
    available: tuple[str, ...] = UPDATABLE, restorable: tuple[str, ...] = ()
) -> InlineKeyboardMarkup:
    """Software selection for /updater.

    Roll back appears only when a previous version actually exists.
    """
    buttons = [
        InlineKeyboardButton(name, callback_data=f"{NS_UPDATER}:select:{name}")
        for name in available
    ]
    last = [home_button()]
    if restorable:
        last.insert(0, InlineKeyboardButton(
            "Roll back", callback_data=f"{NS_UPDATER}:rollback"
        ))
    return InlineKeyboardMarkup([*_pairs(buttons), last])


def updater_confirm(software: str, version: str = "") -> InlineKeyboardMarkup:
    """Confirmation step for an update, which restarts mining processes.

    The version goes on the button so the destructive action names exactly what
    it will install.
    """
    label = f"Update to {version}" if version else f"Update {software}"
    if len(label) > 30:
        label = f"Update {software}"
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(label, callback_data=f"{NS_UPDATER}:run:{software}")],
            _cancel_row(NS_UPDATER),
        ]
    )


def api_menu(*, currently_closed: bool) -> InlineKeyboardMarkup:
    """Toggle for the xmrig-proxy API bind address."""
    if currently_closed:
        action = InlineKeyboardButton("Open API", callback_data=f"{NS_API}:open")
    else:
        action = InlineKeyboardButton("Close API", callback_data=f"{NS_API}:close")
    return InlineKeyboardMarkup([[action], _back_row(f"{NS_SETTINGS}:menu")])


def settings_back() -> InlineKeyboardMarkup:
    """Under a settings screen that only shows something."""
    return InlineKeyboardMarkup([_back_row(f"{NS_SETTINGS}:menu")])


def pool_approve(fingerprint: str) -> InlineKeyboardMarkup:
    """Under a wallet alert. Carries which change is being approved, so an old
    button cannot approve a newer one."""
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(
            "I made this change", callback_data=f"{NS_POOL}:approve:{fingerprint}"
        )]]
    )


def watch_key(name: str) -> str:
    """Short, stable, callback-safe identifier for a watched miner name."""
    return hashlib.sha1(name.encode("utf-8"), usedforsecurity=False).hexdigest()[:10]


def watcher_menu(*, currently_active: bool, has_miners: bool = False) -> InlineKeyboardMarkup:
    """Turn monitoring on or off, and add or remove a miner."""
    toggle = (
        InlineKeyboardButton("Turn off", callback_data=f"{NS_WATCHER}:disable")
        if currently_active
        else InlineKeyboardButton("Turn on", callback_data=f"{NS_WATCHER}:enable")
    )
    rows = [[toggle, InlineKeyboardButton("Add miner", callback_data=f"{NS_WATCHER}:add")]]
    if has_miners:
        rows.append([InlineKeyboardButton(
            "Remove a miner", callback_data=f"{NS_WATCHER}:remove"
        )])
    rows.append([_refresh(f"{NS_WATCHER}:menu"), home_button()])
    return InlineKeyboardMarkup(rows)


def watcher_remove_menu(watched: tuple[str, ...]) -> InlineKeyboardMarkup:
    """One button per monitored miner; pressing it removes that miner.

    The buttons carry a hash of the name rather than the name itself:
    callback_data is capped at 64 bytes and a name could be long or contain a
    colon, the field separator. Not an index either: a button drawn before the
    list changed would remove whichever miner had moved into that position.
    """
    rows = []
    for name in watched:
        label = name if len(name) <= 24 else name[:23] + "\u2026"
        rows.append([InlineKeyboardButton(
            f"Remove {label}", callback_data=f"{NS_WATCHER}:rm:{watch_key(name)}"
        )])
    rows.append(_back_row(f"{NS_WATCHER}:menu"))
    return InlineKeyboardMarkup(rows)


def watcher_add_cancel() -> InlineKeyboardMarkup:
    """Shown while waiting for the operator to type a miner name."""
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("Cancel", callback_data=f"{NS_WATCHER}:{CANCEL}")
    ]])


def power_confirm(action: str, token: str) -> InlineKeyboardMarkup:
    """Two-step confirmation for shutdown and restart.

    An old command shut the machine down thirty seconds after a
    single keystroke, with no way to change your mind short of a second
    command. The token is checked against ``user_data`` and expires, so a
    stale button from an old message does nothing.
    """
    label = "Shut down" if action == "off" else "Restart"
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(
                f"Yes, {label.lower()} the rig",
                callback_data=f"{NS_POWER}:{action}:{token}",
            )],
            _cancel_row(NS_POWER),
        ]
    )


def power_force(action: str, token: str) -> InlineKeyboardMarkup:
    """Offered when monerod did not stop: the only way past a hung node."""
    label = "Shut down" if action == "off" else "Restart"
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(
                f"{label} anyway",
                callback_data=f"{NS_POWER}:{action}:{token}:{FORCE}",
            )],
            _cancel_row(NS_POWER),
        ]
    )


FORCE = "force"

# monerod and p2pool under one launch script; see services/node.py.
NODE = "node"
NODE_LABEL = "monerod + p2pool"
NODE_PROGRAMS = ("p2pool", "monerod")


def proc_menu(
    statuses: dict[str, bool], *, node_as_unit: bool = False
) -> InlineKeyboardMarkup:
    """One row per program: stop if running, start if not, plus restart.

    The buttons offered depend on current state, so there is no way to ask for
    an action that makes no sense — no "start" on something already running.

    With ``node_as_unit``, monerod and p2pool share one row, because their
    launch script stops one when the other goes.
    """
    entries = [(name, name, running) for name, running in statuses.items()]
    if node_as_unit:
        node_running = any(statuses.get(name) for name in NODE_PROGRAMS)
        entries = [(NODE, NODE_LABEL, node_running)] + [
            entry for entry in entries if entry[0] not in NODE_PROGRAMS
        ]
    rows: list[list[InlineKeyboardButton]] = []
    for name, label, running in entries:
        if running:
            rows.append(
                [
                    InlineKeyboardButton(
                        f"Stop {label}", callback_data=f"{NS_PROC}:stop:{name}"
                    ),
                    InlineKeyboardButton(
                        "Restart", callback_data=f"{NS_PROC}:restart:{name}"
                    ),
                ]
            )
        else:
            rows.append(
                [InlineKeyboardButton(
                    f"Start {label}", callback_data=f"{NS_PROC}:start:{name}"
                )]
            )
    rows.append([_refresh(f"{NS_PROC}:refresh"), home_button()])
    return InlineKeyboardMarkup(rows)


def rollback_menu(available: tuple[str, ...]) -> InlineKeyboardMarkup:
    """Packages with a stored previous version."""
    buttons = [
        InlineKeyboardButton(name, callback_data=f"{NS_ROLLBACK}:select:{name}")
        for name in available
    ]
    return InlineKeyboardMarkup([*_pairs(buttons), _back_row(f"{NS_UPDATER}:menu")])


def rollback_confirm(software: str) -> InlineKeyboardMarkup:
    """Confirmation step, since rolling back stops and restarts mining."""
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(
                f"Roll back {software}", callback_data=f"{NS_ROLLBACK}:run:{software}"
            )],
            _cancel_row(NS_ROLLBACK),
        ]
    )


# --- Settings ---------------------------------------------------------------
# /api, /alerts and /interval were three top-level commands doing the same kind
# of thing. They live behind one menu now; the old commands still work as
# hidden shortcuts.

INTERVAL_PRESETS: tuple[int, ...] = (60, 120, 300, 600)


def settings_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("API access", callback_data=f"{NS_SETTINGS}:api")],
            [InlineKeyboardButton("Alert thresholds", callback_data=f"{NS_SETTINGS}:alerts")],
            [InlineKeyboardButton("Check intervals", callback_data=f"{NS_SETTINGS}:intervals")],
            [InlineKeyboardButton("Reports", callback_data=f"{NS_SETTINGS}:reports")],
            [home_button()],
        ]
    )


def reports_menu(*, internet: bool, weekly: bool, day: int) -> InlineKeyboardMarkup:
    """Switches for the reports. The chosen day carries a dot."""

    def button(label: str, action: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(label, callback_data=f"{NS_SETTINGS}:rep:{action}")

    rows = [
        [button(f"Turn internet outages {'off' if internet else 'on'}", f"internet:{int(not internet)}")],
        [button(f"Turn weekly summary {'off' if weekly else 'on'}", f"weekly:{int(not weekly)}")],
    ]
    if weekly:
        days = [
            button(f"{constants.BULLET} {name}" if index == day else name, f"day:{index}")
            for index, name in enumerate(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"))
        ]
        rows += [days[:4], days[4:]]
    rows += [[button("Send a summary now", "now")], _back_row(f"{NS_SETTINGS}:menu")]
    return InlineKeyboardMarkup(rows)


def interval_jobs_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Miners", callback_data=f"{NS_SETTINGS}:int:watcher"),
                InlineKeyboardButton("Alerts", callback_data=f"{NS_SETTINGS}:int:alerts"),
            ],
            _back_row(f"{NS_SETTINGS}:menu"),
        ]
    )


def interval_presets_menu(job: str) -> InlineKeyboardMarkup:
    """Preset intervals. Arbitrary values still go through /interval <job> <n>."""
    buttons = [
        InlineKeyboardButton(
            f"{seconds // 60} min", callback_data=f"{NS_SETTINGS}:setint:{job}:{seconds}"
        )
        for seconds in INTERVAL_PRESETS
    ]
    return InlineKeyboardMarkup([*_pairs(buttons), _back_row(f"{NS_SETTINGS}:intervals")])


# --- Power ------------------------------------------------------------------

def power_menu() -> InlineKeyboardMarkup:
    """Entry point for shutdown, restart and aborting a pending one."""
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("Restart rig", callback_data=f"{NS_POWER}:ask:restart")],
            [InlineKeyboardButton("Shut down rig", callback_data=f"{NS_POWER}:ask:off")],
            [InlineKeyboardButton("Abort pending", callback_data=f"{NS_POWER}:abort")],
            [home_button()],
        ]
    )


# --- Debug ------------------------------------------------------------------

def debug_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("Recent log", callback_data=f"{NS_DEBUG}:log")],
            [InlineKeyboardButton("Sensors", callback_data=f"{NS_DEBUG}:sensors")],
            [InlineKeyboardButton("Reset saved state", callback_data=f"{NS_DEBUG}:askreset")],
            [home_button()],
        ]
    )


def debug_reset_confirm() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("Yes, reset state", callback_data=f"{NS_DEBUG}:reset")],
            [InlineKeyboardButton("Cancel", callback_data=f"{NS_DEBUG}:menu")],
        ]
    )
