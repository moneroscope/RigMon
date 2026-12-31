# Changelog

Versions are `MAJOR.MINOR.PATCH`.

## 6.1.1

- **License.** RigMon is now free software under the GNU GPL, version 3. See
  [LICENSE](LICENSE).
- Fixed: `/live` could log a *Rejected update* warning about the bot's own
  "pinned a message" notice.
- New: [SECURITY.md](SECURITY.md), on reporting a security problem and what to do
  when a secret leaks, and forms for bug reports and ideas.
- The picture in the README is now two larger ones that are easier to read.

No setting has to be changed when updating from 6.1.0.

## 6.1.0

- **Backup pool.** When xmrig-proxy moves to its next pool, you get one message,
  which changes when the main pool is back. `/rig` and `/live` show the pool in
  use, and `/history` how long you were on the backup. The pools are read from the
  proxy, so there is nothing to set up.
- **p2pool payouts**, read from its log: a message for each, and a list of their
  own in `/earnings`.
- **Any other pool works too.** Its balance is shown as not available. The wallet
  address is sent to MoneroOcean only if MoneroOcean is one of your pools.
- **AM/PM times.** Messages now show *2:20 PM* and *Jan 31*. For *14:20* and
  *31.01.* set `[MainConfig] TimeFormat = 24`.
- New in the README: a picture of the whole setup, and a short **Get started**.

No setting has to be changed when updating from 6.0.0.

## 6.0.0

The stable release of everything built during 5.x. The program is the same as
5.19.1; only the guides changed.

- New in the guides: what to do when slow miners show 0 kH/s. Two settings in
  xmrig-proxy let it measure them properly.

The main changes since 5.16:

- One layout for every screen, and alerts that turn into their own outcome.
- `/history`, internet outage messages and a weekly summary.
- Wallet guard: an alert when xmrig-proxy mines to another wallet or pool.
- monerod and p2pool can run as one unit and are always stopped cleanly.
- `/stats`, `/rollback`, `/sensors`, `/resetstate`, `/turn_off_rig` and
  `/restart_rig` are gone; each was a button elsewhere.

No setting has to be changed when updating from any 5.x version.

## 5.19.1

- Fix: every screen and the heartbeat show the 10-minute hashrate instead of
  the last minute. The proxy estimates speed from shares, which arrive at
  random, so over one minute a healthy miner could show 0 or three times its
  speed. After a miner or the proxy restarts, the figure needs about 10 minutes
  to become right.

## 5.19.0

- **Internet outages.** The bot checks the connection once a minute. After an
  outage of about 3 minutes or longer, a silent message says how long it lasted,
  and `/history` lists it.
- **Weekly summary**: average hashrate and the change from the week before, best
  and lowest day, outages, payouts and automatic restarts. Sent silently, by
  default on Sunday at 18:00.
- Both can be switched on and off, and the day chosen, under **Reports** in
  `/settings` or in the new `[Reports]` section of `config.ini`. Without that
  section, both are on.
- Fix: three hints still named the removed `/sensors` and `/resetstate`.

## 5.18.0

- **`/history`**: outages, hashrate per day and events of the last 7 days, or
  30 days by week. Events are outages, temperature and pool alerts, automatic
  restarts and payouts. "Rig offline" is any time the bot was not running for
  5 minutes or longer. Recording starts with this version, in the new runtime
  file `rigmon_history.json`, which is ignored by git.
- **Every screen has the same layout**: a dot and one sentence on top, then
  aligned blocks, then Refresh and Home. Submenus have Back and Home.
  - `/miners` counts the miners you monitor as online and offline, and shows a
    card for each miner. Wallet addresses are shortened; **Full wallets** sends
    them complete, ready to copy.
  - `/earnings` shows every figure once. Its expected income is the same
    calculation as `/forecast`.
  - `/health` explains each problem at the top, worst first. A node that is
    not synced is now red.
  - `/rig` shows hashrate, computer and node. The computer's readings stay
    visible when xmrig-proxy does not answer.
  - `/watcher` shows which miners are online, `/updater` the installed versions.
- Removed commands that only repeated a button: `/stats` (see `/earnings`),
  `/rollback` (in `/updater`), `/sensors` and `/resetstate` (in `/debug`),
  `/turn_off_rig` and `/restart_rig` (in `/power`).
- Fix: a button pressed while the rig was offline arrives minutes late and
  crashed the handler. Screens now open anyway. A late press that could change
  the rig is ignored with a message, except Cancel and Abort.
- The example config files explain every value: what to enter, where to find it
  and whether it is required.

## 5.17.2

- **`/power` stops monerod and p2pool cleanly first** when `LaunchConfig` is
  set. Windows used to end monerod during the shutdown, which could damage the
  blockchain. `/cancel_power` works at any point and starts them again. If
  monerod does not stop within 7 minutes, the rig stays on and **Restart
  anyway** or **Shut down anyway** is offered. The automatic shutdown at a
  critical temperature does not wait for them.
- **The stop file is found automatically.** The bot reads `P2PoolDataDir` from
  the `LaunchConfig` file, so `StopFile` can be removed from the updater
  config. If set, it still wins.
- A stop that times out now names the stop file the bot used.

## 5.17.1

- **monerod and p2pool can run as one unit.** For a launch script that
  supervises both, set `LaunchConfig` in `[p2pool]` of the updater config to the
  `.psd1` file with its parameters. Without it, nothing changes.
  - The bot stops them through the script's stop file and waits up to 7
    minutes. monerod is never killed, which could corrupt the blockchain. If it
    does not stop, the update or rollback is cancelled.
  - `/proc` has one Start, Stop and Restart for monerod + p2pool. Separate ones
    would leave both stopped with such a script.
  - "Started" is reported only once monerod is seen running. If the script
    fails, its error is shown in Telegram.
- Fix: the bot answers other commands, such as `/cancel_power`, while an
  update, rollback or `/proc` action is running.

## 5.17.0

- **Alerts update themselves.** When a problem ends, its own message changes
  to the outcome, with how long it lasted and from when to when, instead of a
  second message arriving. Covers miners, xmrig-proxy, CPU and VRM
  temperature, the CPU sensor, and auto-restart giving up. If a warning turns
  critical, a new alert is sent and the older one points to it. If you deleted
  the message, the outcome arrives as a new silent one. Survives a restart.
- **A sound now means a problem.** Recoveries, payouts, a miner seen for the
  first time and a successful automatic restart arrive silently.
- **Wallet guard** (`[WalletGuard]`, on by default). Alerts when the wallet,
  pool address, pool order or enabled pools in xmrig-proxy change. The first
  check records what is in use and shows it to you. A change alerts again
  every 6 hours until you undo it or press **I made this change**. `/health`
  shows the guard under Security. It does not check the config of xmrig on
  each miner.
- New runtime file `pool_baseline.json`, holding the approved pools. It
  contains your wallet address, so it is ignored by git.

## 5.16.1

- Fix: private values no longer reach `bot_log.log`. A failed MoneroOcean
  request logged its full address, wallet included. Every log line, including
  library messages and tracebacks, is now masked as it is written: anything
  shaped like a bot token, Monero address, Authorization header or heartbeat
  URL, plus the exact token, wallet, hostname and Telegram ID from your config.
- Fix: `/log` did not recognise a bot token inside a Telegram API address
  (`bot<token>`). It uses the same masking now.
- The tests no longer touch real config files. Run from the bot folder, they
  used to set the watcher interval in `config_watcher.ini` to 120 seconds.
- Removed two unused HWiNFO modules left behind by earlier unzip upgrades.
- Releases are built from the tagged commit by `tools\build_release.ps1`, which
  refuses to run with uncommitted changes or failing tests. The version lives in
  `rigmon/version.py` only. New `docs/DEVELOPMENT.md`; layering, version and docs
  are checked by tests.
- Existing log files are not rewritten. Delete old `bot_log.log*` files if you
  might share them.

## 5.16.0

- **External heartbeat** (`[Heartbeat]`), for healthchecks.io or an Uptime
  Kuma Push monitor. The bot cannot report its own death; an outside service
  that expects regular pings can. It alerts you when the rig goes silent:
  power cut, frozen Windows, no internet, bot stopped.
  - A **start** ping when the bot starts, so restarts show up.
  - A **success** ping every `IntervalSecs` (default 120), with a one-line
    status: rigs mining, rigs down, hashrate.
  - A **fail** ping when xmrig-proxy stops answering or nothing is mining,
    for two checks in a row, so healthchecks.io alerts you while the bot
    is still running. Never sent during the bot's own updates or restarts.
    Turn this off with `ReportMining = False`.
  - The ping URL works like a password and is never logged in full. Repeated
    ping failures are logged once, then every tenth time, plus a line on
    recovery.
  - `/health` shows the heartbeat: last ping, or why it is failing.

## 5.15.3

- **Fix: the bot exited when started without network.** Started at boot or
  during an outage, the first call to Telegram failed with *"getaddrinfo
  failed"*, python-telegram-bot gave up, and RigMon exited with code 1, then
  sat at "Press any key", so nothing restarted it. It now waits for the
  network instead:
  - **DNS first:** it waits until `api.telegram.org` resolves, every 5
    seconds at first, backing off to once a minute. It says so on the
    console and in the log, once and then every tenth attempt, and logs again
    when the network is back.
  - **Then Telegram:** if Telegram is briefly unreachable after DNS works (a
    502 or a timeout), the start-up handshake keeps retrying instead of
    exiting. An invalid bot token still stops it immediately.

## 5.15.2

From the rig's console log.

- **Late jobs still run.** The job scheduler skipped any run that started
  more than one second late and printed *"Run time of job "live" … was
  missed by 0:00:02.5"*. On the rig this happened at the same time every day,
  when something else on the PC stalled it briefly. Every job now has a
  30-second grace period, and several missed runs (after sleep, for example)
  are collapsed into one.
- **Library messages reach `bot_log.log`.** Warnings from the job scheduler,
  python-telegram-bot and asyncio had no handler, so Python printed them to
  the console without a timestamp and they never reached the log file or
  `/log`. They are now logged at WARNING and above, in the same format as
  everything else. The bot's own messages are not duplicated.
- **WinError 10053 is one line, not a traceback.** After a network blip,
  Python on Windows logs a full traceback while tidying up a connection the
  other side already dropped (`ConnectionAbortedError`,
  `_call_connection_lost`). It is harmless and handled automatically; it is
  now one INFO line. Any other event-loop error is reported exactly as
  before.

## 5.15.1

- **No manual setup.** `runTgBot.bat` and `check.bat` prepare `.venv`
  themselves through the new `setup_venv.bat`:
  - **No `.venv`:** creates it with Python 3.10+ and installs the
    requirements. The py launcher is tried first, so the Microsoft Store
    placeholder `python` is never used by mistake.
  - **A `.venv` that does not run** (copied from another PC, or Python
    reinstalled): moved aside to `.venv.broken` and rebuilt. This is the
    "did not find executable" / "No module named 'telegram'" failure.
  - **`requirements.txt` changed** since the last install, as after
    unzipping a new release: installs the new requirements once.
  - **Otherwise** nothing happens, so a normal start is not slowed by pip.
  - **If an install fails** and an older one exists, the bot still starts and
    the install is retried next time. Without one, it stops with a clear
    message.
- `runTgBot.bat` no longer falls back to the global Python, which never had
  the bot's packages.

## 5.15.0

Easier to use from a phone.

- **Home screen.** `/home`, or `/start`, shows the current verdict and a
  grid of buttons for every screen: Miners, Health, Rig, Earnings, Forecast,
  Live, Processes, Watcher, Updater, Settings, Power and Debug. A button opens
  its screen below and leaves the grid in place. Refresh rows gain a
  **Home** button.
- **Quick keyboard.** `/start` puts Miners, Health, Earnings, Live and Home
  under the message box, where they stay. `/keyboard off` hides them and
  `/keyboard` brings them back.
- **Verdict first.** `/miners`, `/a`, `/o`, `/health`, `/rig`, `/earnings`,
  `/forecast` and Home start with one line, a dot and a sentence, for
  example *"🟢 5 rigs mining · 18.40 kH/s"*, *"🟠 Node is not synced; CPU
  70.0 °C, warm"* or *"🔴 xmrig-proxy is not answering"*.
- **Relative times.** Last share *"12 min ago"* instead of *"0 days, 0 hours,
  12 minutes, 4 seconds ago"*. DOWN alerts say *"Was mining for 2 h 5 min"*.
  `/live` shows how long each down rig has been gone. Proxy alerts say how
  long it was unreachable (*"about 6 min"*), not how many checks failed.
  Rollback shows the backup's age the same way.
- `/proc`, `/settings`, `/debug` and `/power` now open from a button as well
  as from a typed command.
- `/help` lists every command; `/start` no longer duplicates it.

## 5.14.3

- **Shared short-term cache** for outgoing requests. Proxy and node answers
  are reused for 10 seconds, MoneroOcean wallet stats for 5 minutes, network
  stats and the XMR price for 10 minutes. Identical requests that arrive
  together, such as `/live` and the alarm job both asking for the summary,
  share one round trip. Failures are never cached, so the proxy-down alarm
  and the watcher react exactly as before. Fewer requests, faster commands,
  and less chance of the public APIs rate-limiting you.
- **One process scan.** `/proc`, `/health` and auto-restart now check all four
  mining programs in a single pass over the process list instead of four.
- **The start-up message retries.** "RigMon up" is how you learn the rig
  rebooted, and the network is often not ready right after a boot. It now
  retries every 30 seconds for about ten minutes instead of being lost to one
  failed attempt. It also includes the start time, so a late delivery still
  tells you when the rig came back.

## 5.14.2

Fixes from a full review of the code.

- **Fix: concurrent sensor reads.** `/live`, the alarm job, `/health` and
  `/rig` read the LibreHardwareMonitor handle from separate threads without a
  lock, and `/sensors` could close the handle in the middle of another read.
  Every read now holds the module lock. Expect fewer stray failed readings and
  no driver-level errors.
- **Fix: `/live` stayed orange for retired rigs.** xmrig-proxy lists every
  worker it has seen until it restarts. A rig now counts as down only if it
  submitted a share in the last 24 hours, so a renamed or retired rig no
  longer holds the dot at orange.
- **Fix: `/live` stopped without a word.** When its message is deleted or can
  no longer be edited, the bot now unpins it and tells you, instead of the
  pinned message silently freezing.
- **Fix: log location.** The log was written to the current folder, but
  `/log` reads it from the config folder. Started any other way than
  `runTgBot.bat`, `/log` said "No log file". It is now always written beside
  the config files.
- **Less log noise.** Repeated failed requests to the same address log once,
  then once every 30, then once on recovery. A proxy outage used to add
  about 5,000 ERROR lines a day.
- Fix: an interval button with an unknown job or an out-of-range value is
  refused before anything is written. It used to write into `[Alerts]` and
  then crash.
- Fix: a restart skipped because an update had just started no longer counts
  against auto-restart's three-per-hour budget, so it cannot give up on a
  process it never restarted.
- Fix: a multi-part reply stops at the first part that fails, as single
  sends already did, instead of arriving with a missing middle.

## 5.14.1

- Fix: `/forecast` said "No rate to forecast from", with or without an
  amount, and gave no reason. The network difficulty now falls back to
  MoneroOcean's public network stats when your node does not provide it
  (unreachable, or a restricted RPC leaving the field out). The pool
  hashrate falls back from the pay hashrate to the raw one, and the proxy
  hashrate from 24h to 10h, 1h, 10m and 1m.
- When there is still no rate, `/forecast` lists each input with what was
  found or why it is missing: proxy hashrate, difficulty from your node,
  difficulty from MoneroOcean, pool hashrate and pool history. The same line
  goes into `bot_log.log` on every `/forecast`.
- The forecast says where the difficulty came from.

## 5.14.0

- **`/forecast [amount]`.** Expected XMR per day, week, month and year, in
  XMR and EUR. It is worked out from your 24-hour hashrate (xmrig-proxy) and
  the network difficulty (your monerod) at the 0.6 XMR block reward, so it
  works from the first minute without pool history. With an amount,
  `/forecast 5.325` or `/forecast 5,325`, it also shows how long mining that
  amount takes and when your total earned reaches it, each with a date. Falls
  back to the pool's hashrate, then its realised earnings.
- **`/live`.** A pinned status message that the bot edits every minute:
  hashrate, rigs up and down, CPU and VRM temperature, node sync, unpaid
  balance and the XMR price. Green, orange or red at a glance. Refresh and
  Stop buttons; `/live off` unpins it. Only one live message exists at a
  time, and a deleted one turns the feature off cleanly. Pool and price data
  are fetched at most every ten minutes.
- The node data now includes the network difficulty.
- `/earnings` points to `/forecast` when the pool has no history to project
  from.

## 5.13.0

- **Refresh button** on `/miners`, `/a`, `/o` and `/health`. It updates the
  same message instead of sending a new one, and every view ends with an
  "Updated HH:MM:SS" line. A `/miners` list that grows past one message is
  sent again below, and the old copy loses its button.
- **Payout alert.** A message when MoneroOcean pays you: the amount in XMR
  and EUR, the total paid and the payout number. Detected from the wallet's
  total-paid figure, so it relies on nothing beyond what `/earnings` already
  fetches. The first check only records a baseline, a wallet change starts a
  new one, and several payments between two checks are summed.
  `[MoneroOcean] PayoutAlerts` and `PayoutCheckSecs` (default 900).
- Fix: changing settings from Telegram stripped every comment from the config
  files. `configparser` rewrites the whole file, so the first `/interval`,
  `/watch` or watcher toggle wiped your notes. Writes now edit only the line
  they change and keep comments, blank lines, key order and Windows line
  endings. The edit is parsed before it is saved; in the unlikely case it
  does not read back correctly, the old full rewrite is used and the log says
  so.

## 5.12.4

- `/miners`: the **Offline Miners** dot is always red. It used to turn green
  when nothing was offline, which read as if the offline rigs were fine. It
  also shows when the miner list could not be fetched.

## 5.12.3

- Fix: automatic unblocking did nothing, and the DLL was still reported as
  blocked. The check used `Path.exists()` on the `file:Zone.Identifier`
  stream, which is not reliable for stream paths. The removal used
  `os.remove` and silently ignored "not found". The check now opens the
  stream, the removal calls `DeleteFileW` directly, and every outcome is
  logged with its reason: how many DLLs were found, how many were marked, and
  why any could not be cleared.

## 5.12.2

- The bot clears Windows' downloaded-from-the-internet mark from the DLLs in
  `sensors\` before loading them, so `Unblock-File` is no longer needed by
  hand. Dependencies and the per-language resource DLLs are included, since
  one blocked sibling fails the load too. It only touches `*.dll` in the
  folder the library loads from, and logs every file it unblocks.
  `[Temperature] AutoUnblock = False` restores the old behaviour.

## 5.12.1

- Fix: `/miners` lost its formatting from about the sixth miner onward, and a
  miner's shares could land at the top of the next message. Telegram formats
  at most 100 entities per message and shows the rest as plain text; each
  miner uses about 17. Messages are now split between miners only, kept under
  both the character and the entity limit, and a message that continues a
  section says so. Every other message split also respects the entity limit.
- The log-redaction tests used a real-looking Telegram token and wallet
  address as fixtures. Replaced with synthetic values built at runtime.

## 5.12.0

- **Auto-restart for xmrig and xmrig-proxy** (`[Supervisor]`, off by default).
  A process must be missing on two checks in a row, and the restart budget is
  three per hour. After that it gives up, says so once, and resumes once the
  process is running again. Anything stopped through `/proc` is never
  restarted. Nothing is restarted during maintenance or while the CPU is
  critical. `/proc` and `/alerts` show which processes are supervised or
  paused.
- Fix: two updates could run at once. A double tap on **Update** started two
  download-kill-copy chains in parallel. Updates, rollbacks, `/proc` actions
  and automatic restarts now share one lock, and a second request is refused
  with a message.
- Fix: the watcher reported every rig DOWN and then UP whenever xmrig-proxy
  restarted, because its miner list is briefly empty while rigs reconnect.
  DOWN now needs `DownAfterChecks` consecutive misses (default 2, in
  `config_watcher.ini`). The watcher, the proxy alarm and the supervisor also
  hold their state for `MaintenanceQuietSecs` (default 180) after any
  maintenance action.
- Fix: after `/interval alerts N`, `/interval`, `/settings` and `/alerts` kept
  showing the old interval until a restart, although the job had already
  changed.
- Fix: watcher **Remove** buttons carried a list index, so a button drawn
  before the list changed removed a different miner. They carry a hash of the
  name now, and a stale button removes nothing.
- Critical-temperature shutdown stops xmrig first, so the CPU starts cooling
  during the 30-second grace period. The message now names `/cancel_power`. If
  you cancel, xmrig stays stopped until you start it from `/proc`. A failed
  shutdown command is reported instead of failing silently.
- `/updater` shows the installed release tag, recorded in
  `<name>.version.json` at install time, and says when the latest release is
  already installed. Rollback restores the matching record. Packages installed
  before this version show "unknown (binary dated …)", which was always the
  archive's date and never a version.

## 5.11.2

- Network and DNS failures during polling are logged as one throttled line
  instead of a traceback per retry, matching how `Conflict` is handled. DNS
  failures are named as such and point at the VPN, since that is the usual
  cause on a rig. Recovery is logged.
- Guard against PTB's `BadRequest` subclassing `NetworkError`, so a genuine
  fault is not silently counted as an outage.

## 5.11.1

- Fix: alarms flapped when a reading sat on the critical threshold. The margin
  existed only at the warning boundary, so 105 / 104 / 106 across three checks
  fired three messages. Critical now downgrades only once 3 °C below the
  threshold. Affects both CPU and VRM.

## 5.11.0

Documentation and tooling sync; no behavioural change.

- Behavioural tests for every remaining callback handler, using a shared fake
  harness in `tests/fakes.py`. 506 tests.
- `docs/ARCHITECTURE.md`: layers, where decisions live, testing strategy, known
  rough edges, and how to add a command, alarm, health check or sensor type.
- `CHANGELOG.md`.
- `check.bat` wrapper around `selfcheck`.
- README: corrected test count, complete module layout, every command listed,
  documentation index.
- Migration checklist rewritten for the consolidated commands; PawnIO install
  step added; obsolete WinRing0 guidance removed.
- `pytest.ini` folded into `pyproject.toml`; `py.typed` marker added.

## 5.10.1

- Fix: `/updater` never showed the version. The patch that added it silently
  failed to apply and nothing tested the handler body.
- Rollback is a button on `/updater` rather than only the hidden `/rollback`
  command, shown once a backup exists.
- Behavioural tests for the updater callback: fake query, real handler,
  assertions on rendered text.

## 5.10.0

- `/health` is grouped into Mining, Node, System and Security sections.
- VRM temperature is informational in `/health`: shown with its colour, never
  counted as a problem, never affects the overall verdict.
- `VrmClearCelsius` added; VRM now has full hysteresis and its own alarm. A VRM
  critical never triggers automatic shutdown.
- HWiNFO removed from the codebase, config template and documentation.
- Fix: `/sensors` crashed on a call to the deleted `describe_sources`.

## 5.9.1

- Release assets are scored rather than substring-matched. XMRig renamed
  `gcc-win64` to `windows-gcc-x64`, silently breaking updates for xmrig and
  xmrig-proxy. Both naming schemes resolve now.
- `AssetPattern` config key pins a specific asset if scoring gets it wrong.
- GitHub 403 is reported as a rate limit with its reset time.
- Fix: motherboard monitoring was never enabled, so VRM sensors could not be
  found at all.
- Status dots moved outside the underline in section titles.

## 5.9.0

- VRM/MOSFET temperature in `/rig` and `/health`, detected vendor-neutrally.
- `/miners` carries one status dot per section title.
- `/updater` shows the GitHub version, release file and checksum status before
  installing.
- CPU and VRM are read from one hardware sample per command.

## 5.8.0

- PawnIO detection in `diagnose` and `selfcheck`. Recent LibreHardwareMonitor
  reads through PawnIO, not WinRing0, and returns null for every sensor without
  it — with no error of any kind.
- Corrected documentation: there is no WinRing0 conflict between the bot and
  XMRig, and no reason to start the bot first.

## 5.7.x

- Kernel driver and service checks in `diagnose`.
- Fix: four call sites kept `parse_mode` after a bulk conversion, crashing
  `/updater`. Static test added that validates every `guards.*` call against the
  real signature.

## 5.6.x

- Fix: `Message_too_long`. Splitting only ran in one send path; menu handlers
  called Telegram directly. `guards.reply` and `guards.edit` added, all 53 call
  sites converted, and a test fails the build if a handler bypasses them.
- Fix: `/log` wrapped its whole body in one `<pre>` before splitting, leaving an
  unclosed tag in one chunk.

## 5.5.x

- `selfcheck`: offline verification of config, sensors, processes, the mining
  API and the Telegram token, without sending a message.
- Duplicate bot instance detection; `Conflict` no longer floods the log.
- Elevation detection and reporting.

## 5.4.0

- Command set consolidated from 24 top-level commands to ten, with the rest
  kept as hidden shortcuts. Nothing was removed.

## 5.3.0

- Sensor selection made vendor-neutral: scored by meaning, not product name.
- Monitoring DLLs moved to a dedicated `sensors/` folder.

## 5.2.x

- `/proc`, `/earnings`, `/health`, `/log`, `/interval`, `/rollback`.
- State persisted across restarts, so a restart no longer re-announces every
  running miner or re-fires an active alarm.
- Message delivery retries rate limits and network blips.

## 5.1.x

- Fix: symbols were HTML entities, which double-escaped in messages and
  rendered verbatim in button labels. Now literal Unicode.
- Temperature and proxy-availability alarms.

## 5.0.0

Rewrite of 4.3.6. Headlines:

- **Credentials removed from source.** The old `config.py` shipped live bot
  tokens, a bearer token and a wallet address as defaults.
- **Authorisation closed.** The old ConversationHandler entry points were
  unfiltered, so any stranger could query `/api` state.
- **Zip Slip fixed** and checksums verified in the updater, which runs elevated.
- **Async made real**: no `time.sleep` in coroutines, no synchronous HTTP.
- **Watcher moved to JobQueue**, fixing a silent permanent death and an INI race.
- Message splitting on line boundaries; all dynamic values HTML-escaped.
