# `service.kanso` Agent Rules (`AGENTS.md`)

> **Master Rules:** Follow `development.kanso/AGENTS.md` ([GitHub](https://github.com/Kanso-Project/development.kanso/blob/main/AGENTS.md)). Place optional machine-local notes in gitignored `AGENTS.local.md`.

## 1. Standalone Verification & Test Commands

```bash
ruff check --select E9,F63,F7,F82,F811,F405,F541 .
python3 -W default -m pytest tests -v
python3 -m compileall -q .
kodi-addon-checker . --branch omega --skip-dependency-checks  # optional if installed
```

## 2. Purpose & Extension Points (`addon.xml`)

- **Add-on ID:** `service.kanso` (*Kanso Service*, published to `omega/` and `piers/`).
- **Extensions (order matters for repo visibility):**
  1. `xbmc.service` (`service.py`) — background OAuth refresh, daily/weekly DB sync, passive WAL checkpoints, standby throttle.
  2. `xbmc.python.module` (`resources/lib`) — exports the shared `kanso_service` package.

## 3. Dependency (`C-27`) & IPC Contracts

- **`<requires>`:** `xbmc.python` (`3.0.1`) and Kodi script modules (`beautifulsoup4`, `soupsieve`, `web-pdb`, `inputstreamhelper`, `pyqrcode`) only.
- **Don't** add `<import addon="plugin.video.kanso"/>` or import `resources.*` from `plugin.video.kanso` in any of the 10 leaf modules.
- **Do** synchronize cross-addon settings and state via the 4-way `SettingsRouter` (`plugin`, `service`, `subtitles`, `scraper`), `kanso.*` `Window(10000)` properties, `kanso.{service,subtitle,scraper}_settings_epoch`, and `KANSO_METRIC` log lines.

## 4. Key Entrypoints & Leaf Modules

- `service.py`: Startup readiness wait (180s across multi-addon hot-updates), pre-prune settings migration, standby-aware daemon loop with 60s active 32-bit memory watchdog (`C-55`/`C-59`) + 900s maintenance tick, clean `< 2s` SWIG teardown + `gc.collect()`.
- `resources/lib/kanso_service/`: `daemon.py` + **10 AST-enforced zero-plugin leaf modules**: `migration.py`, `metrics.py`, `safe_json.py`, `connectivity.py`, `circuit_breaker.py`, `sqlite_pool.py`, `vfs.py`, `settings_proxy.py`, `http_client.py`, `sync.py`.
- `resources/settings.xml`: 62 service settings across 3 categories.

## 5. Repository Invariants (Don't / Do)

- **Leaf Module Isolation:** **Don't** import `plugin.video.kanso` or third-party modules inside the 10 `kanso_service` leaves. **Do** keep AST isolation tests green on every edit.
- **Slim `v2.9` DB Sync (`sync.py`):** **Don't** re-download unchanged databases or swap unverified files. **Do** short-circuit via `manifest.json` `content_sha256`/`.etag` (daily `mappings.db`, weekly `anime_metadata.db`), verify SHA-256 + `PRAGMA quick_check(1)`, and retain `.bak` rollback.
- **SQLite & Abort Hygiene:** **Don't** create `*.db.lock` files or sleep `> 500ms`. **Do** use `threading.RLock()`, RO URI pools with refcounted deferred close, `PRAGMA mmap_size = 0` + `PRAGMA cache_size = -2048` on low-memory RO pools + `shrink_thread_connections()`, and `waitForAbort()`.
- **Git Signing:** Pass `--no-gpg-sign` on `git commit` and `--no-sign` on `git tag` in automated environments without GPG access.

See [README.md](README.md) and [docs/README.md](docs/README.md) for module overview.
