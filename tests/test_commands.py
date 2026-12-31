"""Command surface tests.

The set had grown to 24 top-level commands by accretion. These pin the
consolidated shape so it cannot drift back: ten in Telegram's menu, everything
else registered but hidden.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from rigmon.bot import app, keyboards

MENU_NAMES = {name for name, _, _ in app.MENU_COMMANDS}
HIDDEN_NAMES = {name for name, _, _ in app.HIDDEN_COMMANDS}
ALL_NAMES = {name for name, _, _ in app.COMMANDS}


def test_menu_stays_small():
    """A phone menu you have to scroll is a menu you stop reading."""
    assert len(app.MENU_COMMANDS) <= 13


def test_every_menu_command_has_a_description():
    for name, _, description in app.MENU_COMMANDS:
        assert description, f"/{name} would appear in the menu with no label"


def test_hidden_commands_have_no_description():
    """An empty description is what keeps a command out of the menu."""
    for name, _, description in app.HIDDEN_COMMANDS:
        assert description == "", f"/{name} would leak into the menu"


def test_no_command_is_registered_twice():
    names = [name for name, _, _ in app.COMMANDS]
    assert len(names) == len(set(names))


def test_menu_and_hidden_sets_are_disjoint():
    assert MENU_NAMES.isdisjoint(HIDDEN_NAMES)


def test_every_command_has_a_callable():
    for name, handler, _ in app.COMMANDS:
        assert callable(handler), f"/{name} has no handler"


@pytest.mark.parametrize(
    "name",
    ["health", "miners", "rig", "earnings", "forecast", "history", "live", "proc", "watcher", "updater",
     "settings", "power", "debug"],
)
def test_expected_commands_are_in_the_menu(name):
    assert name in MENU_NAMES


@pytest.mark.parametrize("name", ["n", "a", "o", "s"])
def test_single_letter_shortcuts_still_work_but_stay_hidden(name):
    """Fast to type on a phone; noise in a menu."""
    assert name in HIDDEN_NAMES
    assert name not in MENU_NAMES


@pytest.mark.parametrize(
    "name",
    ["api", "alerts", "interval", "log", "cancel_power"],
)
def test_superseded_commands_still_resolve(name):
    """Merging must not break an existing habit or a link in the docs."""
    assert name in HIDDEN_NAMES


@pytest.mark.parametrize("name", ["home", "keyboard"])
def test_navigation_commands_are_registered_but_hidden(name):
    """Home is a button everywhere; these are listed in /help."""
    assert name in HIDDEN_NAMES


@pytest.mark.parametrize("name", ["watch", "unwatch"])
def test_watch_list_editing_stays_a_typed_command(name):
    """Adding a miner needs a name, which a button cannot supply."""
    assert name in ALL_NAMES


def test_destructive_commands_are_not_one_tap_from_the_menu():
    """/power opens a menu; no command cuts power by itself."""
    assert "power" in MENU_NAMES
    assert ALL_NAMES.isdisjoint({"turn_off_rig", "restart_rig"})


@pytest.mark.parametrize("name", ["stats", "rollback", "sensors", "resetstate"])
def test_removed_duplicates_stay_removed(name):
    """Each is a button in /updater or /debug, or a part of /earnings."""
    assert name not in ALL_NAMES


# --- Keyboards --------------------------------------------------------------

def _labels(markup) -> list[str]:
    return [button.text for row in markup.inline_keyboard for button in row]


def _callbacks(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard for button in row]


def test_settings_menu_covers_the_three_merged_commands():
    labels = " ".join(_labels(keyboards.settings_menu())).lower()
    assert "api" in labels
    assert "alert" in labels
    assert "interval" in labels


def test_power_menu_offers_both_actions_and_an_abort():
    labels = " ".join(_labels(keyboards.power_menu())).lower()
    assert "restart" in labels
    assert "shut down" in labels
    assert "abort" in labels


def test_power_menu_buttons_only_ask_never_execute():
    """Every power button routes to a confirmation, not to an action."""
    for data in _callbacks(keyboards.power_menu()):
        assert data == "home:menu" or data.split(":")[1] in {"ask", "abort"}, data


def test_power_confirmation_carries_a_token():
    data = _callbacks(keyboards.power_confirm("off", "tok123"))[0]
    assert data == "pwr:off:tok123"


def test_debug_menu_covers_the_three_merged_commands():
    labels = " ".join(_labels(keyboards.debug_menu())).lower()
    assert "log" in labels
    assert "sensor" in labels
    assert "reset" in labels


def test_state_reset_is_behind_a_confirmation():
    for data in _callbacks(keyboards.debug_menu()):
        assert not data.endswith(":reset"), "reset must go through askreset first"


def test_interval_presets_are_reasonable():
    assert keyboards.INTERVAL_PRESETS == (60, 120, 300, 600)


def test_interval_preset_callbacks_encode_job_and_value():
    data = _callbacks(keyboards.interval_presets_menu("watcher"))
    assert "set:setint:watcher:60" in data


def test_every_keyboard_callback_fits_telegrams_limit():
    """Telegram caps callback_data at 64 bytes."""
    markups = [
        keyboards.settings_menu(),
        keyboards.interval_jobs_menu(),
        keyboards.interval_presets_menu("watcher"),
        keyboards.power_menu(),
        keyboards.power_confirm("off", "a" * 12),
        keyboards.debug_menu(),
        keyboards.debug_reset_confirm(),
        keyboards.updater_menu(),
        keyboards.rollback_menu(("xmrig", "p2pool")),
        keyboards.proc_menu({"xmrig": True, "p2pool": False}),
        keyboards.api_menu(currently_closed=True),
        keyboards.watcher_menu(currently_active=False),
    ]
    for markup in markups:
        for data in _callbacks(markup):
            assert len(data.encode()) <= 64, data


def test_every_callback_namespace_has_a_registered_handler():
    """A button whose namespace nothing handles is a dead button."""
    registered = {
        keyboards.NS_API,
        keyboards.NS_POWER,
        keyboards.NS_UPDATER,
        keyboards.NS_WATCHER,
        keyboards.NS_PROC,
        keyboards.NS_ROLLBACK,
        keyboards.NS_SETTINGS,
        keyboards.NS_DEBUG,
        keyboards.NS_VIEW,
        keyboards.NS_WALLETS,
        keyboards.NS_LIVE,
        keyboards.NS_HOME,
        keyboards.NS_POOL,
    }
    markups = [
        keyboards.refresh_button("miners"),
        keyboards.live_menu(),
        keyboards.home_menu(),
        keyboards.settings_menu(),
        keyboards.power_menu(),
        keyboards.debug_menu(),
        keyboards.updater_menu(),
        keyboards.proc_menu({"xmrig": True}),
    ]
    for markup in markups:
        for data in _callbacks(markup):
            assert data.split(":")[0] in registered, data


def test_nothing_tells_you_to_use_a_removed_command():
    root = Path(__file__).resolve().parent.parent
    removed = r"(?<![\w/.\\>])/(stats|rollback|sensors|resetstate|turn_off_rig|restart_rig)\b(?![/\\])"
    files = [*root.glob("rigmon/**/*.py"), *root.glob("docs/*.md"), *root.glob("*.example")]
    found = [
        f"{path.name}:{number}"
        for path in [*files, root / "README.md"]
        if path.name != "moneroocean.py"  # Its web addresses end in /stats.
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if re.search(removed, line)
    ]
    assert not found
