"""Thread-safe, atomic INI file access.

Replaces the old ``ini_processor`` module. Two behavioural changes worth
knowing about:

* ``set_value`` and ``append_value`` are now separate functions. The old
  ``add_values_to_ini_file_by_section_and_key`` did both depending on
  whether the key already existed, which meant writing a scalar key twice
  silently produced ``"old,new"``.
* Writes go through a temp file and ``os.replace``, so a reader can never
  observe a half-written file.
* Writes keep your comments and layout. ``configparser.write`` regenerates the
  whole file and drops every comment, so the first ``/interval`` or
  ``/watch`` stripped every note out of config.ini. Writes now edit the one
  line they change; see :func:`_set_in_text`.
"""

from __future__ import annotations

import configparser
import logging
import os
import re
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

# Guards every read and write in this module. The watcher used to run on its
# own thread and race the event loop here; it no longer does, but handlers can
# still interleave with JobQueue callbacks, so the lock stays.
_lock = threading.RLock()


class CaseSensitiveParser(configparser.RawConfigParser):
    """Preserves PascalCase key names instead of lowercasing them."""

    def optionxform(self, optionstr: str) -> str:
        return optionstr


def exists(path: str | Path) -> bool:
    return Path(path).is_file()


def _load(path: str | Path) -> CaseSensitiveParser:
    parser = CaseSensitiveParser()
    if exists(path):
        parser.read(path, encoding="utf-8")
    return parser


def _save(parser: CaseSensitiveParser, path: str | Path) -> None:
    """Write atomically: temp file in the same directory, then rename."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        parser.write(handle)
    os.replace(tmp, target)


def read_value(path: str | Path, section: str, key: str) -> str | None:
    """Return a single value, or None if the file, section or key is absent."""
    with _lock:
        parser = _load(path)
        if parser.has_section(section) and parser.has_option(section, key):
            value = parser.get(section, key).strip()
            return value or None
        logger.debug("Key %r not found in section %r of %s", key, section, path)
        return None


def read_list(path: str | Path, section: str, key: str) -> list[str]:
    """Return a comma-separated value as a list of stripped, non-empty items."""
    raw = read_value(path, section, key)
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip()]


# Same leniency as configparser's own header pattern: anything after the
# closing bracket, such as "[Alerts] ; thresholds", is ignored.
_SECTION_RE = re.compile(r"^\s*\[(?P<name>[^\]]+)\]")
_COMMENT_PREFIXES = ("#", ";")


def _key_pattern(key: str) -> re.Pattern[str]:
    """Matches ``key = value`` or ``key: value``, capturing everything up to
    and including the delimiter and its trailing spaces as ``head``."""
    return re.compile(rf"^(?P<head>\s*{re.escape(key)}\s*[=:][ \t]*)(?P<value>.*?)(?P<eol>\r?\n?)$")


def _set_in_text(text: str, section: str, key: str, value: str) -> str:
    """Return ``text`` with one key set, every other line untouched.

    * An existing key keeps its spacing and position; only the value changes.
      Indented continuation lines of a multi-line value are dropped with it.
    * A missing key is added after the last setting of its section, ahead of
      any blank lines or comments that introduce the next section.
    * A missing section is appended at the end.
    """
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    key_re = _key_pattern(key)

    in_section = False
    section_start: int | None = None
    last_setting: int | None = None
    index = 0
    while index < len(lines):
        raw = lines[index].lstrip("﻿") if index == 0 else lines[index]
        header = _SECTION_RE.match(raw)
        if header:
            if in_section:
                break
            in_section = header.group("name").strip() == section
            if in_section:
                section_start = last_setting = index
            index += 1
            continue

        if in_section:
            stripped = raw.strip()
            match = key_re.match(raw)
            if match and not stripped.startswith(_COMMENT_PREFIXES):
                eol = match.group("eol") or newline
                lines[index] = f"{match.group('head')}{value}{eol}"
                # Drop continuation lines belonging to the old value.
                following = index + 1
                while (
                    following < len(lines)
                    and lines[following][:1] in (" ", "\t")
                    and lines[following].strip()
                    and not lines[following].strip().startswith(_COMMENT_PREFIXES)
                ):
                    del lines[following]
                return "".join(lines)
            if stripped and not stripped.startswith(_COMMENT_PREFIXES):
                last_setting = index
        index += 1

    new_line = f"{key} = {value}{newline}"
    if section_start is not None:
        insert_at = (last_setting if last_setting is not None else section_start) + 1
        if insert_at > 0 and not lines[insert_at - 1].endswith(("\n", "\r")):
            lines[insert_at - 1] += newline
        lines.insert(insert_at, new_line)
        return "".join(lines)

    # Section absent: append it, separated from what came before.
    prefix = "".join(lines)
    if prefix and not prefix.endswith(("\n", "\r")):
        prefix += newline
    if prefix.strip():
        prefix += newline
    return f"{prefix}[{section}]{newline}{new_line}"


def _write_text(path: str | Path, text: str) -> None:
    """Write atomically: temp file in the same directory, then rename."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)
    os.replace(tmp, target)


def _reads_back(text: str, section: str, key: str, value: str) -> bool:
    """Whether a parser sees exactly ``value`` in the edited text."""
    parser = CaseSensitiveParser()
    try:
        parser.read_string(text.lstrip("﻿"))
    except configparser.Error:
        return False
    if not (parser.has_section(section) and parser.has_option(section, key)):
        return False
    return parser.get(section, key).strip() == str(value).strip()


def set_value(path: str | Path, section: str, key: str, value: str) -> None:
    """Overwrite a key, keeping comments and layout. Creates file and section.

    The edited text is parsed before it is written. If the line edit somehow
    produced something a parser reads differently — an unusual layout this
    did not anticipate — it falls back to a full rewrite, which loses comments
    but is guaranteed correct, and says so in the log.
    """
    value = str(value)
    with _lock:
        target = Path(path)
        try:
            # newline="" keeps \r\n as-is, so a file edited in Notepad keeps
            # its Windows line endings.
            if target.is_file():
                with open(target, encoding="utf-8", newline="") as handle:
                    original = handle.read()
            else:
                original = ""
        except OSError as exc:
            logger.warning("Could not read %s before writing: %s", path, exc)
            original = ""

        edited = _set_in_text(original, section, key, value)
        if _reads_back(edited, section, key, value):
            _write_text(target, edited)
            return

        logger.warning(
            "Could not edit [%s] %s in %s in place; rewriting the file, which "
            "drops its comments",
            section,
            key,
            path,
        )
        parser = _load(path)
        if not parser.has_section(section):
            parser.add_section(section)
        parser.set(section, key, value)
        _save(parser, path)


def append_value(path: str | Path, section: str, key: str, value: str) -> bool:
    """Add one item to a comma-separated key. Returns False if already present."""
    with _lock:
        current = read_list(path, section, key)
        if value in current:
            return False
        current.append(value)
        set_value(path, section, key, ",".join(current))
        return True


def remove_value(path: str | Path, section: str, key: str, value: str) -> bool:
    """Drop one item from a comma-separated key. Returns False if not present."""
    with _lock:
        current = read_list(path, section, key)
        if value not in current:
            return False
        current.remove(value)
        set_value(path, section, key, ",".join(current))
        return True


def read_bool(path: str | Path, section: str, key: str, default: bool = False) -> bool:
    """Parse a boolean value leniently. Unparseable values return the default."""
    raw = read_value(path, section, key)
    if raw is None:
        return default
    lowered = raw.strip().lower()
    if lowered in {"true", "yes", "1", "t", "y", "on"}:
        return True
    if lowered in {"false", "no", "0", "f", "n", "off"}:
        return False
    logger.warning("Cannot parse %r as boolean in %s; using %s", raw, path, default)
    return default


def read_int(path: str | Path, section: str, key: str, default: int) -> int:
    raw = read_value(path, section, key)
    if raw is None:
        return default
    try:
        return int(raw.strip())
    except ValueError:
        logger.warning("Cannot parse %r as int in %s; using %d", raw, path, default)
        return default


def toggle_bool(path: str | Path, section: str, key: str) -> bool | None:
    """Flip a boolean key. Returns the new value, or None if the key is absent."""
    with _lock:
        parser = _load(path)
        if not (parser.has_section(section) and parser.has_option(section, key)):
            logger.error("Cannot toggle missing key %s/%s in %s", section, key, path)
            return None
        new_value = not read_bool(path, section, key)
        set_value(path, section, key, str(new_value))
        return new_value
