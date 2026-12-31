# Architecture

## Layers

Dependencies flow one way. Anything pointing the other direction is a bug.

```
bot/          Telegram: handlers, keyboards, formatting, delivery
  ↓
services/     Business logic: API clients, updater, sensors, alarms
  ↓
infra/        I/O primitives: http, ini, logging, persistence, masking
  ↓
domain/       Typed payload models. Depends on nothing.
```

`constants.py` may be read by every layer, `settings.py` by `services/` and
`bot/`. `tests/test_project.py` fails the build if an import points up the stack.

This is why the whole suite runs with no network, no Windows and no hardware: the
pure logic lives below `bot/`, and the parts that cannot be tested that way
(`services/processes.py`, the .NET loading in `services/sensors.py`) are
isolated in two modules.

## Where the important decisions live

**`domain/models.py`** owns every positional index into the xmrig-proxy
payloads. Parsing happens once at the boundary and the rest of the code sees
dataclasses, so a change in the payload is a change to one constant.

**`services/sensors.py`** scores sensors by meaning rather than matching product
names. One ladder for CPU, one for VRM. Nothing in it mentions a vendor, so
moving the bot to different hardware needs no config change.

**`services/supervisor.py`** decides when to restart a crashed miner, as a
pure function: debounce, a sliding restart budget, and processes held because
they were stopped on purpose.

**`services/alerts.py`** holds the alarm state machines as pure functions taking
a state object and returning messages. Hysteresis, debounce and the
enable/clear bands are all testable without a bot, a network or a thermometer.

**`bot/guards.py`** is the only place messages are sent. Everything splits,
retries transient Telegram errors, and gives up on permanent ones. A test
fails the build if any handler calls `edit_message_text` or `reply_html`
directly, because those bypass splitting.

Buttons are acknowledged with `guards.acknowledge`, never `query.answer()`,
which raises for a press that Telegram delivered late. A handler that can change
something must stop when it returns False, through `guards.reject_late_press`,
after it has dealt with Cancel and Abort.

**`bot/formatting.py`** builds every message. Long lists are built as
`Block`s — one per miner — and `pack_blocks` groups whole blocks into messages
under two budgets: characters, and Telegram's limit of about 100 formatting
entities per message. Telegram does not reject a message over the entity
limit; it renders everything past it as plain text. `split_message` respects both budgets
too, for everything else.

**`bot/maintenance.py`** holds the one lock for disruptive actions and the
quiet window after them; see Concurrency.

**`infra/redact.py`** masks private values in every log line as it is written,
by shape and by the exact values from the config. New secrets go into
`Settings.private_values()`.

**`bot/incidents.py`** remembers which message reported each open problem, so
easing and recovery edit it instead of sending another. Problems go through
`raise_alert`, which rings; `ease` and `resolve` never do. Other routine news
uses `guards.notify(..., silent=True)`.

**`services/poolguard.py`** compares xmrig-proxy's pools with the approved ones
in `pool_baseline.json`. That file is separate from the state file because state
expires after six hours and an approval must not.

**`services/node.py`** starts and stops monerod and p2pool together, through a
launch script that supervises both. Used when `Settings.node_script` is set.
Never kill either program in that mode: the script reacts by stopping the other.

**`services/heartbeat.py`** decides what to tell an outside monitor: alive, just
started, or not mining. It is how a dead rig gets noticed at all.

**`bot/historylog.py`** records what `/history` shows. `incidents.py` calls it when a
problem ends, the supervisor and the payout check when they act, and a job of its own
notes every minute that the bot is alive and every 10 minutes the hashrate. The reports job
(`handlers/reports.py`) adds internet outages and sends the weekly summary from the same data. The file is
separate from the state file, which is discarded after six hours.

**`bot/statestore.py`** persists watcher, alarm, supervisor and payout state as JSON
beside the config files. Deliberately not PTB's `PicklePersistence`, which would persist
all of `bot_data` — including `Settings`, which must come from the config files
on every boot rather than from a stale pickle.

## Concurrency

One event loop. Recurring jobs on PTB's `JobQueue`: the watcher, the alarm
check, the payout check, the active pool, the live status and, when configured, the wallet guard,
the auto-restart supervisor and the heartbeat. All take their settings from `bot/jobs.py`. No
threads of our own.

Anything that stops or starts mining processes (updates, rollbacks, `/proc`,
automatic restarts, and `/power` when it stops the node) runs under the single
lock in `bot/maintenance.py`. A second request is refused, not queued. The
handlers for these run with `block=False`, so other commands still answer
meanwhile. When the lock is released, a quiet window opens, and the watcher, the
proxy alarm and the supervisor skip their checks until it closes. **A new disruptive action must take this lock**, or it
reintroduces both the concurrent-update bug and the DOWN/UP storm.

Everything blocking goes through `asyncio.to_thread`: process control, sensor
reads, the updater's download-extract-restart chain. A blocking call
inside a coroutine freezes the whole bot.

HTTP uses one shared `httpx.AsyncClient` with timeouts on every call.
Successful answers are shared for a few seconds between jobs; failures never are.

## Testing strategy

| Kind | Files | What it catches |
|---|---|---|
| Unit | most of `tests/`, including `test_supervisor.py` | Logic errors in pure functions |
| Behavioural | `test_updater_flow.py`, `test_handler_flows.py`, `test_maintenance.py`, `test_late_press.py` | Handler bodies — what the user actually sees, the maintenance lock, the quiet window, late button presses |
| Static | `test_call_sites.py` | Invalid keywords, unanswered callbacks, layering |
| Structural | `test_project.py`, `test_examples.py`, `test_commands.py`, `test_message_limits.py` | Layering, version and docs drift, example configs that miss a setting, command surface drift, unsplit sends, character and entity budgets, miners never split |

The static and behavioural tiers exist because of real failures. Unit tests
covered the *functions* handlers call, but nothing exercised the handler
bodies, so several bugs shipped green: three formatter functions deleted by a
bad edit, `parse_mode` left on converted call sites, a version display whose
patch silently never applied.

**When adding a callback handler, add a behavioural test for it.** The pattern
is in `test_updater_flow.py`: a fake query object, the real callback, assertions
on the rendered text.

## Known rough edges

Honest list, none of them affecting behaviour:

- **`WatchState` lives in `bot/handlers/watcher.py`** but is a domain model.
  `bot/statestore.py` imports it inside function bodies to break the resulting
  circular import. Moving it to `domain/` removes the workaround.
- **Orchestration sits in handlers.** `DEPENDENCIES`, `_run_update` and
  `_restart_after` in `handlers/updater.py`, and `_apply`/`_start` in
  `handlers/processes.py`, are business logic. Extracting them would let a
  scheduled job trigger an update, not just a button.
- **`settings.py` does three jobs**: load, validate, and generate files
  (INI templates, the sensors README). Bootstrap belongs in its own module.
- **`BASE_DIR` resolves at import** from the environment, which is why
  `test_settings.py` needs `importlib.reload`. Any test needing `reload` is
  telling you something is resolved too early.
- **The jobs themselves are thinly tested.** Every callback handler has a
  behavioural test now, but the alerts and supervisor `tick` functions are
  covered only through the pure logic they call and a few direct calls. The
  watcher `tick` has a behavioural test; the other two should get one.
- **Supervisor state shares the six-hour staleness rule** of the state file.
  After a longer outage, a process you stopped through `/proc` is no longer
  remembered as stopped on purpose.

## Adding things

**A new command:** handler function in `bot/handlers/`, entry in `MENU_COMMANDS`
or `HIDDEN_COMMANDS` in `bot/app.py`. The menu is registered with Telegram
automatically at startup.

**A new alarm:** a pure `evaluate_*` function in `services/alerts.py` taking
`(state, reading, config)` and returning `list[Alert]`, fields on `AlertState`
with `to_dict`/`from_dict` entries so it survives restarts, and a call in
`handlers/alerts.py::tick`.

**A new health check:** a `check_*` function in `services/health.py` returning a
`Check` with its section, a short `detail` for the list and, unless it is OK, a
`problem` sentence for the top. Set `informational=True` if it should be visible but
not affect the overall verdict, as VRM temperature is.

**A new pool:** a module in `services/` for the figures only that pool can give, as
`moneroocean.py` and `p2pool.py` are, and its address in `identify()` in
`services/pools.py`. Handlers ask `poolwatch.status_of(bot_data)` which pools are in
use, and never contact a pool that is not.

**A new sensor type:** a scoring ladder in `services/sensors.py` following the
CPU and VRM ones. Match on meaning, never on a product name.

**A new list-style message:** build it as `formatting.Block`s, one per item,
the section headline riding with the first, and send
`formatting.pack_blocks(blocks)`. Passing a list to `guards.send` sends each
entry as-is. Do not build one long string for a list that grows with the rig.

**A new action that stops or starts processes:** check
`maintenance.get(bot_data).busy`, refuse with `maintenance.busy_message` if
set, otherwise run inside `async with window.hold(label, quiet_secs)`. If it
stops something on purpose, `statestore.supervisor_state(bot_data).hold(name)`
so auto-restart leaves it alone.
