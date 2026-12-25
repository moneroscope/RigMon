"""Formatting tests, concentrating on the HTML-safety fixes."""

from __future__ import annotations

from rigmon import constants
from rigmon.bot import formatting
from rigmon.domain import models


def test_esc_neutralises_miner_supplied_markup():
    """rig_id comes from whoever connects to the proxy."""
    assert formatting.esc("<b>evil</b>") == "&lt;b&gt;evil&lt;/b&gt;"
    assert formatting.esc("<b") == "&lt;b"


def test_active_miners_escapes_hostile_rig_name():
    payload = {
        "format": ["_id", "ip", "user", "_password", "rig_id", "_state", "agent"],
        "miners": [[1, "1.2.3.4", "u", "x", "<b>pwn</b>", "active", "<script>"]],
    }
    message = formatting.active_miners(models.parse_miners(payload, []))
    assert "<b>pwn</b>" not in message
    assert "&lt;b&gt;pwn&lt;/b&gt;" in message
    assert "<script>" not in message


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


def test_format_duration_pads_units():
    assert formatting.format_duration(90_061) == "1 Days 01 Hours 01 Minutes"
    assert formatting.format_duration(0) == "0 Days 00 Hours 00 Minutes"
    assert formatting.format_duration(-5) == "N/A"


def test_format_timedelta_omits_leading_zero_units():
    assert formatting.format_timedelta(45) == "45 seconds"
    assert formatting.format_timedelta(3661) == "1 hours, 1 minutes, 1 seconds"
    assert formatting.format_timedelta(0) == "0 seconds"


def test_format_utc_is_timezone_aware_and_survives_junk():
    """utcfromtimestamp was deprecated in 3.12."""
    assert formatting.format_utc(0) == "00:00:00 01.01.1970"
    assert formatting.format_utc(None) == "N/A"
    assert formatting.format_utc(10**20) == "N/A"


def test_temperature_badge_thresholds():
    assert constants.GREEN_CIRCLE in formatting.temperature_badge(50.0)
    assert constants.ORANGE_CIRCLE in formatting.temperature_badge(70.0)
    assert constants.RED_CIRCLE in formatting.temperature_badge(85.0)
    assert "N/A" in formatting.temperature_badge(None)


def test_ip_line_hides_private_addresses():
    assert formatting.ip_line("192.168.1.5") == ""
    assert formatting.ip_line("127.0.0.1") == ""
    assert formatting.ip_line("") == ""
    assert "whatismyipaddress" in formatting.ip_line("8.8.8.8")


def test_node_info_reports_connection_failure_rather_than_raising():
    assert constants.ERROR_CONNECTION in formatting.node_info(None, None)


def test_offline_workers_distinguishes_failure_from_empty():
    assert constants.ERROR_CONNECTION in formatting.offline_workers(None)
    assert "No offline miners" in formatting.offline_workers([])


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


def test_active_section_title_carries_one_dot():
    payload = {
        "format": ["_id", "ip", "user", "_password", "rig_id", "_state", "agent"],
        "miners": [[1, "1.2.3.4", "u", "x", "rig-a", "active", "XMRig/6"]],
    }
    body = formatting.active_miners(models.parse_miners(payload, []))
    assert body.count(constants.GREEN_CIRCLE) == 1
    assert "Active Miners" in body.split("\n")[0]


def test_active_title_is_red_when_nothing_is_mining():
    body = formatting.active_miners([])
    assert constants.RED_CIRCLE in body.split("\n")[0]


def test_offline_title_is_red_when_something_is_down():
    from rigmon.domain.models import WorkerStats

    body = formatting.offline_workers([WorkerStats(name="down", connections=0)])
    assert constants.RED_CIRCLE in body.split("\n")[0]


def test_offline_title_stays_red_when_nothing_is_down():
    """The dot labels the section; it never turns green."""
    from rigmon.domain.models import WorkerStats

    body = formatting.offline_workers([WorkerStats(name="up", connections=1)])
    title = body.split("\n")[0]
    assert constants.RED_CIRCLE in title
    assert constants.GREEN_CIRCLE not in title
    assert "No offline miners." in body


def test_offline_title_stays_red_when_the_fetch_failed():
    body = formatting.offline_workers(None)
    assert constants.RED_CIRCLE in body.split("\n")[0]
    assert constants.ERROR_CONNECTION in body


def test_dots_are_on_titles_not_on_every_miner():
    payload = {
        "format": ["_id", "ip", "user", "_password", "rig_id", "_state", "agent"],
        "miners": [
            [1, "1.2.3.4", "u", "x", f"rig-{i}", "active", "XMRig/6"] for i in range(5)
        ],
    }
    body = formatting.active_miners(models.parse_miners(payload, []))
    total = sum(
        body.count(circle)
        for circle in (constants.GREEN_CIRCLE, constants.RED_CIRCLE, constants.ORANGE_CIRCLE)
    )
    assert total == 1


def test_rig_summary_shows_vrm_under_cpu():
    from rigmon.domain.models import RigSummary

    body = formatting.rig_summary(
        RigSummary(),
        uptime_secs=1,
        free_disk_gib=1.0,
        cpu_temp=67.0,
        cpu_sensor="Core (Tctl/Tdie)",
        vrm_temp=62.0,
        vrm_sensor="VRM MOS",
    )
    assert body.index("CPU:") < body.index("VRM MOS:")
    assert "62.0" in body


def test_rig_summary_omits_vrm_when_the_board_has_none():
    from rigmon.domain.models import RigSummary

    body = formatting.rig_summary(
        RigSummary(), uptime_secs=1, free_disk_gib=1.0, cpu_temp=67.0
    )
    assert "VRM" not in body
