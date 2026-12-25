"""Regression tests for symbol rendering.

Two bugs, one cause. Symbols were stored as HTML numeric entities:

* ``formatting.field()`` escapes its value with ``html.escape``, which turns
  the leading ``&`` into ``&amp;``. ``80.0 &#176;C`` reached Telegram as
  literal text instead of ``80.0 °C``.
* Inline keyboard labels are plain text. Telegram never parses entities there,
  so a button read ``Disable watcher &#128308;`` verbatim.

Literal Unicode fixes both. These tests stop entities being reintroduced.
"""

from __future__ import annotations

import re

import pytest

from rigmon import constants
from rigmon.bot import formatting, keyboards

# Matches "&#176;", "&#x2705;" and friends.
ENTITY_PATTERN = re.compile(r"&#(x[0-9a-fA-F]+|\d+);")

SYMBOL_NAMES = (
    "RIGHTWARDS_ARROW",
    "ARROWHEAD",
    "BULLET",
    "CELSIUS",
    "GREEN_CIRCLE",
    "ORANGE_CIRCLE",
    "RED_CIRCLE",
    "BLACK_CIRCLE",
    "CHECK_MARK",
    "CROSS_MARK",
)


@pytest.mark.parametrize("name", SYMBOL_NAMES)
def test_symbols_are_literal_unicode_not_entities(name):
    value = getattr(constants, name)
    assert not ENTITY_PATTERN.search(value), (
        f"{name} is an HTML entity. It will be double-escaped in message "
        f"bodies and shown verbatim in button labels."
    )
    assert "&" not in value


def test_celsius_is_a_real_degree_sign():
    assert constants.CELSIUS == "\u00b0C"


def test_esc_leaves_symbols_untouched():
    """The escaping that broke entities must not touch real characters."""
    for name in SYMBOL_NAMES:
        symbol = getattr(constants, name)
        assert formatting.esc(symbol) == symbol


def test_field_renders_a_temperature_correctly():
    """The exact /alerts case that was reported broken."""
    rendered = formatting.field("Warn above", f"80.0 {constants.CELSIUS}")
    assert rendered == "\n<b>Warn above:</b> 80.0 °C"
    assert "&#" not in rendered
    assert "&amp;" not in rendered


def test_field_still_escapes_genuinely_hostile_input():
    """Fixing the symbols must not weaken escaping of miner-supplied text."""
    rendered = formatting.field("Rig ID", "<b>pwn</b> & co")
    assert "&lt;b&gt;pwn&lt;/b&gt; &amp; co" in rendered
    assert "<b>pwn</b>" not in rendered.removeprefix("\n<b>Rig ID:</b> ")


def test_temperature_badge_has_no_entities():
    for reading in (50.0, 70.0, 85.0, None):
        assert "&#" not in formatting.temperature_badge(reading)


def _all_button_labels(markup) -> list[str]:
    return [button.text for row in markup.inline_keyboard for button in row]


def test_watcher_button_labels_are_plain_readable_text():
    """The exact button case that was reported broken."""
    for active in (True, False):
        labels = _all_button_labels(keyboards.watcher_menu(currently_active=active))
        assert any("watcher" in label.lower() for label in labels)
        for label in labels:
            assert "&#" not in label, f"entity in button label: {label!r}"


def test_api_button_labels_have_no_entities():
    for closed in (True, False):
        for label in _all_button_labels(keyboards.api_menu(currently_closed=closed)):
            assert "&#" not in label


def test_proc_button_labels_have_no_entities():
    statuses = {"p2pool": True, "monerod": False, "xmrig": True, "xmrig-proxy": False}
    for label in _all_button_labels(keyboards.proc_menu(statuses)):
        assert "&#" not in label


def test_every_keyboard_label_is_entity_free():
    """Blanket check across every keyboard the bot can produce."""
    markups = [
        keyboards.updater_menu(),
        keyboards.updater_confirm("xmrig"),
        keyboards.api_menu(currently_closed=True),
        keyboards.watcher_menu(currently_active=True),
        keyboards.power_confirm("off", "tok"),
        keyboards.proc_menu({"xmrig": True}),
    ]
    for markup in markups:
        for label in _all_button_labels(markup):
            assert not ENTITY_PATTERN.search(label)
            assert "&amp;" not in label


def test_constants_source_contains_no_entities():
    """Guard the file itself, so a future edit cannot reintroduce them."""
    import inspect

    source = inspect.getsource(constants)
    # Strip the explanatory comment block, which quotes entities on purpose.
    code_lines = [
        line for line in source.splitlines() if not line.lstrip().startswith("#")
    ]
    assert not ENTITY_PATTERN.search("\n".join(code_lines))


def test_headline_status_dot_sits_outside_the_formatting():
    """Inside the <u><b> tags the dot renders underlined."""
    line = formatting.headline("Active Miners", constants.GREEN_CIRCLE)
    assert line.endswith(constants.GREEN_CIRCLE)
    assert line.index("</u>") < line.index(constants.GREEN_CIRCLE)
    assert f"{constants.GREEN_CIRCLE}</b>" not in line
    assert f"{constants.GREEN_CIRCLE}</u>" not in line


def test_headline_without_a_status_is_unchanged():
    assert formatting.headline("Rig Summary").endswith(constants.BULLET)
