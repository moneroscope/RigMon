"""Shared fakes for driving real handlers without Telegram.

Unit tests cover the functions handlers call; these let tests cover the handler
bodies. That distinction matters: several bugs shipped with a green suite
because nothing exercised a handler body — deleted formatters, a stray
``parse_mode``, a version display whose patch never applied.
"""

from __future__ import annotations

from rigmon.settings import AlertSettings, Settings, SoftwarePaths


class FakeQuery:
    """Stands in for a CallbackQuery, recording what was rendered."""

    def __init__(self, data: str):
        self.data = data
        self.edits: list[str] = []
        self.markups: list[object] = []
        self.answered = False
        self.keyboard_cleared = False
        self.message = type("M", (), {"chat_id": 1, "message_id": 1})()

    async def answer(self):
        self.answered = True

    async def edit_message_text(self, text, **kwargs):
        self.edits.append(text)
        self.markups.append(kwargs.get("reply_markup"))

    async def edit_message_reply_markup(self, reply_markup=None, **kwargs):
        self.keyboard_cleared = reply_markup is None

    @property
    def last(self) -> str:
        return self.edits[-1] if self.edits else ""

    @property
    def last_markup(self):
        return self.markups[-1] if self.markups else None

    def labels(self) -> list[str]:
        markup = self.last_markup
        if markup is None:
            return []
        return [b.text for row in markup.inline_keyboard for b in row]


class FakeBot:
    def __init__(self):
        self.sent: list[str] = []
        self.markups: list[object] = []
        # (chat_id, message_id, text) for every edit by id.
        self.edited: list[tuple[int, int, str]] = []
        self.pinned: list[int] = []
        self.unpinned: list[int] = []
        # Set to make edits fail as if the message had been deleted.
        self.messages_gone = False

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append(text)
        self.markups.append(kwargs.get("reply_markup"))
        return type("Sent", (), {"message_id": 100 + len(self.sent), "chat_id": chat_id})()

    async def edit_message_text(self, chat_id=None, message_id=None, text="", **kwargs):
        if self.messages_gone:
            from telegram.error import BadRequest

            raise BadRequest("Message to edit not found")
        self.edited.append((chat_id, message_id, text))

    async def pin_chat_message(self, chat_id, message_id, **kwargs):
        self.pinned.append(message_id)

    async def unpin_chat_message(self, chat_id, message_id=None, **kwargs):
        self.unpinned.append(message_id)


class FakeJob:
    def __init__(self, name):
        self.name = name
        self.removed = False

    def schedule_removal(self):
        self.removed = True


class FakeJobQueue:
    def __init__(self, names=()):
        self.names = list(names)
        self.scheduled: list[tuple[str, int]] = []
        self.removed: list[str] = []

    def get_jobs_by_name(self, name):
        return [FakeJob(name)] if name in self.names else []

    def run_repeating(self, callback, interval, first=None, name=None, job_kwargs=None):
        self.scheduled.append((name, interval))
        self.last_job_kwargs = job_kwargs
        if name not in self.names:
            self.names.append(name)


class FakeContext:
    def __init__(self, settings, bot_data=None, jobs=("watcher", "alerts")):
        self.bot_data = bot_data or {}
        self.bot_data["rig_state"] = type("S", (), {"settings": settings, "api_closed": True})()
        self.bot = FakeBot()
        self.user_data: dict = {}
        self.args: list[str] = []
        self.job_queue = FakeJobQueue(jobs)


class FakeMessage:
    def __init__(self, text=""):
        self.text = text
        self.replies: list[str] = []
        self.markups: list[object] = []

    async def reply_html(self, text, **kwargs):
        self.replies.append(text)
        self.markups.append(kwargs.get("reply_markup"))


class FakeUpdate:
    def __init__(self, query=None, message=None):
        self.callback_query = query
        self.message = message
        self.effective_chat = type("C", (), {"id": 1})()
        self.effective_user = type("U", (), {"id": 1, "username": "op"})()


def make_settings(tmp_path, **overrides) -> Settings:
    """A complete Settings for tests, with one configured package."""
    paths = SoftwarePaths(
        name="xmrig",
        git_url="https://api.github.com/repos/xmrig/xmrig/releases/latest",
        versions_folder=tmp_path / "versions",
        main_folder=tmp_path / "main",
    )
    base = dict(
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
    base.update(overrides)
    return Settings(**base)
