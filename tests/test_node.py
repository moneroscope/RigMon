"""monerod and p2pool as one unit, driven through a supervising launch script."""

from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from fakes import FakeContext, FakeQuery, FakeUpdate, make_settings

from rigmon import settings as settings_module
from rigmon.bot import keyboards, maintenance
from rigmon.bot.handlers import admin
from rigmon.bot.handlers import processes as proc
from rigmon.bot.handlers import updater as updater_handler
from rigmon.services import node, processes
from rigmon.services.updater import UpdateResult
from rigmon.settings import NodeScript


@pytest.fixture
def settings(tmp_path):
    made = make_settings(tmp_path)
    base = made.software["xmrig"]
    script, config = tmp_path / "start.ps1", tmp_path / "node.psd1"
    script.write_text("", encoding="utf-8")
    config.write_text("@{}", encoding="utf-8")
    made.software.update(
        {
            "p2pool": replace(base, name="p2pool", launch_script=script, launch_config=config),
            "monerod": replace(base, name="monerod"),
            "xmrig-proxy": replace(base, name="xmrig-proxy"),
        }
    )
    base.main_folder.mkdir()
    return made


@pytest.fixture
def world(monkeypatch):
    """Fake running programs and a clock that only moves when the code sleeps."""
    state = {"up": set(), "now": 0.0, "on_sleep": lambda: None}

    def sleep(seconds):
        state["now"] += seconds
        state["on_sleep"]()

    monkeypatch.setattr(node, "running", lambda: [n for n in node.PROGRAMS if n in state["up"]])
    monkeypatch.setattr(node.time, "monotonic", lambda: state["now"])
    monkeypatch.setattr(node.time, "sleep", sleep)
    return state


@pytest.fixture
def launch(monkeypatch):
    """Replaces PowerShell. ``exited`` makes the script end at once."""
    record = {"commands": [], "exited": False, "effect": lambda: None}

    class Launched:
        def __init__(self, command, **kwargs):
            record["commands"].append(command)
            record["effect"]()

        def poll(self):
            return 1 if record["exited"] else None

    monkeypatch.setattr(node.subprocess, "Popen", Launched)
    return record


# --- Settings ---------------------------------------------------------------

def test_the_stop_file_defaults_to_the_p2pool_folder(settings):
    assert settings.node_script.stop_file == settings.software["p2pool"].main_folder / "stop.request"


@pytest.mark.parametrize(
    ("text", "encoding"),
    [
        ("@{\n    P2PoolDir = 'C:\\bin'\n    P2PoolDataDir   = 'D:\\data dir'\n}", "utf-8"),
        ("@{\r\n  p2pooldatadir = \"D:\\data dir\\\" # where\r\n}", "utf-8-sig"),
        ("@{ P2PoolDataDir = 'D:\\data dir' }", "utf-16"),
        ("# P2PoolDataDir = 'C:\\old'\n<#\nP2PoolDataDir = 'C:\\old'\n#>\n"
         "@{\nP2PoolDataDir = 'D:\\data dir'\n}", "utf-8"),
    ],
)
def test_the_stop_file_follows_the_scripts_data_folder(settings, text, encoding):
    settings.node_script.config.write_bytes(text.encode(encoding))
    assert settings.node_script.stop_file == Path("D:\\data dir") / "stop.request"


def test_an_explicit_stop_file_wins(settings, tmp_path):
    settings.node_script.config.write_text("@{ P2PoolDataDir = 'D:\\data' }", encoding="utf-8")
    settings.software["p2pool"] = replace(
        settings.software["p2pool"], stop_file=tmp_path / "mine.txt"
    )
    assert settings.node_script.stop_file == tmp_path / "mine.txt"


def test_a_missing_launch_config_falls_back(settings):
    settings.node_script.config.unlink()
    assert settings.node_script.stop_file.parent == settings.software["p2pool"].main_folder


def test_without_a_launch_config_nothing_changes(settings):
    settings.software["p2pool"] = replace(settings.software["p2pool"], launch_config=None)
    assert settings.node_script is None


def test_the_keys_are_read_from_the_updater_config(tmp_path):
    ini = tmp_path / "updater.ini"
    ini.write_text(
        "[p2pool]\nGitUrl = u\nVersionsFolder = v\nMainFolder = m\n"
        "MonerodPackage = s.ps1\nLaunchConfig = n.psd1\nStopFile = x\\stop.request\n",
        encoding="utf-8",
    )
    paths = settings_module._software_paths(ini, "p2pool")
    assert paths.launch_config.name == "n.psd1"
    assert paths.stop_file.name == "stop.request"


# --- Stopping ---------------------------------------------------------------

def test_stop_waits_for_both_programs_and_the_script(settings, world):
    script = settings.node_script
    world["up"] = {"monerod", "p2pool"}
    steps = []

    def progress():
        steps.append(set(world["up"]))
        if len(steps) == 2:
            world["up"].discard("p2pool")
        elif len(steps) == 5:
            world["up"].discard("monerod")
        elif len(steps) == 7:
            script.stop_file.unlink()

    world["on_sleep"] = progress
    assert node.stop(script) == ""
    assert len(steps) == 7


def test_a_node_that_will_not_stop_is_never_killed(settings, world, monkeypatch):
    monkeypatch.setattr(processes, "kill_program", lambda *a, **k: pytest.fail("killed"))
    world["up"] = {"monerod"}
    problem = node.stop(settings.node_script)
    assert "monerod did not stop" in problem
    assert not settings.node_script.stop_file.exists()


def test_stopping_a_stopped_node_leaves_no_request_behind(settings, world):
    assert node.stop(settings.node_script) == ""
    assert not settings.node_script.stop_file.exists()


# --- Starting ---------------------------------------------------------------

def test_start_succeeds_once_monerod_runs(settings, world, launch):
    launch["effect"] = lambda: world["up"].add("monerod")
    assert node.start(settings.node_script) == ""


@pytest.mark.parametrize("up", [{"monerod"}, {"p2pool"}, {"monerod", "p2pool"}])
def test_start_refuses_while_either_runs(settings, world, launch, up):
    world["up"] = up
    assert "already running" in node.start(settings.node_script)
    assert not launch["commands"]


def test_a_monerod_that_dies_at_once_is_not_reported_as_started(settings, world, launch):
    launch["effect"] = lambda: world["up"].add("monerod")
    world["on_sleep"] = lambda: (world["up"].clear(), launch.update(exited=True))
    assert "ended" in node.start(settings.node_script)


def test_a_missing_script_is_named(settings, world, launch, tmp_path):
    script = NodeScript(tmp_path / "gone.ps1", tmp_path / "node.psd1", tmp_path / "stop")
    assert "gone.ps1" in node.start(script)
    assert not launch["commands"]


def test_a_start_that_hangs_gives_up(settings, world, launch):
    assert "not running after" in node.start(settings.node_script)


def test_the_window_closes_and_quotes_are_escaped(tmp_path):
    folder = tmp_path / "it's here"
    command = node._command(NodeScript(folder / "a.ps1", folder / "b", folder / "c"), folder)
    assert "-NoExit" not in command
    assert "it''s here" in command[-1]


@pytest.mark.skipif(sys.platform != "win32", reason="needs PowerShell")
def test_the_real_powershell_reports_the_scripts_own_error(settings, monkeypatch, tmp_path):
    monkeypatch.setattr(node, "running", lambda: [])
    monkeypatch.setattr(node.tempfile, "gettempdir", lambda: str(tmp_path))
    # Not what is tested here, and it differs from PC to PC.
    monkeypatch.setenv("PSExecutionPolicyPreference", "Bypass")
    settings.node_script.script.write_text(
        "param([string]$Name) throw \"no folder for $Name\"", encoding="utf-8"
    )
    settings.node_script.config.write_text("@{ Name = 'rig-a' }", encoding="utf-8")
    # As when the bot is started from PowerShell 7: its modules come first, and
    # Windows PowerShell cannot load Import-PowerShellDataFile from them.
    newer = tmp_path / "modules" / "Microsoft.PowerShell.Utility"
    newer.mkdir(parents=True)
    (newer / "Microsoft.PowerShell.Utility.psd1").write_text(
        "@{ ModuleVersion = '7.0.0.0'; GUID = '1da87e53-152b-403e-98dc-74d7b4d63d59'; "
        "PowerShellVersion = '7.0'; CmdletsToExport = 'Import-PowerShellDataFile' }",
        encoding="utf-8",
    )
    monkeypatch.setenv("PSModulePath", f"{newer.parent};{os.environ.get('PSModulePath', '')}")
    assert "no folder for rig-a" in node.start(settings.node_script)


def test_powershell_is_started_without_the_callers_modules(monkeypatch, tmp_path):
    script, started = tmp_path / "start.ps1", {}
    script.write_text("", encoding="utf-8")
    monkeypatch.setenv("PSModulePath", "C:\\other")
    monkeypatch.setattr(
        processes.subprocess, "Popen", lambda command, **options: started.update(options)
    )
    assert processes.run_powershell_script(script)
    names = {name.lower() for name in started["env"]}
    assert "psmodulepath" not in names
    assert "path" in names


# --- /updater and rollback --------------------------------------------------

@pytest.fixture
def calls(monkeypatch):
    log: list[str] = []
    monkeypatch.setattr(node, "stop", lambda s: log.append("stop node") or "")
    monkeypatch.setattr(node, "start", lambda s: log.append("start node") or "")
    for name in list(updater_handler._KILLERS):
        monkeypatch.setitem(
            updater_handler._KILLERS, name, lambda n=name: log.append(f"kill {n}") or True
        )
    monkeypatch.setattr(
        processes, "start_program", lambda exe: log.append(f"start {exe.stem}") or True
    )
    for action in ("install", "rollback"):
        monkeypatch.setattr(
            updater_handler.updater,
            action,
            lambda paths, action=action, **k: log.append(action)
            or UpdateResult(software=paths.name, success=True, detail="ok"),
        )
    return log


@pytest.mark.parametrize(
    ("run", "action"),
    [(updater_handler._run_update, "install"), (updater_handler._run_rollback, "rollback")],
)
def test_a_node_update_stops_and_starts_it_cleanly(settings, calls, run, action):
    message = run(settings, "p2pool")
    assert calls == ["stop node", action, "start node"]
    assert "once it is synced" in message


def test_a_monerod_update_never_kills_monerod(settings, calls):
    updater_handler._run_update(settings, "monerod")
    assert calls == [
        "stop node", "kill xmrig", "kill xmrig-proxy", "install",
        "start node", "start xmrig-proxy", "start xmrig",
    ]


def test_nothing_is_touched_when_the_node_will_not_stop(settings, calls, monkeypatch):
    monkeypatch.setattr(node, "stop", lambda s: "monerod did not stop.")
    message = updater_handler._run_update(settings, "monerod")
    assert calls == []
    assert "nothing was installed" in message


def test_the_node_comes_back_when_a_miner_cannot_be_stopped(settings, calls, monkeypatch):
    monkeypatch.setitem(updater_handler._KILLERS, "xmrig", lambda: False)
    message = updater_handler._run_update(settings, "monerod")
    assert calls == ["stop node", "start node"]
    assert "started again" in message


def test_a_failed_start_is_reported(settings, calls, monkeypatch):
    monkeypatch.setattr(node, "start", lambda s: "The launch script ended: x")
    message = updater_handler._run_update(settings, "p2pool")
    assert "did not start" in message
    assert "All stopped processes were restarted" not in message


def test_a_miner_update_leaves_the_node_alone(settings, calls):
    updater_handler._run_update(settings, "xmrig")
    assert calls == ["kill xmrig", "install", "start xmrig"]


# --- /proc ------------------------------------------------------------------

@pytest.fixture
def statuses(monkeypatch):
    current = dict.fromkeys(proc.MANAGED, True)

    async def fake():
        return current

    monkeypatch.setattr(proc, "_statuses", fake)
    return current


async def press(settings, data):
    query = FakeQuery(data)
    await proc.on_proc_callback(FakeUpdate(query=query), FakeContext(settings))
    return query


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ("start", ["start node"]),
        ("stop", ["stop node"]),
        ("restart", ["stop node", "start node"]),
    ],
)
async def test_proc_handles_the_node_as_one(settings, calls, statuses, action, expected):
    query = await press(settings, f"proc:{action}:{keyboards.NODE}")
    assert calls == expected
    assert constants_green() in query.last


def constants_green():
    from rigmon import constants

    return constants.GREEN_CIRCLE


async def test_a_failed_stop_does_not_start_a_second_node(settings, calls, statuses, monkeypatch):
    monkeypatch.setattr(node, "stop", lambda s: "monerod did not stop.")
    query = await press(settings, f"proc:restart:{keyboards.NODE}")
    assert calls == []
    assert "did not stop" in query.last


async def test_the_menu_shows_one_row_for_the_node(settings, statuses):
    labels = (await press(settings, "proc:refresh")).labels()
    assert labels[:2] == ["Stop monerod + p2pool", "Restart"]
    assert "Stop p2pool" not in labels
    assert "Stop xmrig" in labels


async def test_an_old_single_button_does_nothing(settings, calls, statuses):
    query = await press(settings, "proc:stop:p2pool")
    assert calls == []
    assert "Nothing was changed" in query.last


async def test_the_node_button_needs_a_configured_script(settings, calls, statuses):
    settings.software["p2pool"] = replace(settings.software["p2pool"], launch_config=None)
    query = await press(settings, f"proc:stop:{keyboards.NODE}")
    assert calls == []
    assert "Unknown program" in query.last


# --- /power -----------------------------------------------------------------

@pytest.fixture
def power(calls, monkeypatch):
    """Records power commands. ``ok`` is what Windows answers."""
    record = {"ok": True, "up": ["monerod", "p2pool"]}
    monkeypatch.setattr(node, "running", lambda: record["up"])
    for name in ("shutdown_computer", "restart_computer"):
        monkeypatch.setattr(
            processes, name, lambda delay, name=name: calls.append(name) or record["ok"]
        )
    monkeypatch.setattr(processes, "cancel_shutdown", lambda: calls.append("cancel") or True)
    monkeypatch.setattr(admin, "POWER_DELAY_SECS", -4.9)  # a countdown of 0.1 s
    return record


async def confirm_power(settings, action="restart", context=None):
    context = context or FakeContext(settings)
    query = FakeQuery(f"pwr:{action}:{admin._issue_token(context, action)}")
    await admin.on_power_callback(FakeUpdate(query=query), context)
    return query, context


@pytest.mark.parametrize(
    ("action", "command"), [("restart", "restart_computer"), ("off", "shutdown_computer")]
)
async def test_power_stops_the_node_first(settings, calls, power, action, command):
    _, context = await confirm_power(settings, action)
    assert calls == ["stop node", command]
    assert not maintenance.get(context.bot_data).busy


async def test_power_leaves_a_stopped_node_alone(settings, calls, power):
    power["up"] = []
    await confirm_power(settings)
    assert calls == ["restart_computer"]


async def test_power_without_a_launch_config_works_as_before(settings, calls, power):
    settings.software["p2pool"] = replace(settings.software["p2pool"], launch_config=None)
    await confirm_power(settings)
    assert calls == ["restart_computer"]


async def test_the_rig_stays_on_when_the_node_will_not_stop(settings, calls, power, monkeypatch):
    monkeypatch.setattr(node, "stop", lambda s: "monerod did not stop.")
    query, context = await confirm_power(settings)
    assert calls == []
    assert "was not restarted" in query.last
    assert query.labels()[0] == "Restart anyway"

    forced = FakeQuery(query.last_markup.inline_keyboard[0][0].callback_data)
    await admin.on_power_callback(FakeUpdate(query=forced), context)
    assert calls == ["restart_computer"]


async def test_an_abort_while_the_node_stops_prevents_the_restart(
    settings, calls, power, monkeypatch
):
    context = FakeContext(settings)
    loop = asyncio.get_running_loop()

    def stop(script):
        # /cancel_power arrives while the stop is still running in its thread.
        asyncio.run_coroutine_threadsafe(admin._abort(context), loop).result(5)
        calls.append("stop node")
        return ""

    monkeypatch.setattr(node, "stop", stop)
    query, _ = await confirm_power(settings, context=context)
    assert calls == ["cancel", "stop node", "start node"]
    assert "stays on" in query.last


async def test_an_abort_during_the_countdown_starts_the_node_again(
    settings, calls, power, monkeypatch
):
    monkeypatch.setattr(admin, "POWER_DELAY_SECS", 30)
    context = FakeContext(settings)
    loop, counting = asyncio.get_running_loop(), asyncio.Event()

    def restart(delay):
        calls.append("restart_computer")
        loop.call_soon_threadsafe(counting.set)
        return True

    monkeypatch.setattr(processes, "restart_computer", restart)
    task = asyncio.create_task(confirm_power(settings, context=context))
    await asyncio.wait_for(counting.wait(), 5)
    await admin.cancel_power(FakeUpdate(), context)
    query, _ = await asyncio.wait_for(task, 5)
    # Both sides cancel, at the same time and in any order. What matters is that
    # the restart is cancelled before the node starts.
    assert calls[:3] == ["stop node", "restart_computer", "cancel"]
    assert sorted(calls[3:]) == ["cancel", "start node"]
    assert "monerod is running" in query.last


async def test_a_refused_power_command_starts_the_node_again(settings, calls, power):
    power["ok"] = False
    query, _ = await confirm_power(settings)
    assert calls == ["stop node", "restart_computer", "start node"]
    assert "power command failed" in query.last


async def test_power_waits_its_turn(settings, calls, power):
    context = FakeContext(settings)
    async with maintenance.get(context.bot_data).hold("an update", 0):
        query, _ = await confirm_power(settings, context=context)
    assert calls == []
    assert "Busy" in query.last
