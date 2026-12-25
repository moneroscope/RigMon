"""Shared pytest configuration."""

import pytest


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
