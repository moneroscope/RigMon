"""The top of /miners counts the monitored miners, not every rig."""

from __future__ import annotations

import pytest

from rigmon import constants
from rigmon.bot import formatting
from rigmon.bot.handlers import status, watcher
from rigmon.domain.models import Miner, WorkerStats
from tests.fakes import FakeContext, make_settings

GREEN, RED = constants.GREEN_CIRCLE, constants.RED_CIRCLE


def _miner(name, hashrate=5.0, miner_id=None):
    stats = WorkerStats(name=name, connections=1, hashrate_10m=hashrate)
    return Miner(miner_id=miner_id or name, rig_id=name, user="w", stats=stats)


async def _top(monkeypatch, tmp_path, watched, miners, view="miners"):
    async def fetch(state):
        return miners, None if miners is None else [m.stats for m in miners]

    monkeypatch.setattr(status.proxy_api, "fetch_miners_and_workers", fetch)
    for name in watched:
        watcher.add_watched(name)
    messages, _ = await status.miners_content(FakeContext(make_settings(tmp_path)), view)
    return messages[0].split("\n\n")[0].split("\n")


@pytest.mark.parametrize("view", ["miners", "active", "offline"])
async def test_three_of_four_monitored_miners(monkeypatch, tmp_path, view):
    miners = [_miner("rig-a"), _miner("rig-b"), _miner("rig-c"), _miner("other", 99.0)]
    watched = ["rig-a", "rig-b", "rig-c", "rig-d"]
    assert await _top(monkeypatch, tmp_path, watched, miners, view) == [
        f"{GREEN} <b>Online: 3 · 15.00 kH/s</b>",
        f"{RED} <b>Offline: 1 · rig-d</b>",
    ]


async def test_no_red_line_when_all_are_mining(monkeypatch, tmp_path):
    top = await _top(monkeypatch, tmp_path, ["rig-a"], [_miner("rig-a"), _miner("other")])
    assert top == [f"{GREEN} <b>Online: 1 · 5.00 kH/s</b>"]


async def test_no_green_line_when_none_are_mining(monkeypatch, tmp_path):
    top = await _top(monkeypatch, tmp_path, ["rig-a", "rig-b"], [_miner("other")])
    assert top == [f"{RED} <b>Offline: 2 · rig-a, rig-b</b>"]


async def test_every_rig_is_counted_when_none_is_monitored(monkeypatch, tmp_path):
    top = await _top(monkeypatch, tmp_path, [], [_miner("rig-a"), _miner("rig-b")])
    assert "2 online" in top[0]


async def test_a_dead_proxy_is_not_reported_as_miners_down(monkeypatch, tmp_path):
    top = await _top(monkeypatch, tmp_path, ["rig-a"], None)
    assert "not answering" in top[0]
    assert "Offline" not in top[0]


def test_matching_ignores_case_and_counts_a_worker_once():
    miners = [_miner("Rig-A", miner_id="1"), _miner("Rig-A", miner_id="2")]
    assert watcher.watched_summary(miners, ["rig-a", "RIG-A"]) == (1, [], 5.0)


def test_zero_hashrate_is_left_out():
    assert formatting.watched_verdict(1, [], 0.0) == f"{GREEN} <b>Online: 1</b>"


def test_the_configured_spelling_is_shown():
    assert watcher.watched_summary([], ["Rig-A"]) == (0, ["Rig-A"], 0)


@pytest.mark.parametrize(
    ("count", "names"),
    [(3, "r1, r2, r3"), (4, "r1, r2, r3 +1 more"), (5, "r1, r2, r3 +2 more")],
)
def test_only_the_first_names_are_listed(count, names):
    offline = [f"r{n}" for n in range(1, count + 1)]
    line = formatting.watched_verdict(0, offline, 0.0)
    assert line == f"{RED} <b>Offline: {count} · {names}</b>"


def test_a_name_cannot_break_the_formatting():
    assert "&lt;b&gt;" in formatting.watched_verdict(0, ["<b>"], 0.0)
