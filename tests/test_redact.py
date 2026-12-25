"""Private values never reach the log.

Real failure: a timed-out MoneroOcean request wrote its full address, wallet
included, to bot_log.log. All values here are synthetic and built at runtime.
"""

from __future__ import annotations

import logging
import sys

import pytest

from rigmon.infra import redact
from tests.fakes import make_settings

WALLET = "4A" + "1" * 93
SUBADDRESS = "8B" + "2" * 93
INTEGRATED = "4A" + "3" * 104
TOKEN = "1234567890:" + "FAKE" + "x" * 31


@pytest.fixture(autouse=True)
def _no_known_values():
    redact.register({})
    yield
    redact.register({})


# --- Shapes ------------------------------------------------------------------

@pytest.mark.parametrize("address", [WALLET, SUBADDRESS, INTEGRATED])
def test_the_wallet_in_a_request_address_is_masked(address):
    line = f"GET https://api.moneroocean.stream/miner/{address}/stats timed out"
    assert redact.scrub(line) == (
        "GET https://api.moneroocean.stream/miner/<wallet>/stats timed out"
    )


def test_a_token_inside_a_telegram_address_is_masked():
    """'bot' runs straight into the digits, so there is no word boundary."""
    line = f"POST https://api.telegram.org/bot{TOKEN}/getMe failed"
    assert redact.scrub(line) == (
        "POST https://api.telegram.org/bot<telegram-token>/getMe failed"
    )


def test_an_authorization_header_is_masked():
    assert "s3cr3t" not in redact.scrub("Authorization: Bearer s3cr3t")
    assert "s3cr3t" not in redact.scrub("{'authorization': 'Bearer s3cr3t'}")


@pytest.mark.parametrize(
    "line",
    [
        "The bearer token is sent in cleartext whenever the API is open.",
        "GET http://127.0.0.1:18089/get_info failed: All connection attempts failed",
        "Resumed with 4 miner(s) already marked up: rig-a, rig-b",
        "2026-08-26 12:00:00 INFO rigmon.bot.app Starting RigMon v5.16.1",
    ],
)
def test_ordinary_lines_are_untouched(line):
    assert redact.scrub(line) == line


# --- Known values --------------------------------------------------------------

def test_configured_values_are_masked_whatever_their_shape(tmp_path):
    settings = make_settings(
        tmp_path,
        bearer_token="plainword",
        node_url="http://my-rig.example.net",
        telegram_id=987654321,
    )
    redact.register(settings.private_values())
    out = redact.scrub("GET http://my-rig.example.net:15666/ plainword 987654321")
    assert out == "GET http://<rig-host>:15666/ <bearer-token> <telegram-id>"


def test_short_and_local_values_are_not_registered():
    """Placeholders such as 'xxx' would garble unrelated lines."""
    redact.register({"a": "xxx", "b": "127.0.0.1", "c": "", "d": None})
    line = "GET http://127.0.0.1:15666/ xxx"
    assert redact.scrub(line) == line


def test_a_value_inside_a_longer_one_does_not_leave_the_rest():
    redact.register({"short": "abcdef", "long": "abcdefghij"})
    assert redact.scrub("abcdefghij") == "<long>"


# --- The formatter ----------------------------------------------------------------

def test_the_formatter_masks_messages_and_tracebacks():
    formatter = redact.RedactingFormatter("%(message)s")
    try:
        raise RuntimeError(f"bad address {WALLET}")
    except RuntimeError:
        record = logging.LogRecord(
            "x", logging.ERROR, __file__, 1, "token %s", (TOKEN,), sys.exc_info()
        )
    text = formatter.format(record)
    assert WALLET not in text and TOKEN not in text
    assert "<wallet>" in text and "<telegram-token>" in text


def test_the_log_file_never_contains_the_wallet(tmp_path):
    from rigmon.infra import logging as log_setup

    root, bot = logging.getLogger(), logging.getLogger("rigmon")
    saved = (list(root.handlers), root.level, list(bot.handlers), bot.level, bot.propagate)
    log_file = tmp_path / "bot_log.log"
    try:
        log_setup.setup(console=False, to_file=True, log_file=log_file)
        logging.getLogger("rigmon.infra.http").error("GET /miner/%s/stats timed out", WALLET)
        logging.getLogger("telegram.ext").warning("bot%s failed", TOKEN)
        for handler in root.handlers:
            handler.flush()
        text = log_file.read_text(encoding="utf-8")
    finally:
        for handler in root.handlers:
            if getattr(handler, "_rigmon", False):
                handler.close()
        root.handlers[:], bot.handlers[:] = saved[0], saved[2]
        root.setLevel(saved[1])
        bot.setLevel(saved[3])
        bot.propagate = saved[4]
    assert "<wallet>" in text and "<telegram-token>" in text
    assert WALLET not in text and TOKEN not in text
