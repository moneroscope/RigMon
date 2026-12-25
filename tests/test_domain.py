"""Parsing tests for the xmrig-proxy payload shapes.

These cover the failure modes that used to raise in production: a worker that
is not found, a malformed row, and sorting when a share count is missing.
"""

from __future__ import annotations

from rigmon.domain import models

# name, ip, connections, accepted, rejected, invalid, hashes, lastHash,
# hr1m, hr10m, hr1h, hr10h, hr24h
WORKERS_PAYLOAD = {
    "workers": [
        ["rig-a", "192.168.1.10", 1, 500, 2, 0, 14_295_332, 1_700_000_000, 1.5, 1.4, 1.3, 1.2, 1.1],
        ["rig-b", "192.168.1.11", 0, 900, 0, 0, 25_000_000, 1_600_000_000, 0.0, 0.0, 2.0, 2.1, 2.2],
    ]
}

MINERS_PAYLOAD = {
    "format": ["_id", "ip", "user", "_password", "rig_id", "_state", "agent"],
    "miners": [
        [1, "192.168.1.10", "wallet.a", "x", "rig-a", "active", "XMRig/6.21.0"],
        [2, "192.168.1.99", "wallet.c", "x", "rig-c", "active", "XMRig/6.20.0"],
    ],
}


def test_parse_workers_reads_all_columns():
    workers = models.parse_workers(WORKERS_PAYLOAD)
    assert len(workers) == 2
    first = workers[0]
    assert first.name == "rig-a"
    assert first.accepted == 500
    assert first.hashrate_24h == 1.1
    assert first.is_online is True
    assert workers[1].is_online is False


def test_index_six_is_a_hash_count_not_expired_shares():
    """Reading it as expired gave 14,295,332 expired against 500 accepted."""
    first = models.parse_workers(WORKERS_PAYLOAD)[0]
    assert first.hashes == 14_295_332
    assert first.last_hash == 1_700_000_000
    assert not hasattr(first, "expired")


def test_hash_count_is_plausible_against_accepted_shares():
    """A sanity ratio: hashes should dwarf shares, never the reverse."""
    for worker in models.parse_workers(WORKERS_PAYLOAD):
        assert worker.hashes > worker.accepted


def test_seen_recently_uses_the_last_share_timestamp():
    import time

    from rigmon.domain.models import WorkerStats

    assert WorkerStats(last_hash=int(time.time())).seen_recently is True
    assert WorkerStats(last_hash=1).seen_recently is False
    assert WorkerStats().seen_recently is False


def test_parse_workers_skips_malformed_rows():
    payload = {"workers": [["too", "short"], WORKERS_PAYLOAD["workers"][0]]}
    assert len(models.parse_workers(payload)) == 1


def test_parse_workers_tolerates_junk_payloads():
    assert models.parse_workers(None) == []
    assert models.parse_workers({"workers": "nonsense"}) == []
    assert models.parse_workers({}) == []


def test_find_worker_returns_empty_record_on_miss():
    """The old code returned {"error": ...} here and callers subscripted it."""
    workers = models.parse_workers(WORKERS_PAYLOAD)
    missing = models.find_worker(workers, "nope", "0.0.0.0")
    assert missing.found is False
    assert missing.accepted == 0  # sortable, not None


def test_find_worker_falls_back_to_name_when_ip_changed():
    workers = models.parse_workers(WORKERS_PAYLOAD)
    found = models.find_worker(workers, "rig-a", "10.0.0.5")
    assert found.accepted == 500


def test_parse_miners_joins_stats_and_sorts_by_accepted():
    workers = models.parse_workers(WORKERS_PAYLOAD)
    miners = models.parse_miners(MINERS_PAYLOAD, workers)
    assert [m.display_name for m in miners] == ["rig-a", "rig-c"]
    assert miners[0].stats.accepted == 500
    # rig-c has no worker entry; must not blow up sorting.
    assert miners[1].stats.accepted == 0


def test_parse_miners_uses_format_array_not_positions():
    """Reordering the format array must reorder the fields, not shift them."""
    payload = {
        "format": ["ip", "_id", "user", "_password", "rig_id", "_state", "agent"],
        "miners": [["1.2.3.4", 7, "wallet.z", "x", "rig-z", "active", "XMRig/1"]],
    }
    miner = models.parse_miners(payload, [])[0]
    assert miner.ip == "1.2.3.4"
    assert miner.miner_id == "7"


def test_display_name_prefers_rig_id_then_user():
    workers: list[models.WorkerStats] = []
    payload = {
        "format": ["_id", "ip", "user", "_password", "rig_id", "_state", "agent"],
        "miners": [[1, "1.2.3.4", "wallet.only", "x", "", "active", "XMRig/1"]],
    }
    assert models.parse_miners(payload, workers)[0].display_name == "wallet.only"


def test_parse_summary_pads_short_hashrate_array():
    summary = models.parse_summary(
        {
            "id": "abc",
            "worker_id": "proxy",
            "uptime": 3600,
            "version": "6.21.0",
            "miners": {"now": 3, "max": 5},
            "results": {"accepted": 10, "rejected": 1, "invalid": 0, "expired": 2},
            "hashrate": {"total": [1.0, 2.0]},
            "resources": {"memory": {"free": 1024, "total": 4096}},
        }
    )
    assert summary is not None
    assert summary.hashrate_1m == 1.0
    assert summary.hashrate_24h == 0.0
    assert summary.miners_now == 3


def test_parse_summary_handles_missing_sections():
    summary = models.parse_summary({"id": "abc"})
    assert summary is not None
    assert summary.miners_now == 0
    assert summary.memory_total == 0
