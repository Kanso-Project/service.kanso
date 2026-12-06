# `service.kanso` Agent Rules (`AGENTS.md`)

- Follow workspace rules in `../AGENTS.md` and `../docs/`.
- **Zero-Plugin & Zero-Circular-Import Invariant:** `addon.xml` must never `<import addon="plugin.video.kanso"/>`, and all 10 leaf modules in `resources/lib/kanso_service/` (`migration.py`, `metrics.py`, `safe_json.py`, `connectivity.py`, `circuit_breaker.py`, `sqlite_pool.py`, `vfs.py`, `settings_proxy.py`, `http_client.py`, `sync.py`) must maintain zero imports from `plugin.video.kanso` (`resources.*`).
- Pass `--no-gpg-sign` on commits and `--no-sign` on tags.
