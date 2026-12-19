# Kanso Service (`service.kanso`)

Standalone Kodi background service (`xbmc.service`) and shared zero-plugin Python runtime module (`kanso_service`) for the **Kanso-Project** Kodi 21 (**Omega**) and Kodi 22 (**Piers**) ecosystem.

## Overview

- **Background Daemon (`service.py`, `kanso_service/daemon.py`):** Handles OAuth token refresh, standby-aware maintenance loops, passive SQLite WAL checkpoints, hot-update startup readiness waits, and zero-leak SWIG teardown.
- **10 AST-Enforced Zero-Plugin Leaf Modules (`resources/lib/kanso_service/`):** `migration.py`, `metrics.py`, `safe_json.py`, `connectivity.py`, `circuit_breaker.py`, `sqlite_pool.py`, `vfs.py`, `settings_proxy.py`, `http_client.py`, and `sync.py`.
- **4-Way `SettingsRouter`:** Routes settings reads/writes cleanly across `plugin.video.kanso`, `service.kanso` (62 settings), `service.subtitles.kanso`, and `service.scraper.kanso` via `kanso.*_settings_epoch` invalidation.
- **Dual `xz` SQLite Sync (`kanso_service/sync.py`):** Syncs `anime_mappings.db` (daily) and slim `v2.9` `anime_metadata.db` (weekly) from [`database.anime.kanso`](https://github.com/Kanso-Project/database.anime.kanso) with `content_sha256` short-circuiting and `PRAGMA quick_check(1)` verification.

## Verification

```bash
ruff check --select E9,F63,F7,F82,F811,F405,F541 .
python3 -W default -m pytest tests -v
python3 -m compileall -q .
```

See [AGENTS.md](AGENTS.md), [docs/README.md](docs/README.md), and [`Kanso-Project/development.kanso`](https://github.com/Kanso-Project/development.kanso).

## License

Licensed under **GPL-3.0-or-later** (see [LICENSE.txt](LICENSE.txt)).
