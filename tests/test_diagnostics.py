"""Log tailing and redaction tests.

A log dump sent to chat is exactly the wrong place to discover that something
logs a secret, so the redaction is belt-and-braces over "nothing should".
"""

from __future__ import annotations

from rigmon.bot.handlers.diagnostics import _tail_lines, redact

# Synthetic values with the right shape, built at runtime. Never paste a real
# token or wallet here: this file ships in every release zip, and an earlier
# version of it carried real-looking ones.
FAKE_TOKEN_SECRET = "FAKE" + "x" * 31
FAKE_TOKEN = "1234567890:" + FAKE_TOKEN_SECRET
FAKE_WALLET = "4A" + "1" * 93


def test_redacts_a_telegram_token():
    text = f"token {FAKE_TOKEN} in a log line"
    assert FAKE_TOKEN_SECRET not in redact(text)
    assert "<telegram-token>" in redact(text)


def test_redacts_a_bearer_header():
    assert "secretvalue" not in redact("Authorization: Bearer secretvalue")


def test_redacts_a_monero_address():
    assert FAKE_WALLET not in redact(f"wallet {FAKE_WALLET} configured")


def test_redacts_key_value_secrets():
    for line in ("password=hunter2", "TOKEN: abc123", "secret = xyz"):
        assert "<redacted>" in redact(line)


def test_leaves_ordinary_lines_alone():
    line = "2026-08-26 12:00:00 INFO rigmon.bot.app Starting RigMon v5.2.0"
    assert redact(line) == line


def test_tail_returns_the_last_n_lines(tmp_path):
    log = tmp_path / "bot.log"
    log.write_text("\n".join(f"line {i}" for i in range(100)), encoding="utf-8")
    assert _tail_lines(log, 5) == [f"line {i}" for i in range(95, 100)]


def test_tail_handles_a_file_shorter_than_requested(tmp_path):
    log = tmp_path / "bot.log"
    log.write_text("only\ntwo", encoding="utf-8")
    assert _tail_lines(log, 50) == ["only", "two"]


def test_tail_handles_an_empty_file(tmp_path):
    log = tmp_path / "bot.log"
    log.write_text("", encoding="utf-8")
    assert _tail_lines(log, 10) == []


def test_tail_survives_undecodable_bytes(tmp_path):
    log = tmp_path / "bot.log"
    log.write_bytes(b"good line\n\xff\xfe broken\ngood again")
    assert len(_tail_lines(log, 10)) == 3
