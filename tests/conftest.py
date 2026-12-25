"""Shared pytest configuration."""

import pytest


@pytest.fixture(autouse=True)
def _private_config_folder(monkeypatch, tmp_path_factory):
    """Point every config path at a temporary folder.

    The paths default to the working directory. Run from a real bot folder,
    tests that change an interval used to write it into the operator's own
    config_watcher.ini.
    """
    from rigmon import settings

    home = tmp_path_factory.mktemp("rigmon_home")
    monkeypatch.setattr(settings, "BASE_DIR", home)
    for name in ("MAIN_CONFIG", "WATCHER_CONFIG", "PROD_CONFIG", "DEV_CONFIG"):
        monkeypatch.setattr(settings, name, home / getattr(settings, name).name)


@pytest.fixture(autouse=True)
def _reset_http_client():
    """Drop the shared httpx client so it never leaks between tests.

    Tests that need a client install a mocked one via monkeypatch, which
    restores the attribute automatically; this clears anything else.
    """
    yield
    from rigmon.infra import http

    http._client = None
    http._failures.clear()
    http.clear_cache()
