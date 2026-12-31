"""/rig, /n and /s: one layout, with the status circle beside the node."""

from __future__ import annotations

import html
import re
from types import SimpleNamespace

import pytest

from rigmon import constants
from rigmon.bot.handlers import status, views
from rigmon.domain.models import NodeInfo, RigSummary
from tests.fakes import FakeContext, FakeMessage, FakeQuery, FakeUpdate, make_settings

GREEN, RED = constants.GREEN_CIRCLE, constants.RED_CIRCLE
GIB = 1024**3
SUMMARY = RigSummary(
    version="6.24.0", uptime_secs=2 * 3600 + 300, miners_now=4, miners_max=5,
    accepted=48_211, rejected=3, hashrate_10m=18.4, hashrate_1h=18.1, hashrate_24h=9.5,
    memory_free=int(7.8 * GIB), memory_total=16 * GIB,
)


@pytest.fixture
def sources(monkeypatch):
    """What each source answers; tests change it before running a command."""
    answers = {
        "node": NodeInfo(height=3_312_345, synchronized=True),
        "summary": SUMMARY,
        "metrics": (2 * 3600 + 300, 212.3),
        "temps": SimpleNamespace(cpu_celsius=57.6, vrm_celsius=71.0, vrm=object()),
    }

    def answer(key):
        async def fetch(*args):
            return answers[key]

        return fetch

    monkeypatch.setattr(status.proxy_api, "fetch_node_info", answer("node"))
    monkeypatch.setattr(status.proxy_api, "fetch_summary", answer("summary"))
    monkeypatch.setattr(status, "_system_metrics", answer("metrics"))
    monkeypatch.setattr(status.temperature, "read_all", lambda settings: answers["temps"])
    return answers


async def _run(tmp_path, command=status.rig):
    context = FakeContext(make_settings(tmp_path))
    await command(FakeUpdate(message=FakeMessage("/x")), context)
    assert len(context.bot.sent) == 1
    assert context.bot.markups[-1] is not None  # Refresh
    return html.unescape(re.sub(r"<[^>]+>", "", context.bot.sent[0]))


async def test_the_whole_message(tmp_path, sources):
    text = await _run(tmp_path)
    assert text[: text.index("Updated ")] == f"""{GREEN} Node synced · 18.40 kH/s · CPU 57.6 °C

Hashrate
10 min    18.40 kH/s
1 hour    18.10 kH/s
24 hours   9.50 kH/s
Miners: 4 active · 5 peak
Shares: 48,211 accepted · 3 rejected

Computer
CPU       57.6 °C {GREEN}
VRM       71.0 °C {GREEN}
Memory    7.8 of 16.0 GB free
Disk      212 GB free
Uptime    2 h 5 min

Node
Status    synced {GREEN}
Height    3,312,345

xmrig-proxy 6.24.0, up 2 h 5 min
"""


@pytest.mark.parametrize(
    "node,line",
    [
        (NodeInfo(height=1, synchronized=False), f"Status    not synced {RED}"),
        (None, f"Status    not answering {RED}"),
    ],
)
async def test_a_node_problem_is_red_twice(tmp_path, sources, node, line):
    sources["node"] = node
    text = await _run(tmp_path)
    assert text.startswith(RED)
    assert line in text


async def test_an_unknown_sync_state_is_not_called_synced(tmp_path, sources):
    sources["node"] = NodeInfo(height=1)
    text = await _run(tmp_path)
    assert "Status    unknown" in text and "synced" not in text


async def test_the_computer_part_survives_a_silent_proxy(tmp_path, sources):
    sources["summary"] = None
    text = await _run(tmp_path)
    assert text.startswith(f"{RED} Xmrig-proxy is not answering")
    assert "CPU       57.6 °C" in text and "Disk      212 GB free" in text
    assert "Memory" not in text


async def test_invalid_and_expired_shares_only_when_there_are_any(tmp_path, sources):
    assert "invalid" not in await _run(tmp_path)
    sources["summary"] = RigSummary(accepted=10, invalid=2, expired=1)
    assert "0 rejected · 2 invalid · 1 expired" in await _run(tmp_path)


async def test_missing_readings(tmp_path, sources):
    sources["metrics"] = (None, None)
    sources["temps"] = SimpleNamespace(cpu_celsius=None, vrm_celsius=None, vrm=None)
    text = await _run(tmp_path)
    assert "Disk      N/A" in text and "Uptime    N/A" in text
    assert "CPU       N/A" in text and "VRM" not in text


async def test_the_shortcuts_show_their_part_only(tmp_path, sources):
    node = await _run(tmp_path, status.node_info)
    assert "Height" in node and "Computer" not in node and "xmrig-proxy" not in node
    rig = await _run(tmp_path, status.rig_summary)
    assert "Computer" in rig and "Height" not in rig


@pytest.mark.parametrize("view", status.RIG_VIEWS)
async def test_refresh_updates_the_same_message(tmp_path, sources, view):
    query = FakeQuery(f"view:{view}")
    context = FakeContext(make_settings(tmp_path))
    await views.on_view_callback(FakeUpdate(query=query), context)
    assert "Updated" in query.last
    assert context.bot.sent == []
