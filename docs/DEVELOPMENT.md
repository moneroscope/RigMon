# Development

How a change gets from an idea to the rig.

## Set up

```bat
setup_venv.bat
.venv\Scripts\python -m pip install -r requirements-dev.txt
```

## Check a change

```bat
.venv\Scripts\python -m ruff check .
.venv\Scripts\python -m pytest
```

The tests need no network, no hardware and no config, and never touch a real
config file. They cannot tell you whether sensors, xmrig-proxy or Telegram
work on a given machine; `check.bat` on the rig does that.

`docs/ARCHITECTURE.md` says where new code belongs. `tests/test_project.py`
enforces the layering, the version and the module list in the README.

## What never goes into git

`.gitignore` covers all of it. Do not force-add any of these:

- `config.ini`, `config_watcher.ini`, `config_updater_*.ini`: tokens, wallet,
  Telegram ID, rig names. Document new settings in the `.example` files.
- `rigmon_state.json`, `rigmon_history.json`, `pool_baseline.json`, `bot_log.log*`: runtime data.
- `sensors/`: third-party binaries, installed separately.

Tests and docs use made-up values: `rig-a`, `rig.example`, `1.2.3.4`.

## Release

Versions are `MAJOR.MINOR.PATCH`: a new feature raises MINOR, a fix PATCH.

1. Set the version in `rigmon/version.py`. It is the only place.
2. Add a section for it at the top of `CHANGELOG.md`.
3. Commit, tag and build:

   ```bat
   git commit -am "RigMon X.Y.Z: what changed"
   git tag -a vX.Y.Z -m "RigMon X.Y.Z"
   powershell -ExecutionPolicy Bypass -File tools\build_release.ps1
   ```

The build refuses to run with uncommitted changes, without the matching tag,
or with failing tests. It writes `dist\rigmon-X.Y.Z.zip` and its SHA256.

A tag that has been released is never moved. Fix a mistake with a new version.

## Update the rig

**From a zip:** stop the bot, extract over the bot folder, start the bot.

**From git**, once the folder is a clone: stop the bot, `git pull`, start the
bot. Unlike a zip, this also removes files a release dropped. Go back with
`git checkout vX.Y.Z`.

Either way your configs, state, `sensors\` and `.venv` stay in place, and
changed requirements are installed on the next start.

Then check on the rig:

- `check.bat` shows no `FAIL` line.
- `/health` reports Mining, Node, Computer and Security, and `/miners` lists every
  rig whole.
- Restarting the bot while a monitored miner is mining gives no new UP alert.
- What the release changed works. For the updater, `/proc` or `/power`, try it at
  a time when you can reach the rig.
