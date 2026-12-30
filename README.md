# RigMon

Telegram bot for monitoring and controlling a Monero mining rig: xmrig-proxy
statistics, monerod node status, MoneroOcean payouts, miner up/down alerts,
software updates from GitHub, and power control.

Rewrite of 4.3.6. Same features, same commands, different internals. See
[docs/MIGRATION.md](docs/MIGRATION.md) before upgrading — **the old bot token
must be revoked.**

## Documentation

| Document | Covers |
|---|---|
| [docs/CONFIGURATION.md](docs/CONFIGURATION.md) | Every setting, and troubleshooting |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | How it is put together, and where to add things |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | Testing, releasing, and updating the rig |
| [docs/MIGRATION.md](docs/MIGRATION.md) | Upgrading from the 4.3.6 bot |
| [CHANGELOG.md](CHANGELOG.md) | What changed in each version |

## Requirements

- Windows (the process control, sensor and uptime code is Windows-specific)
- Python 3.10 or newer — tested on 3.14
- xmrig-proxy with its HTTP API enabled and a bearer token set

## Install

1. Install Python 3.10 or newer from python.org, ticking **Add python.exe to
   PATH**.
2. Unzip a release into a folder, for example `C:\XMR\rigmon`.
3. Copy `config.ini.example` to `config.ini` and fill it in.
4. Run `runTgBot.bat`, elevated.

There is no separate setup step. On first run, `runTgBot.bat` (through
`setup_venv.bat`) creates `.venv` and installs the requirements, which takes a
minute. After that:

- **A new release:** unzip it over the folder, or `git pull`, and start it. If
  `requirements.txt` changed, the new requirements are installed on the next
  start; otherwise nothing extra happens.
- **A `.venv` copied from another PC,** or broken by reinstalling Python: it
  is detected, moved aside to `.venv.broken`, and rebuilt.
- **No internet when requirements changed:** the bot starts on the versions
  it already has, and the install is retried on the next start.

`check.bat` does the same preparation before its checks. Run
`setup_venv.bat` on its own to prepare `.venv` without starting anything.

The first run also creates `config_watcher.ini` if it is missing. The watcher
starts **disabled**; turn it on with `/watcher`.

## Configuration

Everything lives in `config.ini`, and every secret can be overridden by an
environment variable — the safer option, since an env var cannot be
accidentally copied along with the folder. Full reference in
[docs/CONFIGURATION.md](docs/CONFIGURATION.md).

| Variable | Overrides |
|---|---|
| `RIGMON_TOKEN_PROD` / `RIGMON_TOKEN_DEV` | `[TelegramConfig]` tokens |
| `RIGMON_BEARER_PROD` / `RIGMON_BEARER_DEV` | `[APIConfig]` bearer tokens |
| `RIGMON_WALLET` | `[MainConfig] Wallet` |
| `RIGMON_TELEGRAM_ID` | `[MainConfig] TelegramId` |
| `RIGMON_HOME` | Where config files are read from (default: working directory) |

## Commands

| Command | What it does |
|---|---|
| `/health` | Sectioned status: Mining, Node, System, Security |
| `/miners` | Active and offline miners, with hashrate and shares |
| `/rig` | Node status, XMR price, rig summary, CPU and VRM temperature, disk, uptime |
| `/earnings` | Payouts and income estimates, plus MoneroOcean statistics |
| `/proc` | Start, stop and restart p2pool, monerod, xmrig, xmrig-proxy |
| `/watcher` | Miner up/down monitoring |
| `/updater` | Update mining software — shows the exact GitHub version before installing — and roll back |
| `/settings` | API access, alert thresholds, check intervals |
| `/power` | Shut down or restart the rig, or abort a pending one |
| `/debug` | Recent log, sensor report, reset saved state |

Ten commands appear in Telegram's `/` menu, registered automatically at
startup. Everything below still works but stays out of the menu:

| Shortcut | Goes to |
|---|---|
| `/n` `/s` | The node and rig sections of `/rig` |
| `/a` `/o` | The active and offline sections of `/miners` |
| `/stats` | The pool section of `/earnings` |
| `/api` `/alerts` `/interval` | The three `/settings` sections |
| `/log` `/sensors` `/resetstate` | The three `/debug` actions |
| `/rollback` | The **Roll back** button on `/updater`, which appears once a backup exists |
| `/turn_off_rig` `/restart_rig` `/cancel_power` | The `/power` actions |
| `/watch NAME` `/unwatch NAME` | Editing the watch list, which needs typed input |
| `/home` | Every screen as buttons, with the current verdict on top |
| `/keyboard` `/keyboard off` | Show or hide the quick buttons under the message box |
| `/forecast` `/forecast 5.325` | Expected XMR per day, week, month and year; with an amount, how long it takes and on what date |
| `/live` `/live off` | A pinned status message that updates itself every minute |
| `/start` `/help` | The command list |

Each single-letter shortcut renders one *section* of the command it belongs to,
sharing the same code path, so a shortcut cannot drift out of sync with the
merged view.

**Home and quick buttons.** `/start` turns on four always-visible buttons
under the message box: Miners, Health, Earnings, Live, plus Home. `/home`
opens a grid with a button for every screen. You rarely need to type a
command.

**Verdict first.** `/miners`, `/health`, `/rig`, `/earnings`, `/forecast` and
Home open with one line: a dot and a sentence, such as *"🟢 5 rigs mining ·
18.40 kH/s"* or *"🟠 Node is not synced"*. Read it, and you know whether the
rest needs reading. Times are relative throughout: *"12 min ago"*,
*"was mining for 2 h 5 min"*.

`/miners`, `/a`, `/o` and `/health` end with an **Updated HH:MM:SS** line and a
**Refresh** button. Refresh updates the same message instead of adding another
to the chat. If the new content no longer fits in one message, it is sent
below and the old copy loses its button.

**Heartbeat.** Put a healthchecks.io ping URL in `[Heartbeat] Url` and you
are alerted when the rig goes silent (power cut, hang, no internet, bot
stopped) or stops mining. The bot cannot report its own death; this can.
See docs/CONFIGURATION.md.

**Wallet guard.** The bot remembers which wallet and pool xmrig-proxy mines to
and alerts you if either changes, because a hijacked proxy otherwise looks
perfectly healthy. If the change was yours, press **I made this change**.
Turn it off with `[WalletGuard] Enabled = False`.

When MoneroOcean pays you, the bot sends a message with the amount in XMR and
EUR. Turn it off with `[MoneroOcean] PayoutAlerts = False`.

**`/forecast`** works out what your hashrate earns: your 24-hour hashrate from
xmrig-proxy, times seconds per day, divided by the network difficulty from
your own node, times the 0.6 XMR block reward. `/forecast 5.325`, or
`/forecast 5,325`, adds two answers for that amount: how long mining it from
now takes, and when your total earned reaches it, each with a date.

**`/live`** sends a compact status and pins it at the top of the chat. It
shows hashrate, rigs up and down (naming the ones down), CPU and VRM
temperature, node sync, unpaid balance and the XMR price. From then on the bot
edits that same message every minute instead of sending new ones. Its dot is
green when all is well, orange when something needs a look and red when
nothing is mining. `/live off` or its **Stop** button unpins it.

`/power` is in the menu but the two commands that actually cut power are not,
so neither can be tapped by accident from the command list. Both still ask for
confirmation, then wait 30 seconds before acting.

## Alarms

A sound means a problem. When the problem ends, the alert itself changes to the
outcome, such as *"rig-a recovered, 4 min · 03:12–03:16"*, without a sound or a
second message. Payouts and other routine news arrive silently too.

Two run on a timer, configured under `[Alerts]`:

**Temperature** uses hysteresis — it fires above `TempWarnCelsius` and only
clears below `TempClearCelsius`. A single threshold sends an alert and a
recovery every polling interval when the CPU sits on the line. Above
`TempCriticalCelsius` it can optionally shut the rig down, but that is off by
default; a misreporting sensor should not cost you a night of uptime.

**Proxy availability** alerts after `ProxyDownAfterChecks` consecutive failures
and updates that alert on recovery. The watcher holds its state when the API is
unreachable, which stops the false DOWN storm the old version produced during a
network blip — this is what tells you the proxy is genuinely dead.

## Auto-restart and maintenance

`[Supervisor] Enabled = True` restarts xmrig and xmrig-proxy when they stop
unexpectedly. A process must be missing on two checks in a row, and at most
three restarts happen per hour before it gives up and tells you. Anything you
stop through `/proc` stays stopped until you start it there again. Nothing is
restarted while the CPU is at critical temperature.

If one script supervises both monerod and p2pool, set `LaunchConfig` in the
updater config. The bot then starts and stops them together through that script,
and never kills monerod. `/power` stops them cleanly first too. See
docs/CONFIGURATION.md.

Updates, rollbacks, `/proc` actions and automatic restarts share one lock, so
two can never run at once. A second request is refused rather than queued.
While one runs, and for `[Alerts] MaintenanceQuietSecs` afterwards, the
watcher, the proxy alarm and the supervisor hold their state, so a restarted
proxy does not report every rig DOWN and then UP. Outside that window the
watcher still needs `DownAfterChecks` misses in a row (in
`config_watcher.ini`) before it reports DOWN.

## State across restarts

Watcher and alarm state is written to `rigmon_state.json` beside the config
files. Without it, a restart re-announces every miner that is already up,
re-fires a temperature alarm that is already active, and loses the proxy
failure count and peak temperature.

Timestamps are wall clock rather than monotonic, since monotonic resets at
boot. State older than six hours is discarded — resuming after a long outage
would otherwise report a miner as having mined continuously throughout it.

The file is plain JSON, so you can read it when you want to know why the bot
thinks a rig is up. `/resetstate` clears it.

This deliberately does not use PTB's `PicklePersistence`, which would persist
the whole of `bot_data` — including `Settings`, which must come from the config
files on every boot rather than from a stale pickle.

## CPU temperature

Read through LibreHardwareMonitor, which needs **PawnIO** installed (see
above). Both the CPU and the motherboard VRM/MOSFET temperature are read, in a
single hardware sample, and both appear in `/rig` and `/health`.

VRM sensors are detected the same vendor-neutral way as the CPU: `VRM MOS`
beats `VRM`, which beats `MOS`, which beats `Power Stage`. Many boards expose
none, which simply hides the reading rather than counting as a failure. VRM
bands are higher than CPU ones — 70 °C is unremarkable on a power stage and
notable on a die.

Worth knowing if you have read older advice: LHM used to depend on WinRing0,
which XMRig's MSR mod also uses, and only one process could hold it. That
conflict is gone. PawnIO and WinRing0 are separate drivers, so the bot and
XMRig can run at the same time, and there is no longer any reason to start the
bot first.

Sensor selection is automatic. The bot scores every temperature sensor on the
CPU and takes the best: package and aggregate readings beat individual cores,
and multi-die parts fall back to the hottest die.

Selection is hardware-agnostic. Sensors are scored by meaning — package
aggregate, die, computed max, per-core — never by product name, so moving the
bot to different hardware needs no config change. Sensors that are not
temperatures, such as Intel's `Distance to TjMax`, are excluded outright.
`/sensors` shows every candidate with its score and reason.

**Install PawnIO first.** Recent LibreHardwareMonitor reads CPU sensors through
PawnIO rather than WinRing0, which Microsoft blocklisted. Without it the
library returns null for every sensor and gives no error at all — the failure
looks exactly like a permissions problem.

Run `LibreHardwareMonitor.exe` once as administrator and accept the PawnIO
installation prompt. The GUI offers this; the library on its own does not.

Monitoring DLLs go in `sensors/`, created on first run with a README. They stay
out of the main bot directory:

```powershell
Unblock-File .\LibreHardwareMonitor.zip
Expand-Archive .\LibreHardwareMonitor.zip -DestinationPath .\sensors -Force
Get-ChildItem .\sensors -Recurse -Filter *.dll | Unblock-File
```

Copy every `.dll`, not just `LibreHardwareMonitorLib.dll` — it depends on
`HidSharp.dll` and, since 0.9.6, `System.IO.Ports.dll` and
`System.Management.dll`. Windows marks downloaded files as blocked, and .NET
refuses blocked assemblies silently. The bot clears that mark from the DLLs in
`sensors\` itself before loading them (`[Temperature] AutoUnblock`, on by
default), so the `Unblock-File` steps above are only needed with it turned off.

On Zen 3 or newer (Ryzen 5000/7000/9000) and Alder Lake onwards, LHM is not
optional. OHM's last release was 2020 and it only knows AMD family 17h; on
family 19h it reports a plausible-looking but meaningless number rather than
failing outright.

Set `TempCriticalCelsius` below your CPU's Tjmax — 88 for Ryzen 5000, whose
Tjmax is 90 — or the chip throttles before the alarm can fire. The table in
docs/CONFIGURATION.md covers the common parts.

When `/sensors` reports nothing, run `python -m rigmon.diagnose` on the rig. It
checks elevation, pythonnet, the .NET runtime, file presence, the Windows block
flag and assembly loading separately, and prints the real error at each step.

`[Temperature] CpuSensorNames` still works as an override. Leave it empty
unless the automatic choice is wrong. `/alerts` shows which sensor and which
library ended up in use.

## Security notes

- **Only the configured `TelegramId` can use the bot.** Every update passes
  through a gate handler before any other handler runs. In 4.3.6 the
  `/api`, `/watcher` and `/updater` entry points were unfiltered, so any
  stranger who found the bot could learn whether your mining API was exposed.
- **The updater verifies checksums.** Set `[Updater] RequireChecksum = False`
  only if a release you need publishes none. A *mismatched* checksum always
  fails regardless.
- **Archives are validated before extraction.** `zipfile.extractall` honours
  `../` paths; this process runs elevated.
- **Opening the API over plain HTTP sends your bearer token in cleartext.** The
  `/api` menu warns about this. Prefer keeping the API closed and reaching the
  rig over a VPN.
- Turn on two-factor authentication for the Telegram account that owns this
  bot. Account compromise is rig compromise.

## Checking it works

Three tools, none of which need a chat to talk to.

```bat
:: Or just run check.bat.
::
:: Does everything the bot depends on work? Config, sensors, processes,
:: the mining API, the Telegram token. Sends no messages.
.venv\Scripts\python -m rigmon.selfcheck

:: Same, without any network calls. Useful on a VM.
.venv\Scripts\python -m rigmon.selfcheck --offline

:: Sensor loading only, in detail. No config needed.
.venv\Scripts\python -m rigmon.diagnose
```

`selfcheck` verifies the Telegram token with a `getMe` call, which
authenticates without sending anything, so it is safe to run while the real bot
is polling.

On a VM without the mining software, expect warnings for the missing folders
and stopped processes. Those are expected; only `FAIL` lines matter.

## Common problems

**"Conflict: terminated by other getUpdates request"** — two processes are
polling the same token. Telegram allows one. Usually an old `main.py` or a
startup shortcut still running; `selfcheck` lists the PIDs. Two bots are fine
on *different* tokens, which is what `TokenDEV` is for.

**`/sensors` lists sensors but every value is 0** — PawnIO is almost certainly
not installed. Run `LibreHardwareMonitor.exe` as administrator and accept the
install prompt, then restart the bot. `python -m rigmon.diagnose` checks for it
explicitly.

**`/sensors` reports nothing at all** — run `python -m rigmon.diagnose`. Most
often the DLLs are blocked by Windows, or only some of them were copied.

## Development

```bat
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
.venv\Scripts\python -m ruff check .
```

[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) covers the whole path, from a
change to a release on the rig.

Four tiers. **Unit** tests exercise pure logic — functions that do no I/O, fed
known inputs. Parsing a recorded xmrig-proxy payload, the temperature state machine's
hysteresis, sensor selection across a matrix of CPU naming schemes, INI
atomicity, the updater's path-traversal and checksum guards, and the command
surface.

**Behavioural** tests (`test_handler_flows.py`, `test_updater_flow.py`,
`test_maintenance.py`) drive the real callback handlers and jobs with fakes and
assert on what you would see. **Static** tests (`test_call_sites.py`) parse each
handler module and validate every call against the real signature.
**Structural** tests pin the command surface, guarantee no send path bypasses
message splitting, and check every `/miners` message stays under both the
character limit and Telegram's formatting-entity limit with no miner split in
two.

The last three tiers exist because of real failures: unit tests covered the
functions handlers call, but nothing exercised the handler bodies, so several
bugs shipped with a green suite.

They deliberately do **not** cover the .NET loading in `services/sensors.py` or
`services/processes.py`. Those need real Windows and real hardware, which is
what `selfcheck` and `diagnose` are for. A green test run says the logic is
right; it says nothing about whether the bot works on your machine.

## Layout

```
rigmon/
  __main__.py          entry point
  selfcheck.py         offline dependency check
  diagnose.py          sensor/driver diagnostic
  settings.py          config loading and validation
  constants.py         endpoints, symbols, thresholds
  version.py
  domain/models.py     typed parsing of proxy payloads
  infra/               ini, http, logging, persistence, redact (masking in
                       logs), aio (event-loop errors)
  services/            proxy_api, moneroocean, price, earnings,
                       updater, processes, sensors, temperature,
                       health, alerts, supervisor, forecast, payouts,
                       heartbeat, poolguard, node
  bot/
    app.py             handler wiring and the command table
    guards.py          authorisation, message delivery, splitting
    formatting.py      all HTML construction
    keyboards.py       inline keyboards
    maintenance.py     the lock and quiet window around disruptive actions
    jobs.py            settings shared by every scheduled job
    state.py           shared runtime state
    incidents.py       open problems and the message that reported each
    statestore.py      loading and saving state across restarts
    handlers/          status, stats, admin, processes, updater,
                       watcher, alerts, settings, intervals,
                       diagnostics, supervisor, home, live, views, payouts,
                       heartbeat, poolguard
tests/                 no network, hardware or config needed
tools/                 build_release.ps1
```
