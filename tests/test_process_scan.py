"""One pass over the process list answers for every program.

/proc, /health and auto-restart each ask about four programs. Checking them
one at a time walked every process on the machine four times.
"""

from __future__ import annotations

import psutil

from rigmon.services import processes


class _Proc:
    def __init__(self, name):
        self.info = {"name": name}


def _fake_iter(names, counter):
    def process_iter(attrs=None):
        counter["calls"] += 1
        for name in names:
            yield _Proc(name)

    return process_iter


def test_one_scan_answers_for_all(monkeypatch):
    counter = {"calls": 0}
    monkeypatch.setattr(
        psutil, "process_iter", _fake_iter(["System", "xmrig.exe", "monerod.exe"], counter)
    )
    result = processes.running_images(
        ["p2pool.exe", "monerod.exe", "xmrig.exe", "xmrig-proxy.exe"]
    )
    assert result == {
        "p2pool.exe": False,
        "monerod.exe": True,
        "xmrig.exe": True,
        "xmrig-proxy.exe": False,
    }
    assert counter["calls"] == 1


def test_matching_ignores_case_and_keeps_the_given_spelling(monkeypatch):
    counter = {"calls": 0}
    monkeypatch.setattr(psutil, "process_iter", _fake_iter(["XMRig.EXE"], counter))
    assert processes.running_images(["xmrig.exe"]) == {"xmrig.exe": True}


def test_the_scan_stops_once_everything_is_found(monkeypatch):
    seen: list[str] = []

    def process_iter(attrs=None):
        for name in ["xmrig.exe", "a.exe", "b.exe", "c.exe"]:
            seen.append(name)
            yield _Proc(name)

    monkeypatch.setattr(psutil, "process_iter", process_iter)
    processes.running_images(["xmrig.exe"])
    assert seen == ["xmrig.exe"]


def test_vanishing_processes_are_skipped(monkeypatch):
    class Gone:
        @property
        def info(self):
            raise psutil.NoSuchProcess(1)

    def process_iter(attrs=None):
        yield Gone()
        yield _Proc("xmrig.exe")

    monkeypatch.setattr(psutil, "process_iter", process_iter)
    assert processes.running_images(["xmrig.exe"]) == {"xmrig.exe": True}


def test_single_lookup_still_works(monkeypatch):
    counter = {"calls": 0}
    monkeypatch.setattr(psutil, "process_iter", _fake_iter(["xmrig.exe"], counter))
    assert processes.is_process_running("xmrig.exe") is True
    assert processes.is_process_running("monerod.exe") is False
