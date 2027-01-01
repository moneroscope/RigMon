# RigMon

Telegram bot for monitoring and controlling a Monero mining rig: xmrig-proxy
statistics, monerod node status, MoneroOcean and p2pool payouts, miner up/down alerts,
software updates from GitHub, and power control.

![One PC runs xmrig-proxy, monerod, p2pool, xmrig and RigMon. Other miners only connect to it. It mines on MoneroOcean, with p2pool as the backup, and RigMon reports through Telegram](docs/images/setup.svg)

## Get started

You need Windows, Python 3.10 or newer, and xmrig-proxy already mining on this PC.

1. **Create your bot.** In Telegram, send `/newbot` to
   [@BotFather](https://t.me/BotFather) and copy the token. Send any message to
   [@userinfobot](https://t.me/userinfobot) to see your user ID.
2. **Let RigMon read the proxy.** In xmrig-proxy's `config.json`, set the `http`
   section, with a long random password of your own as the `access-token`, and
   restart the proxy:

   ```json
   "http": {
       "enabled": true,
       "host": "127.0.0.1",
       "port": 15666,
       "access-token": "your-own-long-password",
       "restricted": false
   }
   ```

3. **Download RigMon** with `git clone`, or unzip a release, for example into
   `C:\XMR\rigmon`.
4. **Fill in five settings.** Copy `config.ini.example` to `config.ini` and enter:

   | Setting | Value |
   |---|---|
   | `Wallet` | Your Monero address |
   | `TelegramId` | Your user ID from step 1 |
   | `TokenPROD` | The bot token from step 1 |
   | `MainNodeURL` | `http://127.0.0.1` |
   | `BearerTokenPROD` | The `access-token` from step 2 |

5. **Check and start.** Run `check.bat`. When it shows no `FAIL`, run `runTgBot.bat`
   as administrator and send `/start` to your bot.

Then try `/miners`, and `/watch NAME` to be told when a miner stops.

Optional, later: [temperatures](#cpu-temperature), your own node and p2pool, and
updates of the mining programs. [Install](#install) has the details.

## Documentation

| Document | Covers |
|---|---|
| [docs/CONFIGURATION.md](docs/CONFIGURATION.md) | Every setting, and troubleshooting |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | How it is put together, and where to add things |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | Testing, releasing, and updating the rig |
| [CHANGELOG.md](CHANGELOG.md) | What changed in each version |
| [SECURITY.md](SECURITY.md) | Reporting a security problem, and what to do when a secret leaks |

## Requirements

- Windows (the process control, sensor and uptime code is Windows-specific)
- Python 3.10 or newer — tested on 3.14
- xmrig-proxy with its HTTP API enabled and a bearer token set

## Install

1. Install Python 3.10 or newer from python.org, ticking **Add python.exe to
   PATH**.
2. Clone the repository into a folder, for example `C:\XMR\rigmon`, or unzip a
   release there. A clone updates with `git pull`.
3. Copy `config.ini.example` to `config.ini` and fill in the settings marked
   REQUIRED.
4. Copy `config_updater_prod.ini.example` to `config_updater_prod.ini` and enter
   the folders of your mining programs.
5. For temperatures and overheating alerts, install LibreHardwareMonitor. It is
   not included; everything else works without it.
   - Download the **net472** build from its
     [releases](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor/releases)
     and unzip all of its files into a folder named `sensors` in the bot folder.
   - Run `sensors\LibreHardwareMonitor.exe` once as administrator and accept the
     prompt to install PawnIO, the driver that reads the sensors. Then close it.
   - More in [CPU temperature](#cpu-temperature).
6. Run `runTgBot.bat`, elevated.

There is no separate setup step. On first run, `runTgBot.bat` (through
`setup_venv.bat`) creates `.venv` and installs the requirements, which takes a
minute. After that:

- **A new release:** stop the bot, `git pull` or unzip over the folder, and
  start it. If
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

| File | Holds |
|---|---|
| `config.ini` | Tokens, wallet, alerts and everything else |
| `config_updater_prod.ini` | Where the mining programs are, and how monerod and p2pool start and stop |
| `config_watcher.ini` | The monitored miners and `/live`. The bot maintains it |

The matching `.example` files say what to enter and where to find it. Full
reference in [docs/CONFIGURATION.md](docs/CONFIGURATION.md).

Every secret can also come from an environment variable, the safer option,
since it cannot be accidentally copied along with the folder:

| Variable | Overrides |
|---|---|
| `RIGMON_TOKEN_PROD` / `RIGMON_TOKEN_DEV` | `[TelegramConfig]` tokens |
| `RIGMON_BEARER_PROD` / `RIGMON_BEARER_DEV` | `[APIConfig]` bearer tokens |
| `RIGMON_WALLET` | `[MainConfig] Wallet` |
| `RIGMON_TELEGRAM_ID` | `[MainConfig] TelegramId` |
| `RIGMON_HEARTBEAT_URL` | `[Heartbeat] Url` |
| `RIGMON_HOME` | Where config files are read from (default: working directory) |

## Commands

![RigMon on a phone: a miner that stopped, the rig, all miners, earnings, and a day with a switch to p2pool and back](docs/images/phone.svg)

| Command | What it does |
|---|---|
| `/health` | What is wrong, if anything, then every check: Mining, Node, Computer, Security |
| `/miners` | How many of the miners you `/watch` are online, which are offline, then a card for every online and offline miner. **Full wallets** sends the complete addresses to copy |
| `/rig` | Hashrate, shares, CPU and VRM temperature, memory, disk, uptime, node status |
| `/earnings` | Balance and each miner's share at MoneroOcean, p2pool payouts, and expected income |
| `/forecast` `/forecast 5.325` | Expected XMR per day, week, month and year; with an amount, how long it takes |
| `/history` `/history 30` | Outages, hashrate per day and events of the last 7 days, or the last 30 by week |
| `/live` `/live off` | A pinned status message that updates itself every minute |
| `/proc` | Which programs run; start, stop and restart monerod, p2pool, xmrig-proxy and xmrig |
| `/watcher` | Which miners you monitor and whether they are online; turn monitoring on or off, add and remove miners |
| `/updater` | Installed versions; update a program — shows the exact GitHub version before installing — or roll back |
| `/settings` | API access, alert thresholds, check intervals, and reports: internet outages and the weekly summary |
| `/power` | Shut down or restart the rig, or abort a pending one |
| `/debug` | Recent log, sensor report, reset saved state |

These commands appear in Telegram's `/` menu, registered automatically at
startup. Everything below still works but stays out of the menu:

| Shortcut | Goes to |
|---|---|
| `/n` `/s` | The node part of `/rig`, or everything but the node |
| `/a` `/o` | Only the online or only the offline miners of `/miners` |
| `/api` `/alerts` `/interval` | Three of the `/settings` sections. `/alerts` adds the current alert state and automatic restarts |
| `/log 50` | The last log lines, as many as you ask for |
| `/cancel_power` | Abort a shutdown or restart that is counting down |
| `/watch NAME` `/unwatch NAME` | Monitor a miner, or stop monitoring it |
| `/home` | Every screen as buttons, with the current verdict on top |
| `/keyboard` `/keyboard off` | Show or hide the quick buttons under the message box |
| `/start` `/help` | The command list |

Each single-letter shortcut renders one *section* of the command it belongs to,
sharing the same code path, so a shortcut cannot drift out of sync with the
merged view.

**Home and quick buttons.** `/start` turns on four always-visible buttons
under the message box: Miners, Health, Earnings, Live, plus Home. `/home`
opens a grid with a button for every screen. You rarely need to type a
command.

**Verdict first.** Every status screen, `/proc`, `/watcher` and Home open with
one line: a dot and a sentence, such as *"🟢 5 online · 18.40 kH/s"* or *"🔴 Node is not synced"*. Read it, and you know whether the
rest needs reading. Times are relative throughout: *"12 min ago"*,
*"was mining for 2 h 5 min"*.

**Monitored miners first.** `/miners`, `/a` and `/o` open with the miners you
monitor through `/watch`: *"🟢 Online: 3 · 15.00 kH/s"* and, if any are off,
*"🔴 Offline: 1 · rig-d"*. If you monitor none, every rig is counted.
Miners you do not monitor are listed too, marked with `*`.

**Same buttons everywhere.** Status screens end with an **Updated 2:20:05 PM**
line, **Refresh** and **Home**. Submenus have **Back**, and **Cancel** appears
only where a button would change something. Refresh updates the same message instead of adding another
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

**Backup pool.** If xmrig-proxy has a second pool and moves to it, you get one
message, *"🟠 Mining on the backup pool"*, which changes to *"🟢 MoneroOcean is
back"* when the main pool answers again. `/rig` and `/live` show the pool in
use, and `/history` how long you were on the backup. RigMon reads the pools from
the proxy, so there is nothing to set up. Any pool works; the balance is
available for MoneroOcean only.

When MoneroOcean or your own p2pool pays you, the bot sends a message with the
amount in XMR and EUR. Turn it off with `[MoneroOcean] PayoutAlerts = False`.

**`/forecast`** works out what your hashrate earns: your 24-hour hashrate from
xmrig-proxy, times seconds per day, divided by the network difficulty from
your own node, times the 0.6 XMR block reward. `/forecast 5.325`, or
`/forecast 5,325`, adds two answers for that amount: how long mining it from
zero takes, and how long until your total earned reaches it.

**`/live`** sends a compact status and pins it at the top of the chat. It
shows miners online and offline (naming the offline ones), hashrate, CPU and VRM
temperature, node sync, unpaid balance and the XMR price. From then on the bot
edits that same message every minute instead of sending new ones. Its dot is
green when all is well, orange when something needs a look and red when
nothing is mining. `/live off` or its **Stop** button unpins it.

The two `/power` buttons that cut power ask for confirmation, then wait 30
seconds before acting.

**Late button presses.** Telegram holds the buttons you press while the rig is
offline and delivers them later. Those that only show something still work.
Those that could change something are ignored, and the bot says so. **Cancel**
and **Abort** always work.

## Alarms

A sound means a problem. When the problem ends, the alert itself changes to the
outcome, such as *"rig-a recovered, 4 min · 3:12 AM–3:16 AM"*, without a sound or a
second message. Payouts and other routine news arrive silently too.

Two run on a timer, configured under `[Alerts]`:

**Temperature** uses hysteresis — it fires above `TempWarnCelsius` and only
clears below `TempClearCelsius`. A single threshold sends an alert and a
recovery every polling interval when the CPU sits on the line. Above
`TempCriticalCelsius` it can optionally shut the rig down, but that is off by
default; a misreporting sensor should not cost you a night of uptime.

**Proxy availability** alerts after `ProxyDownAfterChecks` consecutive failures
and updates that alert on recovery. The watcher holds its state while the API is
unreachable instead of reporting every rig DOWN, so this alarm is what tells you
the proxy is dead.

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
thinks a rig is up. **Reset saved state** in `/debug` clears it.

`/history` has its own file, `rigmon_history.json`, which is kept for 30 days and
is not touched by that button.

This deliberately does not use PTB's `PicklePersistence`, which would persist
the whole of `bot_data` — including `Settings`, which must come from the config
files on every boot rather than from a stale pickle.

## CPU temperature

Read through LibreHardwareMonitor, which needs **PawnIO** installed (see
below). Both the CPU and the motherboard VRM/MOSFET temperature are read, in a
single hardware sample, and both appear in `/rig` and `/health`.

VRM sensors are detected the same vendor-neutral way as the CPU: `VRM MOS`
beats `VRM`, which beats `MOS`, which beats `Power Stage`. Many boards expose
none, which simply hides the reading rather than counting as a failure. VRM
bands are higher than CPU ones — 70 °C is unremarkable on a power stage and
notable on a die.

The bot and XMRig can run at the same time and start in any order: LHM uses
PawnIO and XMRig's MSR mod uses WinRing0, which are separate drivers.

Sensor selection is automatic. The bot scores every temperature sensor on the
CPU and takes the best: package and aggregate readings beat individual cores,
and multi-die parts fall back to the hottest die.

Selection is hardware-agnostic. Sensors are scored by meaning — package
aggregate, die, computed max, per-core — never by product name, so moving the
bot to different hardware needs no config change. Sensors that are not
temperatures, such as Intel's `Distance to TjMax`, are excluded outright.
**Sensors** in `/debug` shows every candidate with its score and reason.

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

When **Sensors** in `/debug` reports nothing, run `python -m rigmon.diagnose` on the rig. It
checks elevation, pythonnet, the .NET runtime, file presence, the Windows block
flag and assembly loading separately, and prints the real error at each step.

`[Temperature] CpuSensorNames` still works as an override. Leave it empty
unless the automatic choice is wrong. `/alerts` shows which sensor and which
library ended up in use.

## Security notes

- **Only the configured `TelegramId` can use the bot.** Every update passes
  through a gate handler before any other handler runs.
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
polling the same token. Telegram allows one. Usually a second copy started by a
shortcut or scheduled task; `selfcheck` lists the PIDs. Two bots are fine
on *different* tokens, which is what `TokenDEV` is for.

**Sensors in `/debug` lists sensors but every value is 0** — PawnIO is almost certainly
not installed. Run `LibreHardwareMonitor.exe` as administrator and accept the
install prompt, then restart the bot. `python -m rigmon.diagnose` checks for it
explicitly.

**Sensors in `/debug` reports nothing at all** — run `python -m rigmon.diagnose`. Most
often the DLLs are blocked by Windows, or only some of them were copied.

**Slow miners show 0 kH/s** — xmrig-proxy gets too few shares from them to
measure a speed. Set `custom-diff` in its config; see
[docs/CONFIGURATION.md](docs/CONFIGURATION.md#slow-miners-show-0-khs-or-a-speed-that-jumps).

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
                       heartbeat, poolguard, node, history, connectivity,
                       pools (the active one), p2pool
  bot/
    app.py             handler wiring and the command table
    guards.py          authorisation, message delivery, splitting
    formatting.py      all HTML construction
    clock.py           how times and dates are written
    keyboards.py       inline keyboards
    maintenance.py     the lock and quiet window around disruptive actions
    jobs.py            settings shared by every scheduled job
    state.py           shared runtime state
    incidents.py       open problems and the message that reported each
    historylog.py      recording events for /history
    statestore.py      loading and saving state across restarts
    handlers/          status, stats, admin, processes, updater,
                       watcher, alerts, settings, intervals,
                       diagnostics, supervisor, home, live, views, payouts,
                       heartbeat, poolguard, poolwatch, history, reports
tests/                 no network, hardware or config needed
tools/                 build_release.ps1
```

## Support

Made with heart, in many sleepless nights, since 2021. RigMon is free and has no dev
fee. If it helps you, you can [donate some Monero](DONATE.md), star the repository, or
tell another miner about it.

## License

Copyright (C) 2026 moneroscope

RigMon is free software under the
[GNU General Public License, version 3](LICENSE). You may use, study, change and
share it. If you share it, changed or as part of another program, that program must
be under the same license, with its source code. There is no warranty.
