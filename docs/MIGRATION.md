# Migrating from 4.3.6

## 1. Revoke your credentials first

Versions before 5.0 kept credentials and personal settings as defaults in the
source, so anyone who received a copy of the source received those too.

Before anything else:

1. Message BotFather, `/revoke` on both bots, and note the new tokens.
2. Rotate `BearerTokenPROD` in your xmrig-proxy config and restart the proxy.
3. If the code is in git, purge the history:
   ```bash
   git filter-repo --invert-paths --path config.py
   ```
   Force-push, then rotate the tokens *again* — anyone who cloned before the
   rewrite still has the old ones.
4. Enable two-factor authentication on the Telegram account that owns the bot.

The new code never writes credentials into source. `tests/test_settings.py`
contains a regression guard that scans the package for anything shaped like a
Telegram token or a Monero address and fails the build if it finds one.

## 2. Install

Keep the old folder until the new one works.

```bat
cd C:\MONERO
ren tgBot tgBot-old
mkdir tgBot
cd tgBot
REM copy the new files here
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

## 2a. Install PawnIO

LibreHardwareMonitor reads CPU and VRM sensors through PawnIO. Without it every
reading comes back null, with no error — the failure looks exactly like a
permissions problem.

Extract the LibreHardwareMonitor release into `sensors\` (unblock the zip
*before* extracting, and copy every `.dll`), then run
`sensors\LibreHardwareMonitor.exe` once as administrator and accept the PawnIO
installation prompt.

`python -m rigmon.diagnose` reports PawnIO's service state explicitly.

## 3. Bring your configuration across

The INI format is unchanged, so copy them over:

```bat
copy ..\tgBot-old\config.ini .
copy ..\tgBot-old\config_watcher.ini .
copy ..\tgBot-old\config_updater_prod.ini .
copy ..\tgBot-old\config_updater_dev.ini .
```

Then update `config.ini` with the new tokens and add the three new sections:

```ini
[Temperature]
; Leave empty. Sensor selection is automatic now; the old hardcoded
; CPU Core #2 / CPU CCD Max were an arbitrary single core and an OHM-specific
; AMD name respectively.
CpuSensorNames =

[MoneroOcean]
; Previously hardcoded in mo_stats.py.
Miners =

[Updater]
RequireChecksum = True

[Alerts]
Enabled = True
CheckIntervalSecs = 120
TempWarnCelsius = 80
TempClearCelsius = 75
TempCriticalCelsius = 95
TempCriticalAction = none
ProxyDownAfterChecks = 3
DiskWarnGiB = 20
```

If `config_updater_prod.ini` or `config_updater_dev.ini` is missing, the bot
writes a template rooted at `c:\MONERO` and logs a warning rather than failing
to start. Check the paths before running `/updater`.

Missing sections fall back to sensible defaults, so the bot starts either way.

## 4. Update the shortcut

The `.lnk` points at `runTgBot.bat`, which is still the entry point. Nothing to
change unless you renamed the folder — in which case fix the shortcut target.

The batch file now activates `.venv` and runs `python -m rigmon` rather than
`main.py`.

## 5. Verify

Before starting the bot, run the self-check:

```bat
.venv\Scripts\python -m rigmon.selfcheck
```

It validates the config, loads the sensor library, takes a temperature reading,
lists the mining processes, verifies the Telegram token, and calls the proxy
and node APIs — without sending a message or polling. Fix any `FAIL` lines
first; `WARN` lines are often fine.

Then start it and work through this list:

- [ ] Bot answers `/start` and the Telegram `/` menu shows ten commands
- [ ] `/health` reports Mining, Node, System and Security sections
- [ ] `/rig` shows node height, XMR price, uptime, disk, CPU **and VRM**
      temperature
- [ ] `/miners` lists active and offline miners, with one status dot per
      section title
- [ ] `/earnings` shows plausible XMR and EUR figures
- [ ] `/proc` shows all four processes with correct running/stopped state, and
      stopping then starting xmrig works
- [ ] `/sensors` lists your hardware sensors and names the one it selected
- [ ] `/alerts` shows a sensor, a library, and both CPU and VRM thresholds
- [ ] `/settings` reaches API access, alert thresholds and intervals
- [ ] `/updater` on **xmrig**: selecting it shows the exact GitHub version
      before you confirm, the update succeeds, and xmrig restarts
- [ ] After one update, `/updater` shows a **Roll back** button
- [ ] `/watcher` enables, Add miner accepts a typed name, and each watched
      miner has a Remove button
- [ ] A miner starting produces an UP alert; stopping produces DOWN with a
      plausible mining time
- [ ] `/power` asks for confirmation, and Abort pending cancels the countdown
- [ ] `/debug` reaches the log, sensors and state reset
- [ ] `/log` returns recent lines with no token or wallet visible
- [ ] Restart the bot while a watched miner is mining — you should get **no**
      duplicate UP alert, and `rigmon_state.json` should exist beside config.ini
- [ ] Message a stranger's account at the bot — it must not respond at all

Shortcuts worth confirming still work: `/n`, `/s`, `/a`, `/o`, `/stats`.

## 6. Things that changed behaviourally

| Area | Before | Now |
|---|---|---|
| `/api`, `/updater`, `/watcher` | Type `/xmrig` after the menu | Tap a button |
| `/turn_off_rig` | Powered off 30s after one keystroke | Confirmation button, then a 30s countdown you can abort with `/cancel_power` |
| Watcher startup | Enabled by default | Disabled by default; enable with `/watcher` |
| Watcher on API failure | Fired DOWN for every miner, then UP on recovery | Holds state and logs a warning |
| Watcher on crash | Died silently and permanently | Logs the exception, next tick runs |
| Updater result | Always reported success | Reports the real outcome |
| Updater checksums | None | Verified; refuses on mismatch |
| Free disk space | Frozen at bot start | Read per command |
| Restarting the bot | Re-announced every running miner as UP | State persisted; no duplicate alerts |
| Failed message delivery | Dropped after one attempt | Retries rate limits and network blips |
| Old version folders | Accumulated forever | Newest three kept per package |
| Previous binary | Backed up, never readable | `/rollback` restores it |
| Job intervals | Restart required | `/interval` applies immediately |
| Reading temperature | Needed WinRing0, contending with XMRig's MSR mod | Uses PawnIO; no conflict, start in any order |
| VRM temperature | Not read at all | Shown in `/rig` and `/health`, with its own alarm |
| CPU temperature | New sensor handle per reading, never closed | One cached handle, closed at shutdown |
| Message splitting | Cut every 4096 raw characters | Splits on line boundaries |
| Miner names in messages | Interpolated raw into HTML | Escaped |
| Unknown users | Could run `/api`, `/watcher`, `/updater` entry points | Blocked before any handler |

## 6a. The command set was consolidated

Twenty-four top-level commands became ten, with the rest kept as hidden
shortcuts. Nothing was removed — every old command still resolves.

| Old | Now |
|---|---|
| `/a` + `/o` | `/miners` (one message, one pair of requests) |
| `/n` + `/s` | `/rig` |
| `/stats` + `/earnings` | `/earnings` |
| `/api` + `/alerts` + `/interval` | `/settings` |
| `/turn_off_rig` + `/restart_rig` + `/cancel_power` | `/power` |
| `/log` + `/sensors` + `/resetstate` | `/debug` |
| `/updater` + `/rollback` | `/updater` |

`/n`, `/s`, `/a` and `/o` are worth keeping in muscle memory — they are fast to
type and each renders one section of its merged command.

## 7. New commands

- `/proc` — start, stop and restart mining processes. Previously there was no
  way to restart a crashed xmrig short of running a full update.
- `/earnings` — payouts and income estimates in XMR and EUR
- `/alerts` — alarm thresholds, current state, and which sensor is in use
- `/sensors` — enumerate hardware sensors
- `/watch <name>` and `/unwatch <name>` — edit the watch list from chat
- `/health` — one verdict across proxy, node, processes, temperature, disk and
  API exposure. What you'd type first when something feels off.
- `/rollback` — restore the binary the last update set aside. The backup was
  always written; nothing could read it.
- `/interval` — change job intervals without restarting
- `/log [n]` — tail the bot log into chat, credentials masked. Every failure
  message elsewhere says "check bot_log.log", which meant getting onto the rig.
- `/resetstate` — discard saved watcher and alarm state
- `/cancel_power` — abort a pending shutdown or restart

The Telegram `/` menu is registered automatically at startup. You no longer
need to paste the command list into BotFather — the comment block in the old
`config.py` that held it is gone. `/turn_off_rig` and `/restart_rig` are
deliberately excluded from the menu so they cannot be tapped by accident.

## 7a. New alarms

Two timed alarms did not exist before:

- **Temperature**, with hysteresis. On your release-notes To Do list.
- **Proxy availability.** The rewritten watcher holds state when the API is
  unreachable instead of firing DOWN for every miner, which fixed the false
  alarms — but that left a genuinely dead proxy silent. This closes it.

Both are on by default. Turn them off with `[Alerts] Enabled = False`.

## 8. Rolling back

The old folder is untouched. Stop the new bot, start
`tgBot-old\runTgBot.bat`. The INI files are compatible in both directions;
the extra sections the new version reads are ignored by the old one.

## 9. Upgrading from 5.11.x to 5.12.x

No config change is required. Copy the new files over the old ones. The zip
contains no `config.ini`, `config_watcher.ini`, updater config, state file or
`sensors\` folder, so your own are not overwritten. Then restart the bot.

Optional additions, all with working defaults. Copy them from the `.example`
files:

- `[Supervisor]` in `config.ini`. Auto-restart of xmrig and xmrig-proxy is off
  until you set `Enabled = True`.
- `[Alerts] MaintenanceQuietSecs`, default 180.
- `[WatcherActive] DownAfterChecks` in `config_watcher.ini`, default 2. With
  the default, a DOWN alert arrives one check later than before; set it to 1
  for the old timing.

`rigmon_state.json` from 5.11 loads unchanged. Packages installed before 5.12
show "unknown (binary dated …)" in `/updater` until their next update.

Then check:

- [ ] `.venv\Scripts\python -m pytest` passes on the rig.
- [ ] `/miners` with every rig connected: each miner is formatted, and none is
      split across two messages.
- [ ] `/alerts` shows the new Auto-restart section.
