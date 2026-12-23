# `service.kanso` Documentation

Background daemon (`xbmc.service`, 60s active 32-bit memory watchdog + 900s standby-aware maintenance loop) and shared zero-plugin `kanso_service` Python module (10 AST-enforced leaf modules, 4-way `SettingsRouter`, low-memory RO SQLite 2 MiB cache cap + `PRAGMA shrink_memory`, `content_sha256` daily/weekly `xz` SQLite DB sync).

See [README.md](../README.md) and [AGENTS.md](../AGENTS.md).
