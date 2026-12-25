"""Message length tests.

Real failure: `telegram.error.BadRequest: Message_too_long`. Splitting only ran
in one send path; the menu handlers called edit_message_text and reply_html
directly. And /log wrapped its whole body in a single <pre> before splitting,
so a split landed inside the tag.
"""

from __future__ import annotations

import re

from rigmon import constants
from rigmon.bot import formatting

LIMIT = constants.MAX_MESSAGE_CHARS


def test_safe_limit_leaves_room_for_wrapper_tags():
    assert constants.SAFE_MESSAGE_CHARS < constants.MAX_MESSAGE_CHARS
    assert constants.MAX_MESSAGE_CHARS - constants.SAFE_MESSAGE_CHARS >= 200


def test_split_message_defaults_to_the_safe_limit():
    chunks = formatting.split_message("\n".join("x" * 100 for _ in range(200)))
    for chunk in chunks:
        assert len(chunk) <= constants.SAFE_MESSAGE_CHARS


# --- Preformatted blocks ----------------------------------------------------

def test_preformatted_wraps_every_chunk_independently():
    """One <pre> spanning a split is what Telegram rejected."""
    body = "\n".join(f"log line {i} " + "x" * 80 for i in range(400))
    chunks = formatting.split_preformatted(body)
    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk.count("<pre>") == chunk.count("</pre>") == 1
        assert len(chunk) <= LIMIT


def test_preformatted_puts_the_header_on_the_first_chunk_only():
    body = "\n".join("y" * 80 for _ in range(400))
    chunks = formatting.split_preformatted(body, header="<b>Log</b>")
    assert chunks[0].startswith("<b>Log</b>")
    for chunk in chunks[1:]:
        assert not chunk.startswith("<b>Log</b>")


def test_preformatted_escapes_the_body():
    chunks = formatting.split_preformatted("<script>alert(1)</script>")
    assert "<script>" not in chunks[0]
    assert "&lt;script&gt;" in chunks[0]


def test_preformatted_handles_an_empty_body():
    assert formatting.split_preformatted("") == []


def test_preformatted_single_chunk_needs_no_split():
    chunks = formatting.split_preformatted("short log line")
    assert len(chunks) == 1
    assert chunks[0] == "<pre>short log line</pre>"


# --- Realistic oversized payloads ------------------------------------------

def test_a_long_sensor_list_splits():
    """A machine reporting many sensors is what triggered this."""
    body = formatting.headline("Sensors")
    for index in range(300):
        body += formatting.field(f"Sensor number {index}", f"{index}.5 C")
    chunks = formatting.split_message(body)
    assert len(chunks) > 1
    for chunk in chunks:
        assert len(chunk) <= LIMIT


def test_every_chunk_has_balanced_tags():
    body = formatting.headline("Sensors")
    for index in range(300):
        body += formatting.field(f"Sensor {index}", f"{index} C")
    for chunk in formatting.split_message(body):
        for tag in ("b", "u", "i", "pre", "code"):
            assert chunk.count(f"<{tag}>") == chunk.count(f"</{tag}>"), tag


def test_no_chunk_ends_mid_entity():
    body = "\n".join(f"{formatting.esc('<&>')} line {i}" for i in range(2000))
    for chunk in formatting.split_message(body):
        for match in re.finditer(r"&[a-z]+;?", chunk):
            assert match.group().endswith(";"), match.group()


# --- Formatting-entity budget ------------------------------------------------
# Real failure: /miners with more than about five miners rendered the later
# ones as plain text. Telegram applies at most 100 formatting entities per
# message and silently drops the rest; each miner carries about 17.

def test_entity_count_counts_each_opening_tag():
    assert formatting.entity_count("<b>a</b> <u><b>b</b></u> <a href='x'>c</a>") == 4
    assert formatting.entity_count("&lt;b&gt; escaped is not a tag") == 0


def test_split_message_respects_the_entity_budget():
    body = "\n".join(f"<b>label {i}:</b> value" for i in range(400))
    chunks = formatting.split_message(body)
    assert len(chunks) > 1
    for chunk in chunks:
        assert formatting.entity_count(chunk) <= constants.SAFE_MESSAGE_ENTITIES


def _miner(index):
    from rigmon.domain.models import Miner, WorkerStats

    stats = WorkerStats(
        name=f"rig-{index}", ip="8.8.8.8", connections=1, accepted=100 + index
    )
    return Miner(
        miner_id=str(index),
        ip="8.8.8.8",
        user=f"wallet.rig-{index}",
        rig_id=f"rig-{index}",
        agent="XMRig/6.22.1 (Windows NT 10.0; Win64; x64) libuv/1.48.0 gcc/13.2.0",
        state="active",
        stats=stats,
    )


def _offline(index):
    from rigmon.domain.models import WorkerStats

    return WorkerStats(name=f"down-{index}", ip="8.8.4.4", connections=0, accepted=index)


def test_every_miner_message_stays_within_both_budgets():
    miners = [_miner(i) for i in range(40)]
    workers = [m.stats for m in miners] + [_offline(i) for i in range(25)]
    messages = formatting.miners_messages(miners, workers)
    assert len(messages) > 1
    for message in messages:
        assert len(message) <= constants.SAFE_MESSAGE_CHARS
        assert formatting.entity_count(message) <= constants.SAFE_MESSAGE_ENTITIES


def test_no_miner_is_split_across_messages():
    """Shares used to arrive at the top of the next message, under nothing."""
    miners = [_miner(i) for i in range(30)]
    messages = formatting.miners_messages(miners, [m.stats for m in miners])
    for index in range(30):
        holding = [m for m in messages if f"<b>rig-{index}</b>" in m]
        assert len(holding) == 1, f"rig-{index} appears in {len(holding)} messages"
        entry = holding[0].split(f"<b>rig-{index}</b>", 1)[1]
        # The whole entry, through its shares line, is in the same message.
        assert f"<b>Accepted:</b> {100 + index}" in entry.split(constants.ARROWHEAD)[0]


def test_every_miner_appears_exactly_once():
    miners = [_miner(i) for i in range(30)]
    workers = [m.stats for m in miners] + [_offline(i) for i in range(10)]
    joined = "\n".join(formatting.miners_messages(miners, workers))
    for index in range(30):
        assert joined.count(f"<b>rig-{index}</b>") == 1
    for index in range(10):
        assert joined.count(f"<b>down-{index}</b>") == 1


def test_continuation_messages_name_their_section():
    miners = [_miner(i) for i in range(30)]
    messages = formatting.miners_messages(miners, [m.stats for m in miners])
    assert "Active Miners" in messages[0]
    for message in messages[1:]:
        # Either it continues the active list, or it opens the next section.
        assert message.startswith("<i>Active Miners (continued)</i>") or message.startswith(
            constants.BULLET
        ), message[:60]


def test_a_section_headline_is_never_left_alone():
    miners = [_miner(i) for i in range(12)]
    workers = [m.stats for m in miners] + [_offline(i) for i in range(12)]
    for message in formatting.miners_messages(miners, workers):
        tail = message.rstrip().rsplit("\n", 1)[-1]
        assert "Offline Miners" not in tail
        assert "Active Miners" not in tail or "continued" in tail


def test_a_few_miners_still_fit_one_message():
    miners = [_miner(i) for i in range(2)]
    messages = formatting.miners_messages(miners, [m.stats for m in miners] + [_offline(0)])
    assert len(messages) == 1
    assert "Active Miners" in messages[0]
    assert "Offline Miners" in messages[0]


def test_the_single_string_view_matches_the_messages():
    """miners_view and miners_messages must render the same content."""
    miners = [_miner(i) for i in range(3)]
    workers = [m.stats for m in miners]
    assert formatting.miners_view(miners, workers) == formatting.miners_messages(
        miners, workers
    )[0]


def test_tags_balance_in_every_miner_message():
    miners = [_miner(i) for i in range(40)]
    for message in formatting.miners_messages(miners, [m.stats for m in miners]):
        for tag in ("b", "u", "i", "a"):
            opens = len(re.findall(rf"<{tag}[\s>]", message))
            assert opens == message.count(f"</{tag}>"), tag


# --- Every send path splits -------------------------------------------------

def test_handlers_never_call_the_unsplitting_telegram_methods():
    """Direct edit_message_text / reply_html calls bypass splitting entirely."""
    from pathlib import Path

    handlers = Path(__file__).resolve().parent.parent / "rigmon" / "bot" / "handlers"
    offenders = []
    for path in handlers.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for method in ("edit_message_text", "reply_html", "reply_text"):
            if method in text:
                offenders.append(f"{path.name}: {method}")
    assert not offenders, (
        "these bypass message splitting; use guards.edit / guards.reply / "
        f"guards.send instead: {offenders}"
    )


def test_guards_exposes_the_three_splitting_helpers():
    from rigmon.bot import guards

    for name in ("send", "reply", "edit", "notify"):
        assert hasattr(guards, name)


# --- Pre-split chunk lists --------------------------------------------------

def test_chunk_lists_are_not_stringified():
    """Passing a list where a string was expected showed ['a\\nb'] in chat."""
    from rigmon.bot.guards import _as_chunks

    chunks = _as_chunks(["<pre>one</pre>", "<pre>two</pre>"])
    assert chunks == ["<pre>one</pre>", "<pre>two</pre>"]
    for chunk in chunks:
        assert "[" not in chunk
        assert "\\n" not in chunk


def test_chunk_list_entries_are_kept_intact():
    """Each entry is already a complete message and must not be re-split."""
    from rigmon.bot.guards import _as_chunks

    body = "<pre>" + "\n".join(f"line {i}" for i in range(50)) + "</pre>"
    assert _as_chunks([body]) == [body]


def test_a_plain_string_is_still_split():
    from rigmon.bot.guards import _as_chunks

    long_text = "\n".join("x" * 200 for _ in range(100))
    assert len(_as_chunks(long_text)) > 1


def test_empty_and_none_produce_nothing():
    from rigmon.bot.guards import _as_chunks

    assert _as_chunks(None) == []
    assert _as_chunks("") == []
    assert _as_chunks(["", "   "]) == []


def test_log_body_returns_chunks_not_a_string(tmp_path):
    """The /log path must hand back a list, one <pre> per message."""
    import asyncio
    import inspect

    from rigmon.bot.handlers import diagnostics

    assert inspect.iscoroutinefunction(diagnostics._log_body)

    class FakeSettings:
        home = tmp_path

    log = tmp_path / "bot_log.log"
    log.write_text("\n".join(f"line {i}" for i in range(500)), encoding="utf-8")

    chunks = asyncio.run(diagnostics._log_body(FakeSettings(), 500))
    assert isinstance(chunks, list)
    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk.count("<pre>") == chunk.count("</pre>") == 1
