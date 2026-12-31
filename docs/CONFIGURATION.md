# Configuration reference

The `.example` files explain what to enter; this is the full reference.
Write values without quotes, and comments on a line of their own.

Settings are read from `config.ini` in `RIGMON_HOME` (the working directory by
default). Any setting with an environment variable listed below is read from
the environment first — use that for secrets.

## config.ini

### `[MainConfig]`

| Key | Env | Required | Description |
|---|---|---|---|
| `Environment` | `RIGMON_ENV` | yes | `PROD` or `DEV`. Selects which token, bearer token and updater paths apply. |
| `Wallet` | `RIGMON_WALLET` | yes | Monero address, used for MoneroOcean lookups. |
| `TelegramId` | `RIGMON_TELEGRAM_ID` | yes | Numeric Telegram user ID. Only this account can use the bot. |
| `TimeFormat` | | no (12) | `12`: messages show *2:20 PM* and *Jan 31*. `24`: *14:20* and *31.01.* The log always uses 24 hours. |

### `[TelegramConfig]`

| Key | Env | Required | Description |
|---|---|---|---|
| `TokenPROD` | `RIGMON_TOKEN_PROD` | when `Environment=PROD` | Bot token from BotFather. |
| `TokenDEV` | `RIGMON_TOKEN_DEV` | when `Environment=DEV` | Bot token for the development bot. |

### `[APIConfig]`

| Key | Env | Required | Description |
|---|---|---|---|
| `MainNodeURL` | `RIGMON_NODE_URL` | yes | Public address of the rig, e.g. `https://rig.example.net`. A plain `http://` value logs a warning at startup. |
| `XmrigProxyNodePort` | `RIGMON_NODE_PORT` | no (18089) | monerod RPC port. Not xmrig-proxy's, despite the name. |
| `XmrigProxyApiPort` | `RIGMON_API_PORT` | no (15666) | xmrig-proxy HTTP API port. |
| `BearerTokenPROD` | `RIGMON_BEARER_PROD` | when `Environment=PROD` | The `access-token` in the `http` section of xmrig-proxy's `config.json`. |
| `BearerTokenDEV` | `RIGMON_BEARER_DEV` | when `Environment=DEV` | Same, for development. |

### `[Temperature]`

| Key | Env | Required | Description |
|---|---|---|---|
| `LibraryFolder` | `RIGMON_SENSOR_LIB` | no (`sensors`) | Folder holding the monitoring DLLs. Relative paths resolve against the bot folder. Created on first run with a README. |
| `CpuSensorNames` | — | no | **Optional override. Leave empty.** Selection is automatic and hardware-agnostic. Only set this if the automatic choice is wrong on your board; **Sensors** in `/debug` lists every candidate with its score. |
| `VrmSensorNames` | — | no | Same, for the motherboard VRM/MOSFET sensor. |
| `AutoUnblock` | — | no (True) | Before loading, remove Windows' downloaded-from-the-internet mark (`Zone.Identifier`) from every `*.dll` in the folder the library is found in — recursively for the dedicated sensors folder, that folder only for a legacy location. Same effect as `Unblock-File`. `False` refuses blocked DLLs as before. |

The mark does not come back on its own. If it reappears after every reboot,
something is re-copying the files. Usually that is a startup script that
extracts LibreHardwareMonitor again, or a folder synced by OneDrive. With
`AutoUnblock` on it no longer matters, but the copy is still worth finding.

### `[Alerts]`

| Key | Required | Description |
|---|---|---|
| `Enabled` | no (True) | Master switch for both alarms. |
| `CheckIntervalSecs` | no (120) | Seconds between checks. Values below 30 are raised to 30. |
| `TempWarnCelsius` | no (80) | Alarm fires at or above this. |
| `TempClearCelsius` | no (75) | Alarm clears only below this. Must be lower than `TempWarnCelsius`, or startup fails — equal values make the alarm flap. |
| `TempCriticalCelsius` | no (95) | Critical band. Must be above `TempWarnCelsius`. |
| `TempCriticalAction` | no (`none`) | `none` or `shutdown`. Shutting down on a sensor reading is risky if the sensor misreports, so it is opt-in. |
| `ProxyDownAfterChecks` | no (3) | Consecutive failed proxy checks before alerting. Stops a single dropped request from paging you. |
| `DiskWarnGiB` | no (20) | Free space below this is a warning in `/health`; below half of it, critical. There is no disk alarm yet. |
| `VrmClearCelsius` | no (70) | VRM alarm clears below this. Must be under `VrmWarnCelsius`. |
| `VrmWarnCelsius` | no (90) | VRM warning threshold in `/health`. Higher than the CPU one: power stages run hotter by design. |
| `VrmCriticalCelsius` | no (105) | VRM critical threshold. Must be above `VrmWarnCelsius`. |
| `MaintenanceQuietSecs` | no (180) | After an update, rollback, `/proc` action or automatic restart, the watcher, the proxy alarm and the supervisor hold their state this long while miners reconnect. Temperature alarms are never paused. |

`CheckIntervalSecs` for both jobs can be changed at runtime with `/interval`,
which writes the value, reschedules the job in place and updates what the
menus show. Editing the file directly still requires a restart.

With `TempCriticalAction = shutdown`, reaching the critical band stops xmrig
immediately and powers the rig off 30 seconds later. `/cancel_power` aborts the
power-off; xmrig then stays stopped, and auto-restart leaves it alone, until
you start it from `/proc`.

### `[Supervisor]`

Automatic restart of crashed miners. Read at startup.

| Key | Required | Description |
|---|---|---|
| `Enabled` | no (False) | Turns auto-restart on. |
| `CheckIntervalSecs` | no (60) | Seconds between checks. Minimum 30. |
| `Processes` | no (`xmrig-proxy, xmrig`) | Which to supervise. Only these two are allowed. p2pool and monerod start through a launch script, and a crash loop there usually needs a person. |
| `MissingChecks` | no (2) | Consecutive checks a process must be missing before it is restarted. |
| `MaxRestarts` | no (3) | Restarts allowed per `WindowSecs`. Past that it gives up, tells you once, and resumes when the process is running again. |
| `WindowSecs` | no (3600) | Length of the sliding restart window. |

A process is never restarted when:

- you stopped it through `/proc`. Starting or restarting it there, or updating
  it through `/updater`, re-enables supervision. This survives a bot restart
  through the state file, which is discarded once it is more than six hours
  old.
- an update, rollback or `/proc` action is running or just finished.
- the CPU is at critical temperature.

Closing xmrig's console window by hand looks the same as a crash, so it gets
restarted. Stop it through `/proc` instead if you want it to stay down.

### `[MoneroOcean]`

| Key | Required | Description |
|---|---|---|
| `Miners` | no | Comma-separated worker names for the per-miner lines in `/earnings`. Empty shows totals only. |
| `PayoutAlerts` | no (True) | Send a message when MoneroOcean pays you: the amount in XMR and EUR, the total paid, and the payout number. Also switches the messages about p2pool payouts. |
| `PayoutCheckSecs` | no (900) | How often to check for a payout. Minimum 300. |

Payouts are detected from the wallet's total-paid figure, the same one
`/earnings` shows. The first check after a fresh start only records it, so
your payout history is not announced as one big payout. Several payments
between two checks arrive as one message with their sum. A payout that
arrives while the bot has been down for more than six hours is not
announced, but `/earnings` still shows it.

If xmrig-proxy has no MoneroOcean pool, the bot does not ask MoneroOcean about
your wallet, and `/earnings` says that the balance is not available.

### `[P2Pool]`

| Key | Required | Description |
|---|---|---|
| `LogFile` | no | Full path of `p2pool.log`. Empty: the p2pool folder from the updater config, or `P2PoolDataDir` from the launch script's `.psd1` file. |

p2pool pays straight to your wallet and writes every payout to its log. The bot
reads them there, so your wallet address is not sent to a website. They appear in
`/earnings` as **Paid by p2pool**. Payouts already in the log when the bot first
reads it are listed but not announced.

### Pools

There is nothing to configure: the bot reads the pools from xmrig-proxy. The first
enabled pool is the main one, the others are backups. To see which one is in use,
the bot looks at the proxy's network connections, so it must run on the same PC.

| Pool | Recognised by | Balance | Payouts |
|---|---|---|---|
| MoneroOcean | `moneroocean.stream` | yes | yes |
| p2pool | an address on this PC, or port 3333 in your own network | none, it pays directly | yes, from its log |
| Any other | | not available | no |

Everything else, including `/forecast` and the backup pool alert, works with any
pool. If the bot cannot tell which pool is in use, it shows none and does not alert.
The alert is part of `[Alerts] Enabled`.

### `[Updater]`

| Key | Required | Description |
|---|---|---|
| `RequireChecksum` | no (True) | `True` refuses to install a binary whose checksum is absent from the release. A checksum that is present but *mismatched* always fails, regardless of this setting. |

### `[Heartbeat]`

An outside service that alerts you when the rig goes silent. The bot cannot
report its own death; a heartbeat can.

| Key | Env | Required | Description |
|---|---|---|---|
| `Url` | `RIGMON_HEARTBEAT_URL` | no (off) | The check's ping URL from healthchecks.io, or an Uptime Kuma Push URL. Must start with `https://` or `http://`. Keep it private; anyone with it can send fake pings. It is never written to the log in full. |
| `IntervalSecs` | — | no (120) | Seconds between pings. Set it to the check's **Period**. Minimum 30. |
| `ReportMining` | — | no (True) | Also report mining problems. See below. |

What the bot sends:

| When | Signal | healthchecks.io shows |
|---|---|---|
| The bot starts | `<url>/start` | "RigMon v… started" |
| Every interval, all well | `<url>` | e.g. "5 rigs mining · 0 down · 18.40 kH/s" |
| xmrig-proxy not answering, or nothing mining, for **two checks in a row** | `<url>/fail` | the reason; the service alerts you |
| No ping within Period + Grace (power cut, hang, no internet, bot stopped) | nothing | the service alerts you |

A mining failure is never sent during an update, rollback or restart the bot
is doing itself. With `ReportMining = False`, only "the bot is alive" pings
are sent. `/health` shows when the last ping went through, or why it is
failing.

Setting up healthchecks.io (free): create a check, set **Period** to your
`IntervalSecs` and **Grace** to a few periods (for example 2 minutes and 10
minutes), connect Telegram or email under **Integrations**, and paste the
check's ping URL into `Url`.

### `[WalletGuard]`

Alerts when xmrig-proxy starts mining to a different wallet or pool. The first
check records the pools in use in `pool_baseline.json` and sends them to you;
check they are yours. It compares the pool address, user, order and which pools
are enabled. It ignores the password, and it cannot see the config of xmrig on
each miner.

| Key | Required | Notes |
|---|---|---|
| `Enabled` | no (True) | `False` turns the guard off. |
| `CheckIntervalSecs` | no (60) | Seconds between checks, at least 30. |

To start again from the current pools, stop the bot, delete
`pool_baseline.json` and start it.

### `[Reports]`

Both can also be switched, and the day chosen, under **Reports** in `/settings`.
That works at once; a change in the file needs a restart.

| Key | Required | Description |
|---|---|---|
| `InternetAlerts` | no (True) | After an internet outage of about 3 minutes or longer, a silent message says how long the connection was down, and `/history` lists it. `False` stops the check. |
| `WeeklySummary` | no (True) | Send a silent summary of the last 7 days: average hashrate and the change from the week before, best and lowest day, outages, payouts and automatic restarts. |
| `WeeklySummaryDay` | no (Sunday) | A weekday in English, in full or as three letters. |
| `WeeklySummaryTime` | no (18:00) | `HH:MM`, always in 24 hours, on the rig's clock. `18:00` is 6 PM. |

Once a minute the bot opens a connection to Telegram, and if that fails to
MoneroOcean and GitHub. Only when none of them can be reached is the internet
considered down. The message can only arrive once it is back; to hear about an
outage while it lasts, use `[Heartbeat]`.

If the rig is off at the time of the summary, it is sent when the rig is back,
up to 24 hours late. The figures come from `/history`.

### Edits from Telegram keep your comments

`/interval`, `/settings`, `/watcher`, `/watch` and `/unwatch` write to the config
files.
Only the line being changed is touched; every comment, blank line and the
key order stay as you wrote them, and Windows line endings are kept. A new key
goes at the end of its section, and a new section at the end of the file.

## config_watcher.ini

| Section | Key | Description |
|---|---|---|
| `WatcherActive` | `Active` | Whether up/down alerts are sent. Toggle with `/watcher`. |
| `WatcherActive` | `CheckIntervalSecs` | Seconds between checks. Values below 30 are raised to 30. Change it at runtime with `/interval watcher N`. |
| `LiveStatus` | `IntervalSecs` | How often the pinned `/live` message is updated (default 60, minimum 30). Read at startup. |
| `LiveStatus` | `ChatId`, `MessageId` | Written by the bot: which message `/live` keeps editing. Kept here rather than in the state file so it survives an outage of any length. Clear `MessageId` to stop it by hand. |
| `WatcherActive` | `DownAfterChecks` | Consecutive missed checks before DOWN is reported (default 2). A rig that reappears within that window is not reported at all. Read on every check. |
| `MinersToWatch` | `Miners` | Comma-separated names. Matched case-insensitively against both the pool user and the rig ID. Manage with `/watch` and `/unwatch`. |

## config_updater_prod.ini / config_updater_dev.ini

One section per package: `p2pool`, `xmrig`, `xmrig-proxy`, `monerod`.

| Key | Description |
|---|---|
| `GitUrl` | GitHub releases API URL, e.g. `https://api.github.com/repos/xmrig/xmrig/releases/latest`. |
| `VersionsFolder` | Where downloads and timestamped extractions are kept. |
| `MainFolder` | Where the live `<name>.exe` is installed. The previous binary is kept as `<name>.exe.previous`. |
| `MonerodPackage` | *(p2pool section only)* PowerShell script that launches p2pool and monerod after an update. |
| `LaunchConfig` | *(p2pool section only)* Optional `.psd1` file with the script's parameters. Setting it means the script supervises both programs; see below. |
| `StopFile` | *(p2pool section only)* Optional. The file that makes the script shut down. Default: `stop.request` in the `P2PoolDataDir` set in the `LaunchConfig` file, or in the p2pool `MainFolder` if that has none. |
| `AssetPattern` | Optional substring pinning a specific release asset. Leave empty for automatic selection. |

### One script for monerod and p2pool

Set `LaunchConfig` if your launch script starts both programs, watches them, and
stops one when the other ends:

```ini
[p2pool]
MonerodPackage = C:\MONERO\start-p2pool\Start-P2Pool.ps1
LaunchConfig = C:\MONERO\start-p2pool\node.psd1
```

The bot then treats them as one unit in `/proc`, `/updater` and rollback, and
stops them cleanly before `/power` restarts or shuts down the rig. The script
must:

- accept the values in the `.psd1` file as parameters;
- shut both down when the stop file appears, and delete that file at the end;
- use the same program folders as `MainFolder` here.

`StopFile` is only needed if the script watches a different file, or if
`P2PoolDataDir` is not written as plain text in quotes.
Stopping can take several minutes while monerod saves the blockchain. If it is
not done after 7 minutes, the bot cancels the update or the power action rather than kill it.

### How the release asset is chosen

Assets are scored, not matched on a fixed substring: a `.zip`, containing a
Windows token and an x64 token, never ARM or 32-bit. XMRig additionally prefers
the GCC build, which is often faster for RandomX and matches what the original
bot used.

This replaced hardcoded tags that broke silently when XMRig renamed its
releases from `xmrig-6.x-gcc-win64.zip` to `xmrig-6.x-windows-gcc-x64.zip`.
Both naming schemes resolve correctly now.

If a project renames something in a way the scoring gets wrong, `AssetPattern`
pins it explicitly. A pattern that matches nothing falls back to automatic
selection rather than leaving you unable to update.

### GitHub rate limits

Unauthenticated GitHub API access is capped at 60 requests per hour per IP.
Hitting it returns 403, which `/updater` now reports as a rate limit with the
reset time rather than as an unreachable host. It clears itself.

A section missing any of `GitUrl`, `VersionsFolder` or `MainFolder` is skipped
with a warning, and that package will not appear in the `/updater` menu.

**If the file is missing**, the bot writes a template on startup — rooted at
`c:\MONERO` for PROD, `c:\MONERO\dev` for DEV — logs a warning, and carries on
starting. It does not exit: a template with paths you may need to correct is
more useful than a hard failure, and `/updater` hides any package whose folders
do not resolve. `config_updater_prod.ini.example` documents the same layout.

`MonerodPackage` is used by `/proc` as well as `/updater`. Without it, p2pool
and monerod can be stopped from `/proc` but not started, since the bare
executables do not carry the pool arguments.

## Other environment variables

| Variable | Default | Description |
|---|---|---|
| `RIGMON_HOME` | working directory | Where config files are read from. Set by `runTgBot.bat`. |
| `RIGMON_CONSOLE_LOG` | `1` | Set to `0` to suppress console output. |
| `RIGMON_DEBUG` | unset | Any value enables DEBUG logging. |

`/log [n]` tails the last *n* lines (default 30, max 100) into the chat.
Anything credential-shaped is masked first: Telegram tokens, bearer headers,
wallet addresses and `key=value` secrets. Nothing should log a secret, but a
log dump sent to chat is the wrong place to find out otherwise.

## Runtime state

`rigmon_state.json` in `RIGMON_HOME` holds watcher, alarm and auto-restart
state so it survives a restart: which miners are up and how many checks they
have been missing, alarm levels and peaks, and which processes you stopped
through `/proc`. It is written after any watcher change, after every alarm
check and whenever the supervisor's state changes, and read once at startup.

Each package folder also gets `<name>.version.json` from `/updater`,
recording the installed release tag, the asset and when it was installed.
`<name>.version.json.previous` sits beside `<name>.exe.previous` for rollback.
Safe to delete; the version then shows as unknown until the next update.

Not something you normally edit. Delete it, or press **Reset saved state** in `/debug`, to start
clean. State older than six hours is ignored automatically.

### History

`rigmon_history.json` holds what `/history` shows, for 30 days. There is
nothing to configure. It starts empty and survives updates, restarts and
**Reset saved state**; delete it while the bot is stopped to start over.

- **Hashrate** is xmrig-proxy's 10-minute average, all miners together, read
  every 10 minutes and averaged per day. While the proxy does not answer, has
  just started, or the bot is not running, there is no reading. That time does
  not lower the average; it shows as an outage instead. With the proxy running
  and no miner connected, the reading is 0.
- **Outages** are times when the rig, its internet connection, xmrig-proxy or a
  monitored miner was offline. Overlapping ones count once. "Rig offline" means the bot was not
  running for 5 minutes or longer, whatever the reason.
- The start and end times are those of the alerts. Miners appear only while
  the watcher is on, the proxy only while `[Alerts]` is enabled, payouts only
  with payout alerts, and nothing is recorded during the quiet time after an
  update or restart you started.

## Logging

Rotating file at `bot_log.log`, 1 MB per file, 10 files kept. The `rigmon`
logger does not propagate to the root logger, so `RIGMON_CONSOLE_LOG=0`
silences the console.

## What is read

CPU and motherboard VRM/MOSFET temperature, both from LibreHardwareMonitor, in
a single hardware sample per command.

VRM sensors are scored the same vendor-neutral way as CPU ones:

| Tier | Matches | Example |
|---|---|---|
| VRM MOSFET | `vrm` and `mos` together | `VRM MOS` |
| VRM | `vrm` | `VRM` |
| MOSFET | `mos`, `mosfet` | `MOS` |
| Power stage | `power stage` | `Power Stage` |
| Voltage regulator | `vr` | `VR T1` |

A board with no VRM sensor shows "no sensor" in `/health` rather than a
problem, and the line is simply omitted from `/rig`.

## Hardware monitoring library

Monitoring DLLs go in the folder named by `[Temperature] LibraryFolder`,
`sensors/` by default. It is created on first run with a `README.txt`
explaining exactly what to put there.

The older locations — the bot folder itself, `lib/`, `LibreHardwareMonitor/`,
`OpenHardwareMonitor/` — are still searched afterwards, so an existing install
keeps working. New installs should use the dedicated folder.

Preference order:

1. `LibreHardwareMonitorLib.dll` — the maintained fork. Copy **every** `.dll`
   from the release zip, not just this one: it depends on `HidSharp.dll` and,
   since 0.9.6, on `System.IO.Ports.dll` and `System.Management.dll`. A missing
   dependency loads fine and then fails when sensors are enumerated, which
   looks identical to "no sensors available".
2. `OpenHardwareMonitorLib.dll` — fallback. No release since 2020, so it does
   not recognise Zen 3 onwards or Alder Lake onwards.

### Installing LibreHardwareMonitor

Download `LibreHardwareMonitor.zip` from the project's GitHub releases. The
GUI build targets .NET Framework 4.7.2, which is what pythonnet loads by
default on Windows, so it works as-is.

Unblock the zip **before** extracting — Windows propagates the download mark to
every file inside it, and .NET refuses to load a blocked assembly without
saying why:

```powershell
cd C:\XMR\rigmon
Unblock-File .\LibreHardwareMonitor.zip
Expand-Archive .\LibreHardwareMonitor.zip -DestinationPath .\sensors -Force
Get-ChildItem .\sensors -Recurse -Filter *.dll | Unblock-File
```

The GUI executable can stay; the bot ignores it.

### Sensors listed but every value is 0 or blank

**First check: is PawnIO installed?**

Recent LibreHardwareMonitor reads CPU sensors through PawnIO rather than
WinRing0. When PawnIO is missing the library enumerates the hardware normally —
that part is just metadata — and then returns null for every reading, with no
error, no exception and nothing in any log. The failure is indistinguishable
from a permissions problem, which is what makes it hard to diagnose.

The LibreHardwareMonitor **GUI** offers to install PawnIO on first run. The
library used programmatically does not.

**Fix:** run `LibreHardwareMonitor.exe` from your `sensors\` folder once as
administrator, accept the PawnIO prompt, then restart the bot.

`python -m rigmon.diagnose` reports PawnIO's service state explicitly.

#### If PawnIO is installed and readings are still null

Then the older WinRing0 path is likely blocked. Microsoft classified it as a
vulnerable driver (CVE-2020-14979) and Defender began quarantining it in March
2025.

**Confirm it:** Windows Security → Protection history. Look for
`VulnerableDriver:WinNT/Winring0` or `HackTool:Win32/Winring0`.

**Fix, narrowest first:**

1. **Defender exclusion for the sensor folder.** Windows Security → Virus &
   threat protection → Manage settings → Exclusions → add your `sensors\`
   folder. This is Microsoft's own suggested workaround and leaves the
   blocklist enforced everywhere else.
2. **Turn off Microsoft Vulnerable Driver Blocklist.** Windows Security →
   Device security → Core isolation. System-wide, and worth understanding
   before you do it: malware has been found using this driver's presence to
   identify gaming hardware and silently install cryptocurrency miners.

**This still affects mining.** XMRig's MSR mod uses WinRing0. If it is blocked,
the mod is not applied and RandomX hashrate is reduced — independently of the
bot, which no longer needs that driver at all. Check your XMRig startup log for
`msr`, and add a Defender exclusion for the XMRig folder if needed.

### No conflict between the bot and XMRig

LibreHardwareMonitor uses PawnIO; XMRig uses WinRing0. They are separate
drivers. Run them in any order, at the same time.

### When no sensors are found

Run on the rig:

```bat
.venv\Scripts\python -m rigmon.diagnose
```

It checks each link separately — elevation, pythonnet, the .NET runtime, file
presence, the Windows block flag, assembly load, sensor enumeration — and
prints the real error at each step.

The four common causes, in rough order of likelihood:

| Symptom | Cause | Fix |
|---|---|---|
| Worked before you added the DLLs, not after | Windows blocked the downloaded file; .NET refuses blocked assemblies silently | `Unblock-File -Path .\LibreHardwareMonitorLib.dll, .\HidSharp.dll` |
| "found but would not load" | A dependency is missing, or the DLL targets a .NET version pythonnet did not load | Copy every `.dll` from the archive; use the **net472** build |
| Library loads, zero sensors | Process not elevated | Run via the elevated shortcut |
| Reading ~27 °C too high | Tctl offset — applies to Threadripper and some 1000/2000-series parts. **Not** Ryzen 5000/7000, where Tctl equals Tdie | Set `CpuSensorNames` to a Tdie or package sensor from **Sensors** in `/debug` |
| Plausible but wrong number on a recent CPU | OpenHardwareMonitor does not know AMD family 19h (Zen 3+) or Alder Lake onwards, and misreports rather than failing | Install LibreHardwareMonitor; it is not optional on these parts |

**Sensors** in `/debug` clears the cached failure before each run, so adding the DLLs and
re-running works without restarting the bot.

## Temperature thresholds per CPU

The defaults (warn 80, clear 75, critical 95) are generic. Set the critical
threshold **below your CPU's Tjmax**, or the chip throttles or shuts down before
your alarm ever fires and the alarm is decorative.

| CPU | Tjmax | Suggested warn / clear / critical |
|---|---|---|
| Ryzen 5000 | 90 °C | 80 / 75 / 88 |
| Ryzen 7000 and 9000 | 95 °C | 85 / 80 / 92 |
| Ryzen 3000 | 95 °C | 80 / 75 / 90 |
| Intel 12th–14th gen | 100 °C | 85 / 80 / 95 |

Under a RandomX mining load these parts sit well below the warning threshold —
a healthy one runs around 65–70 °C. If yours sits near the warning line at
idle, the reading is more likely wrong than the cooling.

### Which sensor gets picked

On a multi-die part (two-CCD Ryzen, for example) **Sensors** in `/debug` shows `Core (Tctl/Tdie)`
alongside `CCD1 (Tdie)` and `CCD2 (Tdie)`. The package sensor is selected
automatically and is the right one: it reflects the hottest die, so one hot CCD
still trips the alarm. Leave `CpuSensorNames` empty.

## Troubleshooting

### Slow miners show 0 kH/s, or a speed that jumps

xmrig-proxy does not ask a miner how fast it is. It estimates the speed from the
shares the miner sends, and by default it only asks for shares as large as the
pool wants, often around a million hashes. A miner with 0.3 kH/s finds about one
of those an hour, so most of the time there is nothing to measure.

Let the proxy ask for smaller shares and measure with those. In `/proc`, stop
xmrig-proxy, change these two lines in its `config.json`, and start it again:

```json
"custom-diff": 25000,
"custom-diff-stats": true,
```

The same as options: `--custom-diff=25000 --custom-diff-stats`.

The pool still gets only the shares it asks for, so earnings do not change. All
averages and share counts start again from zero, **Accepted** grows much faster,
and the xmrig windows show more "accepted" lines. A miner with 0.3 kH/s then
sends about 7 shares in 10 minutes instead of one an hour.

After any restart of the proxy or a miner, the speed climbs for 10 minutes until
it is right, because the proxy divides by the full period from the start.
**Avg 1 h** needs an hour and **Avg 24 h** a day.

### "Conflict: terminated by other getUpdates request"

Two processes are polling the same bot token. Telegram permits exactly one, and
terminates whichever it decides is the loser — so commands go unanswered
seemingly at random, because the other instance is receiving them.

Almost always a second copy still running, from a startup shortcut or a
scheduled task.

```powershell
Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" |
  Select-Object ProcessId, CommandLine
```

Kill everything except the instance you want, then check Task Scheduler and the
Startup folder so it does not return after a reboot.

`python -m rigmon.selfcheck` detects this and lists the offending PIDs.

Running two bots is fine as long as they use *different tokens* — that is what
`Environment = DEV` and `TokenDEV` are for.

### "getaddrinfo failed" / NetworkError

The machine could not resolve `api.telegram.org`. This is DNS on the rig, not a
problem with Telegram or with the bot.

PTB retries polling automatically, so a transient failure clears itself; the
bot logs one line and carries on rather than a traceback per retry.

Check, from the rig:

```powershell
nslookup api.telegram.org
Test-NetConnection api.telegram.org -Port 443
```

Common causes, in order:

1. **The VPN tunnel dropped.** If the rig reaches the internet through a VPN,
   its DNS goes with it. Most likely cause on a machine that was working a
   minute earlier.
2. A network adapter reset — often alongside something else restarting.
3. The configured DNS server is unreachable.

Nothing in the bot can work around this: it cannot report a network outage over
the network. Once resolution returns, polling resumes and an
"Telegram reachable again" line appears in the log.

### xmrig-proxy unreachable and the internet fails too

`bot_log.log` shows which came first. Timeouts on `http://127.0.0.1:15666`
never leave the rig, so if they start before the outside connections fail, the
fault is in the rig, not at the provider. A failing network adapter or its
driver is a common cause, even one that is not in use.

Before restarting, which wipes the evidence, look for driver errors:

```powershell
Get-WinEvent -FilterHashtable @{LogName='System'; Level=1,2,3; StartTime=(Get-Date).AddHours(-3)} |
  Group-Object ProviderName, Id | Sort-Object Count -Descending | Format-Table Count, Name -AutoSize
```

A network driver that repeats hundreds of times is the suspect. If the adapter
is not needed, disable it in Device Manager or unplug it.

## /health sections

The top line gives the verdict. Under it, each problem or missing reading is
explained in a sentence, worst first. Then every check follows, grouped:

| Section | Covers |
|---|---|
| Mining | xmrig-proxy reachability, connected miners, process states |
| Node | monerod reachability and chain sync |
| Computer | CPU temperature, VRM temperature, disk space, heartbeat |
| Security | Whether the proxy API is exposed, and over what; whether the wallet is unchanged |

**VRM is informational.** It is shown with its colour, but never counted as a
problem, and never changes the overall verdict. Two reasons:
a warm power stage is worth seeing but is not a reason for the whole rig to read
as unhealthy, and many boards expose no VRM sensor at all — those should not
look broken.

### Hysteresis at both boundaries

Each alarm has a margin on the way down at *both* thresholds:

- **Warning clears** only below `TempClearCelsius` / `VrmClearCelsius`.
- **Critical downgrades** only once the reading is 3 °C below the critical
  threshold.

The second one matters when a reading sits *on* a threshold, which a VRM under
sustained mining load does. Without it, 105 / 104 / 106 across three checks
fires three messages; with it, one.

Set your thresholds so the normal operating point is not on a line. If your VRM
runs at 105 °C, `VrmCriticalCelsius = 105` means a permanently-active alarm —
raise it to 110 and treat 100–110 as the working range, or reduce the
temperature.

It still alarms independently through `/alerts`, with its own hysteresis
(`VrmClearCelsius` / `VrmWarnCelsius` / `VrmCriticalCelsius`). A VRM alarm never
triggers an automatic shutdown, unlike the CPU critical threshold: the CPU
protects itself by throttling, while a hot VRM is something to act on rather
than power the rig off over.
