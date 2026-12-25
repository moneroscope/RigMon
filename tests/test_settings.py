"""Settings tests: env override, validation, and no hardcoded secrets."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest


@pytest.fixture
def rigmon_home(tmp_path, monkeypatch):
    """Point the settings module at a temp directory."""
    monkeypatch.setenv("RIGMON_HOME", str(tmp_path))
    import rigmon.settings as settings_module

    importlib.reload(settings_module)
    yield tmp_path, settings_module
    monkeypatch.delenv("RIGMON_HOME", raising=False)
    importlib.reload(settings_module)


def write_valid_config(settings_module, overrides=None):
    from rigmon.infra import ini

    values = {
        ("MainConfig", "Environment"): "DEV",
        ("MainConfig", "Wallet"): "4WALLET",
        ("MainConfig", "TelegramId"): "42",
        ("TelegramConfig", "TokenDEV"): "1:devtoken",
        ("TelegramConfig", "TokenPROD"): "1:prodtoken",
        ("APIConfig", "MainNodeURL"): "http://127.0.0.1",
        ("APIConfig", "XmrigProxyNodePort"): "18089",
        ("APIConfig", "XmrigProxyApiPort"): "15666",
        ("APIConfig", "BearerTokenDEV"): "devbearer",
        ("APIConfig", "BearerTokenPROD"): "prodbearer",
    }
    values.update(overrides or {})
    for (section, key), value in values.items():
        ini.set_value(settings_module.MAIN_CONFIG, section, key, value)


def test_bootstrap_writes_blank_values_and_stops(rigmon_home):
    """A fresh install must not contain working credentials."""
    tmp_path, settings_module = rigmon_home
    with pytest.raises(settings_module.ConfigError, match="Fill it in"):
        settings_module.bootstrap()

    content = Path(settings_module.MAIN_CONFIG).read_text()
    assert "TokenPROD = \n" in content or "TokenPROD =\n" in content
    assert "Wallet = \n" in content or "Wallet =\n" in content
    # No colon-separated Telegram token shape anywhere in the generated file.
    assert ":AA" not in content


def test_source_contains_no_credentials():
    """Regression guard for the leak in the previous config.py."""
    import re

    root = Path(__file__).resolve().parent.parent / "rigmon"
    token_pattern = re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{30,}\b")
    monero_address = re.compile(r"\b4[0-9AB][1-9A-HJ-NP-Za-km-z]{93}\b")
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert not token_pattern.search(text), f"Telegram token in {path}"
        assert not monero_address.search(text), f"Monero address in {path}"


def test_load_reads_the_environment_specific_token(rigmon_home):
    _, settings_module = rigmon_home
    write_valid_config(settings_module)
    settings = settings_module.load()
    assert settings.telegram_token == "1:devtoken"
    assert settings.bearer_token == "devbearer"


def test_environment_variable_overrides_the_ini(rigmon_home, monkeypatch):
    _, settings_module = rigmon_home
    write_valid_config(settings_module)
    monkeypatch.setenv("RIGMON_TOKEN_DEV", "9:fromenv")
    assert settings_module.load().telegram_token == "9:fromenv"


def test_missing_required_key_raises_with_the_env_var_name(rigmon_home):
    _, settings_module = rigmon_home
    write_valid_config(settings_module, {("MainConfig", "Wallet"): ""})
    with pytest.raises(settings_module.ConfigError, match="RIGMON_WALLET"):
        settings_module.load()


def test_non_integer_telegram_id_is_rejected(rigmon_home):
    _, settings_module = rigmon_home
    write_valid_config(settings_module, {("MainConfig", "TelegramId"): "not-a-number"})
    with pytest.raises(settings_module.ConfigError, match="TelegramId"):
        settings_module.load()


def test_unknown_environment_is_rejected(rigmon_home):
    _, settings_module = rigmon_home
    write_valid_config(settings_module, {("MainConfig", "Environment"): "STAGING"})
    with pytest.raises(settings_module.ConfigError, match="PROD or DEV"):
        settings_module.load()


def test_api_base_switches_on_the_closed_flag(rigmon_home):
    _, settings_module = rigmon_home
    write_valid_config(settings_module, {("APIConfig", "MainNodeURL"): "https://rig.example"})
    settings = settings_module.load()
    assert settings.api_base(closed=True) == "http://127.0.0.1"
    assert settings.api_base(closed=False) == "https://rig.example"


def test_bootstrap_watcher_defaults_to_inactive(rigmon_home):
    """A fresh watcher config must not start notifying immediately."""
    _, settings_module = rigmon_home
    settings_module.bootstrap_watcher()
    from rigmon.infra import ini

    assert ini.read_bool(settings_module.WATCHER_CONFIG, "WatcherActive", "Active") is False
