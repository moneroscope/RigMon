"""Formatting tests, concentrating on the HTML-safety fixes."""

from __future__ import annotations

from rigmon import constants
from rigmon.bot import formatting


def test_esc_neutralises_miner_supplied_markup():
    """rig_id comes from whoever connects to the proxy."""
    assert formatting.esc("<b>evil</b>") == "&lt;b&gt;evil&lt;/b&gt;"
    assert formatting.esc("<b") == "&lt;b"


def test_split_message_returns_single_chunk_when_short():
    assert formatting.split_message("hello") == ["hello"]


def test_split_message_never_breaks_inside_a_tag():
    """The old code sliced every 4096 chars, cutting tags and entities."""
    line = "<b>" + "x" * 200 + "</b>"
    text = "\n".join([line] * 100)
    chunks = formatting.split_message(text, limit=1000)
    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk.count("<b>") == chunk.count("</b>")
        assert not chunk.endswith("<")
        assert "&#" not in chunk or chunk.count("&#") == chunk.count(";")


def test_split_message_respects_the_limit():
    text = "\n".join(f"line {i}" for i in range(2000))
    for chunk in formatting.split_message(text, limit=500):
        assert len(chunk) <= 500


def test_split_message_hard_splits_an_overlong_single_line():
    chunks = formatting.split_message("y" * 250, limit=100)
    assert len(chunks) == 3
    assert "".join(chunks) == "y" * 250


def test_split_message_drops_empty_input():
    assert formatting.split_message("") == []


def test_temperature_badge_thresholds():
    assert constants.GREEN_CIRCLE in formatting.temperature_badge(50.0)
    assert constants.ORANGE_CIRCLE in formatting.temperature_badge(70.0)
    assert constants.RED_CIRCLE in formatting.temperature_badge(85.0)
    assert "N/A" in formatting.temperature_badge(None)


# --- VRM badge and section dots ---------------------------------------------

def test_vrm_badge_uses_vrm_bands():
    """70C is unremarkable on a VRM and notable on a CPU."""
    assert constants.GREEN_CIRCLE in formatting.vrm_badge(70.0)
    assert constants.ORANGE_CIRCLE in formatting.temperature_badge(70.0)


def test_vrm_badge_thresholds():
    assert constants.GREEN_CIRCLE in formatting.vrm_badge(75.0)
    assert constants.ORANGE_CIRCLE in formatting.vrm_badge(90.0)
    assert constants.RED_CIRCLE in formatting.vrm_badge(100.0)
    assert "N/A" in formatting.vrm_badge(None)


def test_badge_colours_are_shared_between_cpu_and_vrm():
    """Same three colours, different bands."""
    colours = {constants.GREEN_CIRCLE, constants.ORANGE_CIRCLE, constants.RED_CIRCLE}
    for value in (50.0, 85.0, 120.0):
        assert any(circle in formatting.vrm_badge(value) for circle in colours)
