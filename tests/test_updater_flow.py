"""Behavioural tests for the /updater callback flow.

These exist because a patch adding the version display silently failed to
apply, the suite stayed green, and it was only caught by pressing the button in
Telegram. Nothing was exercising the handler body — only the functions it
calls. These drive the real callback with a fake query and assert on what the
user would actually see.
"""

from __future__ import annotations

import pytest

from rigmon.bot import keyboards
from rigmon.bot.handlers import updater as handler
from rigmon.services.updater import ReleaseAsset
from rigmon.settings import AlertSettings, Settings, SoftwarePaths

pytestmark = pytest.mark.asyncio


class FakeQuery:
    """Records what the handler renders."""

    def __init__(self, data: str):
        self.data = data
        self.edits: list[str] = []
        self.markups: list[object] = []
        self.answered = False
        self.message = type("M", (), {"chat_id": 1})()

    async def answer(self):
        self.answered = True

    async def edit_message_text(self, text, **kwargs):
        self.edits.append(text)
        self.markups.append(kwargs.get("reply_markup"))

    @property
    def last(self) -> str:
        return self.edits[-1] if self.edits else ""


class FakeContext:
    def __init__(self, settings):
        self.bot_data = {"rig_state": type("S", (), {"settings": settings})()}
        self.bot = None
        self.user_data = {}


class FakeUpdate:
    def __init__(self, query):
        self.callback_query = query
        self.effective_chat = type("C", (), {"id": 1})()
        self.message = None


def make_settings(tmp_path) -> Settings:
    paths = SoftwarePaths(
        name="xmrig",
        git_url="https://api.github.com/repos/xmrig/xmrig/releases/latest",
        versions_folder=tmp_path / "versions",
        main_folder=tmp_path / "main",
    )
    return Settings(
        environment="DEV",
        home=tmp_path,
        telegram_token="1:t",
        telegram_id=1,
        wallet="4W",
        node_url="http://127.0.0.1",
        node_port=18089,
        api_port=15666,
        bearer_token="b",
        sensor_library_folder=tmp_path / "sensors",
        cpu_sensor_names=(),
        vrm_sensor_names=(),
        moneroocean_miners=(),
        require_checksum=True,
        alerts=AlertSettings(),
        software={"xmrig": paths},
    )


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


def stub_release(monkeypatch, version="v6.26.0", checksum="ab" * 32):
    # The asset filename deliberately does NOT contain the version string, so
    # asserting on the version cannot pass by accidentally matching the
    # filename. An earlier version of this test did exactly that and stayed
    # green with the version display removed.
    monkeypatch.setattr(
        handler.updater,
        "peek_latest",
        lambda paths: ReleaseAsset(
            name="xmrig-windows-gcc-x64.zip",
            url="https://example/x.zip",
            expected_sha256=checksum,
            version=version,
        ),
    )
    monkeypatch.setattr(handler.updater, "installed_version", lambda paths: "2026-01-15")


async def run(data, settings):
    query = FakeQuery(data)
    await handler.on_updater_callback(FakeUpdate(query), FakeContext(settings))
    return query


# --- The version must reach the screen --------------------------------------

async def test_selecting_a_package_shows_the_version(settings, monkeypatch):
    stub_release(monkeypatch)
    query = await run("upd:select:xmrig", settings)
    assert "Latest version" in query.last
    assert "v6.26.0" in query.last


async def test_selecting_shows_the_release_file(settings, monkeypatch):
    stub_release(monkeypatch)
    query = await run("upd:select:xmrig", settings)
    assert "xmrig-windows-gcc-x64.zip" in query.last


async def test_the_installed_version_is_shown_for_comparison(settings, monkeypatch):
    stub_release(monkeypatch)
    query = await run("upd:select:xmrig", settings)
    assert "2026-01-15" in query.last


async def test_selecting_shows_the_checksum_status(settings, monkeypatch):
    stub_release(monkeypatch)
    query = await run("upd:select:xmrig", settings)
    assert "will be verified" in query.last


async def test_a_release_without_a_checksum_warns_up_front(settings, monkeypatch):
    stub_release(monkeypatch, checksum=None)
    query = await run("upd:select:xmrig", settings)
    assert "RequireChecksum" in query.last


async def test_the_confirm_button_names_the_version(settings, monkeypatch):
    stub_release(monkeypatch)
    query = await run("upd:select:xmrig", settings)
    labels = [b.text for row in query.markups[-1].inline_keyboard for b in row]
    assert any("v6.26.0" in label for label in labels)


async def test_a_failed_lookup_reports_the_reason(settings, monkeypatch):
    monkeypatch.setattr(handler.updater, "peek_latest", lambda paths: None)
    monkeypatch.setattr(handler.updater, "installed_version", lambda paths: None)
    monkeypatch.setattr(
        handler.updater, "last_error", lambda name: "GitHub API rate limit reached"
    )
    query = await run("upd:select:xmrig", settings)
    assert "rate limit" in query.last


async def test_the_query_is_always_answered(settings, monkeypatch):
    """An unanswered callback leaves a spinner on the button."""
    stub_release(monkeypatch)
    query = await run("upd:select:xmrig", settings)
    assert query.answered is True


async def test_an_unknown_package_is_rejected(settings):
    query = await run("upd:select:nonsense", settings)
    assert "Unknown package" in query.last


# --- Rollback discoverability ------------------------------------------------

def test_rollback_button_is_hidden_without_a_backup(settings):
    _, markup = handler._menu_content(settings)
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert not any("Roll back" in label for label in labels)


def test_rollback_button_appears_once_a_backup_exists(settings):
    """A recovery path you have to already know about is not a recovery path."""
    paths = settings.software["xmrig"]
    paths.main_folder.mkdir(parents=True, exist_ok=True)
    (paths.main_folder / "xmrig.exe.previous").write_bytes(b"old")

    _, markup = handler._menu_content(settings)
    labels = [b.text for row in markup.inline_keyboard for b in row]
    assert any("Roll back" in label for label in labels)


async def test_the_rollback_button_opens_the_rollback_screen(settings):
    paths = settings.software["xmrig"]
    paths.main_folder.mkdir(parents=True, exist_ok=True)
    (paths.main_folder / "xmrig.exe.previous").write_bytes(b"old")

    query = await run("upd:rollback", settings)
    assert "Roll back" in query.last
    assert "xmrig" in query.last


def test_the_rollback_screen_can_return_to_the_menu(settings):
    markup = keyboards.rollback_menu(("xmrig",))
    callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert f"{keyboards.NS_UPDATER}:menu" in callbacks


def test_rollback_screen_without_backups_explains_itself(settings):
    body, markup = handler._rollback_content(settings)
    assert "No previous versions" in body
    assert markup is None


async def test_the_menu_route_returns_to_the_package_list(settings):
    query = await run("upd:menu", settings)
    assert "Software Updater" in query.last
