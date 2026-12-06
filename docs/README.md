# `service.kanso` Documentation

- **Add-on ID:** `service.kanso` (`v1.0.0`), Python module `kanso_service` (`resources/lib/kanso_service/`).
- **10 Leaf Modules:** `migration.py`, `metrics.py`, `safe_json.py`, `connectivity.py`, `circuit_breaker.py`, `sqlite_pool.py`, `vfs.py`, `settings_proxy.py`, `http_client.py`, `sync.py`.
- **Daemon (`kanso_service/daemon.py` & `service.py`):** 15-minute OAuth refresh, daily `database.anime.kanso` sync, `MultipageWorker`, passive SQLite WAL checkpoints, and 3-way `kanso.{service,subtitle}_settings_epoch` notifications across `62` service settings.
