"""The .example files work as shipped and list every setting the bot reads."""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

from rigmon.infra import ini

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "config.ini.example"
UPDATER = ROOT / "config_updater_prod.ini.example"
WATCHER = ROOT / "config_watcher.ini.example"

REQUIRED = {
    ("MainConfig", "Wallet"): "4WALLET",
    ("MainConfig", "TelegramId"): "42",
    ("TelegramConfig", "TokenPROD"): "1:token",
    ("APIConfig", "MainNodeURL"): "http://127.0.0.1",
    ("APIConfig", "BearerTokenPROD"): "bearer",
}


def _keys(path: Path) -> set[tuple[str, str]]:
    parser = ini._load(path)
    return {(section, key) for section in parser.sections() for key in parser[section]}


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """The examples copied into place, with only the required values added."""
    monkeypatch.setenv("RIGMON_HOME", str(tmp_path))
    import rigmon.settings as settings_module

    for name in settings_module.ENV_OVERRIDES.values():
        monkeypatch.delenv(name, raising=False)
    importlib.reload(settings_module)
    for path in (MAIN, UPDATER, WATCHER):
        (tmp_path / path.name.removesuffix(".example")).write_bytes(path.read_bytes())
    for (section, key), value in REQUIRED.items():
        ini.set_value(settings_module.MAIN_CONFIG, section, key, value)
    yield settings_module
    monkeypatch.delenv("RIGMON_HOME", raising=False)
    importlib.reload(settings_module)


def test_the_bot_loads_with_only_the_required_values_filled_in(installed):
    settings = installed.load()
    assert set(settings.software) == {"p2pool", "xmrig", "xmrig-proxy", "monerod"}
    assert settings.node_script is None
    assert settings.heartbeat_url == ""


def test_the_main_example_lists_exactly_the_settings_the_bot_reads():
    source = (ROOT / "rigmon" / "settings.py").read_text(encoding="utf-8")
    loader = source[source.index("def load()") :]
    read = set(re.findall(r'MAIN_CONFIG,\s*"(\w+)",\s*"(\w+)"', loader))
    read |= set(re.findall(r'_(?:get|require|read_float)\("(\w+)", "(\w+)"', loader))
    read |= {
        (section, prefix + suffix)
        for section, prefix in (("TelegramConfig", "Token"), ("APIConfig", "BearerToken"))
        for suffix in ("PROD", "DEV")
    }
    assert _keys(MAIN) == read


def test_the_updater_example_lists_every_setting_the_bot_reads():
    source = (ROOT / "rigmon" / "settings.py").read_text(encoding="utf-8")
    read = set(re.findall(r'read_value\(config_file, name, "(\w+)"\)', source))
    assert {key for _, key in _keys(UPDATER)} == read


def test_the_stop_file_example_matches_what_the_bot_derives(installed, tmp_path):
    """The comment on StopFile promises this folder and file name."""
    text = UPDATER.read_text(encoding="utf-8")
    line = re.search(r"^;\s+(P2PoolDataDir = .+)$", text, re.MULTILINE).group(1)
    promised = re.search(r"^; and uses\s+(\S+)$", text, re.MULTILINE).group(1)
    config = tmp_path / "node.psd1"
    config.write_text(f"@{{\n{line}\n}}\n", encoding="utf-8")
    assert installed._stop_file(config, tmp_path) == Path(promised)
