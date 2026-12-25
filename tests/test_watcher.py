"""Watcher state-machine tests.

The up/down logic is pure, so it is testable without a bot or a network.
"""

from __future__ import annotations

from rigmon.bot.handlers import watcher
from rigmon.domain.models import Miner


def make_miner(user: str = "", rig_id: str = "") -> Miner:
    return Miner(user=user, rig_id=rig_id)


def test_active_names_collects_user_and_rig_id():
    miners = [make_miner(user="wallet.a", rig_id="rig-a"), make_miner(user="wallet.b")]
    assert watcher.active_names(miners) == {"wallet.a", "rig-a", "wallet.b"}


def test_active_names_filters_difficulty_pseudo_names():
    """The proxy reports 'x+NNNN' entries that are difficulty, not rigs."""
    miners = [make_miner(user="x+500000", rig_id="rig-a")]
    assert watcher.active_names(miners) == {"rig-a"}


def test_active_names_drops_empty_values():
    assert watcher.active_names([make_miner(user="", rig_id="")]) == set()


def test_diff_reports_first_appearance_as_up():
    state = watcher.WatchState()
    up, down = watcher.diff(state, ["rig-a"], {"rig-a"}, now=100.0)
    assert up == ["rig-a"]
    assert down == []
    assert state.online_since["rig-a"] == 100.0


def test_diff_is_idempotent_while_still_up():
    state = watcher.WatchState()
    watcher.diff(state, ["rig-a"], {"rig-a"}, now=100.0)
    up, down = watcher.diff(state, ["rig-a"], {"rig-a"}, now=160.0)
    assert up == []
    assert down == []


def test_diff_reports_disappearance_with_elapsed_time():
    state = watcher.WatchState()
    watcher.diff(state, ["rig-a"], {"rig-a"}, now=100.0)
    up, down = watcher.diff(state, ["rig-a"], set(), now=460.0)
    assert up == []
    assert down == [("rig-a", 360.0)]
    assert "rig-a" not in state.online_since


def test_diff_matches_case_insensitively_but_reports_configured_spelling():
    state = watcher.WatchState()
    up, _ = watcher.diff(state, ["Rig-A"], {"rig-a"}, now=1.0)
    assert up == ["Rig-A"]


def test_diff_never_reports_a_miner_that_was_never_up():
    state = watcher.WatchState()
    up, down = watcher.diff(state, ["rig-a"], set(), now=1.0)
    assert up == []
    assert down == []


def test_diff_forgets_miners_removed_from_the_watch_list():
    state = watcher.WatchState()
    watcher.diff(state, ["rig-a", "rig-b"], {"rig-a", "rig-b"}, now=1.0)
    watcher.diff(state, ["rig-a"], {"rig-a"}, now=2.0)
    assert set(state.online_since) == {"rig-a"}


# --- Menu keyboard ----------------------------------------------------------

def _labels(markup):
    return [b.text for row in markup.inline_keyboard for b in row]


def _callbacks(markup):
    return [b.callback_data for row in markup.inline_keyboard for b in row]


def test_menu_offers_add_and_a_remove_per_miner():
    from rigmon.bot import keyboards

    markup = keyboards.watcher_menu(
        currently_active=True, watched=("rig-a", "rig-b", "rig-c")
    )
    labels = _labels(markup)
    assert any("Add miner" == label for label in labels)
    assert sum(1 for label in labels if label.startswith("Remove")) == 3


def test_remove_buttons_reference_a_key_not_a_name_or_index():
    """Names can contain a colon, the field separator; indexes go stale."""
    from rigmon.bot import keyboards

    name = "a:name:with:colons"
    markup = keyboards.watcher_menu(currently_active=True, watched=(name,))
    expected = f"wat:rm:{keyboards.watch_key(name)}"
    assert expected in _callbacks(markup)
    assert expected.count(":") == 2


def test_remove_keys_are_stable_and_distinct():
    from rigmon.bot import keyboards

    assert keyboards.watch_key("rig-a") == keyboards.watch_key("rig-a")
    assert keyboards.watch_key("rig-a") != keyboards.watch_key("rig-b")


def test_find_by_key_returns_none_once_the_name_is_gone():
    from rigmon.bot import keyboards

    key = keyboards.watch_key("rig-b")
    assert watcher.find_by_key(["rig-a", "rig-b"], key) == "rig-b"
    assert watcher.find_by_key(["rig-a", "rig-c"], key) is None


# --- DOWN debounce ----------------------------------------------------------

def test_down_needs_consecutive_misses():
    """A proxy restart empties the miner list briefly; one miss is not DOWN."""
    state = watcher.WatchState()
    watcher.diff(state, ["rig-a"], {"rig-a"}, now=100.0, down_after=2)

    up, down = watcher.diff(state, ["rig-a"], set(), now=160.0, down_after=2)
    assert (up, down) == ([], [])
    assert state.missing == {"rig-a": 1}

    up, down = watcher.diff(state, ["rig-a"], set(), now=220.0, down_after=2)
    assert up == []
    assert down == [("rig-a", 120.0)]
    assert state.missing == {}


def test_reappearing_inside_the_window_is_silent():
    """No DOWN/UP pair for a rig that only blinked."""
    state = watcher.WatchState()
    watcher.diff(state, ["rig-a"], {"rig-a"}, now=100.0, down_after=3)
    watcher.diff(state, ["rig-a"], set(), now=160.0, down_after=3)
    watcher.diff(state, ["rig-a"], set(), now=220.0, down_after=3)
    up, down = watcher.diff(state, ["rig-a"], {"rig-a"}, now=280.0, down_after=3)
    assert (up, down) == ([], [])
    assert state.missing == {}
    # Mining time is still counted from the original start.
    assert state.online_since["rig-a"] == 100.0


def test_missing_counts_are_dropped_for_unwatched_miners():
    state = watcher.WatchState()
    watcher.diff(state, ["rig-a"], {"rig-a"}, now=1.0, down_after=3)
    watcher.diff(state, ["rig-a"], set(), now=2.0, down_after=3)
    watcher.diff(state, [], set(), now=3.0, down_after=3)
    assert state.missing == {}


def test_missing_counts_survive_a_restart():
    state = watcher.WatchState(online_since={"rig-a": 1.0}, missing={"rig-a": 1})
    restored = watcher.WatchState.from_dict(state.to_dict())
    assert restored.missing == {"rig-a": 1}


def test_old_state_files_without_missing_still_load():
    restored = watcher.WatchState.from_dict({"online_since": {"rig-a": 1.0}})
    assert restored.online_since == {"rig-a": 1.0}
    assert restored.missing == {}


def test_long_names_are_truncated_in_labels():
    from rigmon.bot import keyboards

    markup = keyboards.watcher_menu(currently_active=True, watched=("x" * 60,))
    for label in _labels(markup):
        assert len(label) <= 40


def test_menu_with_no_miners_still_offers_add():
    from rigmon.bot import keyboards

    labels = _labels(keyboards.watcher_menu(currently_active=False, watched=()))
    assert "Add miner" in labels
    assert not any(label.startswith("Remove") for label in labels)


def test_every_watcher_callback_fits_the_limit():
    from rigmon.bot import keyboards

    markup = keyboards.watcher_menu(
        currently_active=True, watched=tuple(f"miner-{i}" for i in range(20))
    )
    for data in _callbacks(markup):
        assert len(data.encode()) <= 64
