# -*- coding: utf-8 -*-
"""service.kanso/service.py - Sole Kodi xbmc.service Entrypoint for Kanso.

Startup order:
  1. Run self-contained pre-prune settings migration (ZERO plugin imports).
  2. Wait up to 180s (1s abort-responsive ticks) until plugin.video.kanso (v6.7.0+)
     is present on disk without an xbmc.service extension and with SERVICE_ADDON_ID in
     control.py (plain-text disk inspection BEFORE touching sys.path / sys.modules).
  3. Run startup maintenance, start MultipageWorker, and enter standby-aware poll loop
     (5s active / 1s while addonsettings open / 60s standby; 900s periodic maintenance tick).
  4. Enforce <2s deterministic shutdown teardown (1s worker join + PASSIVE WAL checkpoint + pool close).
"""

import gc
import os
import sys
import threading
import time
import xml.etree.ElementTree as ET

import xbmc
import xbmcaddon
import xbmcvfs

PLUGIN_ADDON_ID = 'plugin.video.kanso'
SERVICE_ADDON_ID = 'service.kanso'
_MEMORY_WATCHDOG_INTERVAL_S = 60.0
_SERVICE_LIB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', 'lib')
if _SERVICE_LIB_DIR not in sys.path:
    sys.path.insert(0, _SERVICE_LIB_DIR)

from kanso_service import migration  # noqa: E402


def _locate_kanso_plugin_path(require_registered=False):
    """Return filesystem path of plugin.video.kanso if installed, else None.
    When *require_registered* is True, requires xbmcaddon.Addon(PLUGIN_ADDON_ID) to
    succeed so service startup waits for Kodi AddonManager registration during upgrades."""
    if not migration.is_addon_registered(PLUGIN_ADDON_ID):
        if require_registered:
            return None
    else:
        try:
            addon = xbmcaddon.Addon(PLUGIN_ADDON_ID)
            try:
                raw_path = addon.getAddonInfo('path')
            finally:
                del addon
            if raw_path:
                translated = xbmcvfs.translatePath(raw_path)
                if translated and os.path.isdir(translated):
                    return translated
        except Exception:
            if require_registered:
                return None

    if require_registered:
        return None

    repo_sibling = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        PLUGIN_ADDON_ID,
    )
    if os.path.isdir(repo_sibling):
        return repo_sibling
    return None


def _plugin_supports_service_addon(plugin_path):
    """Plain-text on-disk readiness check BEFORE touching sys.path or importing resources.*.

    Returns True only when:
      - plugin.video.kanso/addon.xml exists and does NOT declare xbmc.service
      - plugin.video.kanso/resources/lib/ui/control.py contains SERVICE_ADDON_ID
    """
    if not plugin_path or not os.path.isdir(plugin_path):
        return False

    addon_xml = os.path.join(plugin_path, 'addon.xml')
    control_py = os.path.join(plugin_path, 'resources', 'lib', 'ui', 'control.py')
    if not os.path.isfile(addon_xml) or not os.path.isfile(control_py):
        return False

    try:
        root = ET.parse(addon_xml).getroot()
        for ext in root.findall('./extension'):
            if (ext.get('point') or '').strip() == 'xbmc.service':
                return False
    except Exception:
        return False

    try:
        with open(control_py, 'r', encoding='utf-8', errors='ignore') as cf:
            text = cf.read()
        return 'SERVICE_ADDON_ID' in text
    except OSError:
        return False


def _wait_for_compatible_plugin(monitor, max_wait_s=180.0):
    """Wait up to max_wait_s in 1.0s abort-responsive ticks for v6.7.0+ plugin registered in Kodi."""
    deadline = time.monotonic() + float(max_wait_s)
    warned_slow = False
    start_ts = time.monotonic()
    while not monitor.abortRequested():
        path = _locate_kanso_plugin_path(require_registered=True)
        if path and _plugin_supports_service_addon(path):
            if path not in sys.path:
                sys.path.insert(0, path)
            return path
        now = time.monotonic()
        if not warned_slow and (now - start_ts) >= 20.0:
            warned_slow = True
            try:
                xbmc.log(
                    f'KANSO SERVICE (0): Waiting for {PLUGIN_ADDON_ID} registration (multi-addon upgrade in progress)...',
                    xbmc.LOGINFO,
                )
            except Exception:
                pass
        if now >= deadline:
            return None
        if monitor.waitForAbort(1.0):
            return None
    return None


def _import_plugin_modules(monitor, max_wait_s=15.0):
    """Import plugin UI modules with bounded abort-responsive retry across mid-upgrade add-on swaps."""
    deadline = time.monotonic() + float(max_wait_s)
    warned = False
    _watched = (
        'resources.lib.ui.control',
        'resources.lib.ui.database_sync',
        'resources.lib.ui.domains',
    )
    preexisting = {m for m in _watched if m in sys.modules}
    while not monitor.abortRequested():
        try:
            if not migration.is_addon_registered(PLUGIN_ADDON_ID):
                raise RuntimeError(f'Companion add-on {PLUGIN_ADDON_ID} not registered in AddonManager')
            from resources.lib.ui import control, database_sync, domains
            return control, database_sync, domains
        except (RuntimeError, ImportError, OSError) as exc:
            for mod_name in _watched:
                if mod_name not in preexisting:
                    sys.modules.pop(mod_name, None)
            if not warned:
                warned = True
                try:
                    xbmc.log(
                        f'KANSO SERVICE (0): Deferring plugin import during mid-upgrade swap ({exc}); retrying',
                        xbmc.LOGWARNING,
                    )
                except Exception:
                    pass
            if time.monotonic() >= deadline:
                return None
            if monitor.waitForAbort(1.0):
                return None
    return None


def run_service_loop(monitor=None, max_wait_s=180.0):
    """Main xbmc.service execution entrypoint (testable without __main__ side effects)."""
    mon = monitor or xbmc.Monitor()

    # 1. Self-contained pre-prune settings migration (zero plugin imports)
    migration.migrate_service_settings()
    migration.migrate_subtitle_settings()
    migration.migrate_scraper_settings()

    # 2. Bounded readiness wait before adding plugin to sys.path
    plugin_path = _wait_for_compatible_plugin(mon, max_wait_s=max_wait_s)
    if not plugin_path:
        try:
            xbmc.log(
                f'KANSO SERVICE (0): {PLUGIN_ADDON_ID} (v6.7.0+) not ready or disabled; exiting cleanly',
                xbmc.LOGWARNING,
            )
        except Exception:
            pass
        if monitor is None:
            try:
                del mon
            except Exception:
                pass
        gc.collect()
        return False

    # Re-run idempotent subtitle & scraper migrations once companion add-ons are registered after upgrade
    migration.migrate_subtitle_settings()
    migration.migrate_scraper_settings()

    imported = _import_plugin_modules(mon, max_wait_s=min(30.0, float(max_wait_s)))
    if not imported:
        if monitor is None:
            try:
                del mon
            except Exception:
                pass
        gc.collect()
        return False
    control, database_sync, domains = imported
    from kanso_service import daemon, sync

    control.log('##################  RUNNING MAINTENANCE  ######################')
    if control.getBool('general.kodi.cache'):
        daemon.load_settings()
    control.process_context()
    daemon.version_check()
    database_sync.SyncDatabase()
    daemon.refresh_apis()

    if control.getInt('update.time.30') == 0 or control.getInt('update.time.7') == 0:
        threading.Thread(target=sync._maybe_sync_daily_mappings, daemon=True).start()
        sync.update_dub_json(force=False)
        daemon.sync_watchlist(True)
        daemon.cleanup_cache_databases()
        control.setInt('update.time.7', int(time.time()))
        control.setInt('update.time.1', int(time.time()))
    else:
        now_ts = int(time.time())
        did_watchlist_sync = False
        if now_ts > control.getInt('update.time.30') + 86_400:
            threading.Thread(target=sync._maybe_sync_daily_mappings, daemon=True).start()
        if now_ts > control.getInt('update.time.7') + 604_800:
            sync.update_dub_json(force=False)
            daemon.sync_watchlist(True)
            did_watchlist_sync = True
            daemon.cleanup_cache_databases()
            control.setInt('update.time.7', now_ts)
        if now_ts > control.getInt('update.time.1') + 86_400:
            if not did_watchlist_sync:
                daemon.sync_watchlist(True)
            try:
                from resources.lib.ui import database
                database.prune_stale_multipage_jobs()
            except Exception:
                pass
            control.setInt('update.time.1', now_ts)

    mem_state = control.enforce_memory_watermark(context='service_startup')
    skip_startup_prefetch = bool(mem_state.get('triggered') or control.getGlobalProp('kanso.memory_pressure') == 'true')
    if not skip_startup_prefetch:
        threading.Thread(target=daemon.prefetch_watchlist, daemon=True).start()
        threading.Thread(target=daemon.prefetch_calendar, daemon=True).start()
    else:
        control.log("Service: Skipping background pre-caching due to 32-bit memory pressure", 'warning')

    threading.Thread(target=domains.refresh_domains, daemon=True).start()
    control.log('##################  MAINTENANCE COMPLETE ######################')

    svc_monitor = daemon.Monitor()
    multipage_worker = daemon.MultipageWorker(monitor=svc_monitor)
    if skip_startup_prefetch:
        multipage_worker.set_memory_pressure(True, max_workers=1)
    multipage_worker.start()

    standby_state = {
        'in_standby': False,
        'plugin_version': daemon._read_plugin_addon_version(),
    }
    control.log(
        f"Service: Ready (plugin.video.kanso v{standby_state['plugin_version'] or 'unknown'})",
        'info',
    )
    last_maintenance_ts = time.monotonic()
    last_mem_watchdog_ts = last_maintenance_ts
    was_settings_open = False

    try:
        while not svc_monitor.abortRequested():
            in_standby = control.is_device_in_standby()
            settings_open = False
            if not in_standby:
                try:
                    settings_open = bool(xbmc.getCondVisibility('Window.IsActive(addonsettings)'))
                except Exception:
                    settings_open = False

            if was_settings_open and not settings_open:
                svc_monitor.check_plugin_settings_changed(force=False)
                svc_monitor.check_subtitle_settings_changed(force=False)
            was_settings_open = settings_open

            if not in_standby and not settings_open:
                svc_monitor.check_plugin_settings_changed(force=False)
                svc_monitor.check_subtitle_settings_changed(force=False)

            now_mono = time.monotonic()
            if (now_mono - last_maintenance_ts) >= 900.0:
                last_maintenance_ts = now_mono
                last_mem_watchdog_ts = now_mono
                daemon._run_periodic_maintenance_tick(multipage_worker, standby_state)
            elif not in_standby and (now_mono - last_mem_watchdog_ts) >= _MEMORY_WATCHDOG_INTERVAL_S:
                last_mem_watchdog_ts = now_mono
                try:
                    control.enforce_memory_watermark(
                        context='service_watchdog',
                        multipage_worker=multipage_worker,
                    )
                except Exception as e:
                    control.log(f"Service memory watchdog notice: {e}", 'debug')

            poll_s = 60.0 if in_standby else (1.0 if settings_open else 5.0)
            if svc_monitor.waitForAbort(poll_s):
                break
    finally:
        daemon._shutdown_cleanup(multipage_worker)
        try:
            del multipage_worker
        except Exception:
            pass
        try:
            del svc_monitor
        except Exception:
            pass
        if monitor is None:
            try:
                del mon
            except Exception:
                pass
        try:
            control.release_kodi_proxies()
        except Exception:
            pass
        try:
            sync.cleanup_proxies()
        except Exception:
            pass
        gc.collect()

    return True


if __name__ == '__main__':
    run_service_loop()
