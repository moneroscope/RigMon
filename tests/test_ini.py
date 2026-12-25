"""INI layer tests: atomic writes, set/append separation, lenient parsing."""

from __future__ import annotations

import pytest

from rigmon.infra import ini


@pytest.fixture
def config(tmp_path):
    return tmp_path / "test.ini"


def test_read_value_on_missing_file_returns_none(config):
    assert ini.read_value(config, "Section", "Key") is None


def test_set_value_creates_file_and_section(config):
    ini.set_value(config, "Section", "Key", "value")
    assert ini.read_value(config, "Section", "Key") == "value"


def test_set_value_overwrites_rather_than_appending(config):
    """The old add_values_* produced 'first,second' for a scalar key."""
    ini.set_value(config, "Section", "Key", "first")
    ini.set_value(config, "Section", "Key", "second")
    assert ini.read_value(config, "Section", "Key") == "second"


def test_keys_keep_their_case(config):
    ini.set_value(config, "MainConfig", "TelegramId", "1")
    assert "TelegramId" in config.read_text()


def test_append_value_builds_a_list_and_rejects_duplicates(config):
    assert ini.append_value(config, "S", "Miners", "a") is True
    assert ini.append_value(config, "S", "Miners", "b") is True
    assert ini.append_value(config, "S", "Miners", "a") is False
    assert ini.read_list(config, "S", "Miners") == ["a", "b"]


def test_remove_value(config):
    ini.set_value(config, "S", "Miners", "a,b,c")
    assert ini.remove_value(config, "S", "Miners", "b") is True
    assert ini.remove_value(config, "S", "Miners", "zz") is False
    assert ini.read_list(config, "S", "Miners") == ["a", "c"]


def test_read_list_strips_whitespace_and_empties(config):
    ini.set_value(config, "S", "Miners", " a , ,b ,")
    assert ini.read_list(config, "S", "Miners") == ["a", "b"]


def test_read_list_on_empty_value(config):
    ini.set_value(config, "S", "Miners", "")
    assert ini.read_list(config, "S", "Miners") == []


@pytest.mark.parametrize(
    "raw,expected",
    [("True", True), ("true", True), ("yes", True), ("1", True), ("on", True),
     ("False", False), ("no", False), ("0", False), ("off", False)],
)
def test_read_bool_accepts_common_spellings(config, raw, expected):
    ini.set_value(config, "S", "Flag", raw)
    assert ini.read_bool(config, "S", "Flag", default=None) is expected


def test_read_bool_falls_back_on_garbage(config):
    ini.set_value(config, "S", "Flag", "maybe")
    assert ini.read_bool(config, "S", "Flag", default=True) is True


def test_read_int_falls_back_on_garbage(config):
    ini.set_value(config, "S", "Interval", "soon")
    assert ini.read_int(config, "S", "Interval", 300) == 300


def test_toggle_bool_flips_and_persists(config):
    ini.set_value(config, "S", "Active", "False")
    assert ini.toggle_bool(config, "S", "Active") is True
    assert ini.read_bool(config, "S", "Active") is True
    assert ini.toggle_bool(config, "S", "Active") is False


def test_toggle_bool_on_missing_key_returns_none(config):
    assert ini.toggle_bool(config, "Nope", "Nope") is None


# --- Comments and layout survive a write -------------------------------------------
# Real failure: configparser.write regenerates the file, so the first /interval
# or /watch stripped every comment out of config.ini.

ANNOTATED = """\
; RigMon config. Keep this note.

[Alerts]
; How often the alarm job runs.
CheckIntervalSecs = 120
TempWarnCelsius = 80   ; not an inline comment to configparser, part of the value

; --- Next section explains itself ---
[MinersToWatch]
; Comma-separated.
Miners = rig-a, rig-b
"""


def test_updating_a_value_keeps_every_comment(config):
    config.write_text(ANNOTATED, encoding="utf-8")
    ini.set_value(config, "Alerts", "CheckIntervalSecs", "300")
    text = config.read_text(encoding="utf-8")
    assert "CheckIntervalSecs = 300" in text
    assert text.replace("CheckIntervalSecs = 300", "CheckIntervalSecs = 120") == ANNOTATED


def test_only_the_key_in_the_named_section_changes(config):
    config.write_text(
        "[A]\nKey = 1\n\n[B]\nKey = 2\n", encoding="utf-8"
    )
    ini.set_value(config, "B", "Key", "9")
    assert config.read_text(encoding="utf-8") == "[A]\nKey = 1\n\n[B]\nKey = 9\n"


def test_a_new_key_goes_into_its_section_before_the_next_comment(config):
    config.write_text(ANNOTATED, encoding="utf-8")
    ini.set_value(config, "Alerts", "Enabled", "True")
    text = config.read_text(encoding="utf-8")
    assert ini.read_value(config, "Alerts", "Enabled") == "True"
    assert text.index("Enabled = True") < text.index("; --- Next section")
    assert "; How often the alarm job runs." in text


def test_a_new_section_is_appended_and_nothing_else_moves(config):
    config.write_text(ANNOTATED, encoding="utf-8")
    ini.set_value(config, "Supervisor", "Enabled", "True")
    text = config.read_text(encoding="utf-8")
    assert text.startswith(ANNOTATED)
    assert text.endswith("[Supervisor]\nEnabled = True\n")


def test_list_edits_keep_comments(config):
    """/watch and /unwatch go through append_value and remove_value."""
    config.write_text(ANNOTATED, encoding="utf-8")
    ini.append_value(config, "MinersToWatch", "Miners", "rig-c")
    ini.remove_value(config, "MinersToWatch", "Miners", "rig-a")
    assert ini.read_list(config, "MinersToWatch", "Miners") == ["rig-b", "rig-c"]
    assert "; Comma-separated." in config.read_text(encoding="utf-8")


def test_a_commented_out_key_is_not_mistaken_for_the_real_one(config):
    config.write_text("[S]\n; Key = old example\nKey = 1\n", encoding="utf-8")
    ini.set_value(config, "S", "Key", "2")
    assert config.read_text(encoding="utf-8") == "[S]\n; Key = old example\nKey = 2\n"


def test_a_similar_key_name_is_not_touched(config):
    config.write_text("[S]\nActiveX = 1\nActive = 1\n", encoding="utf-8")
    ini.set_value(config, "S", "Active", "0")
    assert config.read_text(encoding="utf-8") == "[S]\nActiveX = 1\nActive = 0\n"


def test_windows_line_endings_are_kept(config):
    config.write_bytes(b"; note\r\n[S]\r\nKey = 1\r\n")
    ini.set_value(config, "S", "Key", "2")
    ini.set_value(config, "S", "Other", "3")
    raw = config.read_bytes()
    assert b"\n" not in raw.replace(b"\r\n", b"")
    assert ini.read_value(config, "S", "Key") == "2"
    assert ini.read_value(config, "S", "Other") == "3"


def test_spacing_around_the_delimiter_is_kept(config):
    config.write_text("[S]\nKey:value\n", encoding="utf-8")
    ini.set_value(config, "S", "Key", "new")
    assert config.read_text(encoding="utf-8") == "[S]\nKey:new\n"


def test_toggle_keeps_comments(config):
    config.write_text("[S]\n; flag\nActive = False\n", encoding="utf-8")
    ini.toggle_bool(config, "S", "Active")
    assert config.read_text(encoding="utf-8") == "[S]\n; flag\nActive = True\n"


def test_write_leaves_no_temp_file_behind(config):
    ini.set_value(config, "S", "K", "v")
    assert not list(config.parent.glob("*.tmp"))


def test_concurrent_readers_never_see_a_partial_file(config):
    """The old writer truncated the file, so a reader could see it empty."""
    import threading

    ini.set_value(config, "WatcherActive", "Active", "True")
    observed: list[str | None] = []
    stop = threading.Event()

    def writer():
        for index in range(200):
            ini.set_value(config, "WatcherActive", "Active", str(index % 2 == 0))
        stop.set()

    def reader():
        while not stop.is_set():
            observed.append(ini.read_value(config, "WatcherActive", "Active"))

    threads = [threading.Thread(target=writer), threading.Thread(target=reader)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert observed
    assert all(value in {"True", "False"} for value in observed)
