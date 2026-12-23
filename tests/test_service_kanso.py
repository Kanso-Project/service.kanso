"""Hermetic unit and AST boundary tests for service.kanso."""

import ast
import os
import sqlite3
import unittest
import xml.etree.ElementTree as ET

import conftest  # noqa: F401
from unittest.mock import MagicMock
from kanso_service import metrics, migration, sqlite_pool, sync

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
LEAF_MODULES = (
    'migration.py', 'metrics.py', 'safe_json.py', 'connectivity.py',
    'circuit_breaker.py', 'sqlite_pool.py', 'vfs.py',
    'settings_proxy.py', 'http_client.py', 'sync.py',
)


class TestServiceKanso(unittest.TestCase):
    def test_addon_xml_has_zero_plugin_reverse_imports(self):
        root = ET.parse(os.path.join(REPO_ROOT, 'addon.xml')).getroot()
        self.assertEqual(root.attrib.get('id'), 'service.kanso')
        self.assertTrue((root.attrib.get('version') or '').startswith('1.'))
        imports = {el.attrib.get('addon') for el in root.findall('./requires/import')}
        self.assertNotIn('plugin.video.kanso', imports)
        self.assertNotIn('context.kanso', imports)
        self.assertNotIn('service.subtitles.kanso', imports)

    def test_leaf_modules_have_zero_plugin_imports(self):
        pkg_dir = os.path.join(REPO_ROOT, 'resources', 'lib', 'kanso_service')
        for fn in LEAF_MODULES:
            path = os.path.join(pkg_dir, fn)
            self.assertTrue(os.path.isfile(path), fn)
            with open(path, 'r', encoding='utf-8') as f:
                tree = ast.parse(f.read(), filename=path)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(alias.name.startswith('resources'), f"{fn}: {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertFalse(node.module.startswith('resources'), f"{fn}: {node.module}")

    def test_metrics_and_sync_urls_use_kanso_branding(self):
        line = metrics.format_metric_line('route', route='tv_shows', total_ms=42, ok=True)
        self.assertTrue(line.startswith('KANSO_METRIC event=route'))
        self.assertIn('Kanso-Project/database.anime.kanso', sync.MAPPINGS_XZ_URL)
        self.assertIn('Kanso-Project/database.anime.kanso', sync.METADATA_XZ_URL)

    def test_sqlite_pool_deferred_close_refcounting(self):
        conn = sqlite3.connect(':memory:')
        sqlite_pool.acquire_connection(conn)
        sqlite_pool._close_or_defer(conn)
        self.assertEqual(conn.execute('SELECT 1').fetchone()[0], 1)
        sqlite_pool.release_connection(conn)
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute('SELECT 1')

    def test_scraper_migration_uses_set_string_list_for_list_settings(self):
        from kanso_service import settings_proxy
        self.assertEqual(migration.SCRAPER_SETTING_SPECS['embed.config'][0], 'list[string]')
        self.assertEqual(migration.SCRAPER_SETTING_SPECS['torrentio.config'][0], 'list[string]')
        self.assertIn('provider.seadex', settings_proxy.SCRAPER_SETTING_IDS)
        self.assertIn('provider.tsukihime', settings_proxy.SCRAPER_SETTING_IDS)

        mock_settings = MagicMock()
        ok = migration._write_typed(mock_settings, 'embed.config', 'list[string]', 'hd-1, megacloud, vidplay')
        self.assertTrue(ok)
        mock_settings.setStringList.assert_called_once_with('embed.config', ['hd-1', 'megacloud', 'vidplay'])
        mock_settings.setString.assert_not_called()

    def test_connectivity_gate_ttl_anchored_after_slow_probe(self):
        """Regression for <device-ip>: 16s DNS timeout inside probe() must not expire dns_gate 2ms after tripping."""
        import socket
        from unittest.mock import patch
        from kanso_service import connectivity

        clock = {'t': 1000.0}
        props = {}
        events = []

        def fake_time():
            return clock['t']

        def slow_failed_probe():
            # Simulate DNS getaddrinfo blocking for 16s (> 15s TTL)
            clock['t'] += 16.0
            return False

        gate = connectivity.ConnectivityGate(
            ttl_seconds=15.0,
            get_prop_fn=lambda k: props.get(k, ''),
            set_prop_fn=lambda k, v: props.__setitem__(k, v),
            clear_prop_fn=lambda k: props.pop(k, None),
            metric_fn=lambda ev, level='info', **kw: events.append((ev, kw)),
            verify_connectivity_fn=slow_failed_probe,
        )

        with patch.object(connectivity.time, 'time', side_effect=fake_time):
            tripped = gate.record_failure('hianime.at', socket.gaierror(-3, 'Temporary failure in name resolution'))
            self.assertTrue(tripped)
            # 2ms later, gate MUST remain tripped (NOT immediately ttl_expired!)
            clock['t'] += 0.002
            self.assertTrue(gate.is_tripped())
            self.assertEqual([kw.get('state') for _, kw in events], ['tripped'])
            # After full 15s from probe completion, gate clears cleanly
            clock['t'] += 15.1
            self.assertFalse(gate.is_tripped())
            self.assertEqual([kw.get('state') for _, kw in events], ['tripped', 'cleared'])

    def test_streaming_xz_sync_requires_anime_table_checks_fallback_sha_and_decouples_retry(self):
        import hashlib
        import lzma
        import tempfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as td:
            src_good = os.path.join(td, 'good.db')
            c = sqlite3.connect(src_good)
            c.execute('CREATE TABLE anime (mal_id INTEGER PRIMARY KEY, mal_title TEXT)')
            c.execute("INSERT INTO anime VALUES (52991, 'Frieren')")
            c.commit()
            c.close()
            with open(src_good, 'rb') as f:
                good_raw = f.read()
            good_xz = lzma.compress(good_raw)
            good_sha = hashlib.sha256(good_raw).hexdigest()

            src_notbl = os.path.join(td, 'notbl.db')
            c2 = sqlite3.connect(src_notbl)
            c2.execute('CREATE TABLE wrong_tbl (x INTEGER)')
            c2.commit()
            c2.close()
            with open(src_notbl, 'rb') as f:
                notbl_raw = f.read()

            # 1. Chunked streaming decompression writes valid SQLite + matches SHA-256
            out_tmp = os.path.join(td, 'streamed.db')
            sha, written, first16 = sync._decompress_chunks_to_file(
                sync._iter_bytes_chunks(good_xz, chunk_size=128), out_tmp, url='anime_mappings.db.xz'
            )
            self.assertEqual(sha, good_sha)
            self.assertEqual(written, len(good_raw))
            self.assertTrue(first16.startswith(b'SQLite format 3\x00'))

            # 2. update_mappings_db rejects DB missing 'anime' table and enforces manifest SHA on fallback URL
            fake_paths = {
                'data_path': td,
                'mapping_db': os.path.join(td, 'mappings.db'),
                'metadata_db': os.path.join(td, 'anime_metadata.db'),
                'maldub_file': os.path.join(td, 'mal_dub.json'),
            }
            resp_bad_tbl = MagicMock(status_code=200, content=notbl_raw, headers={})
            with patch.object(sync, '_paths', return_value=fake_paths), \
                 patch.object(sync, '_get_setting', return_value=''), \
                 patch.object(sync, '_set_setting'), \
                 patch.object(sync, '_http_get', return_value=resp_bad_tbl), \
                 patch.dict(sync._hooks, {'http_get_fn': lambda u, **kw: resp_bad_tbl}):
                self.assertFalse(sync.update_mappings_db(url='https://example.test/notbl.db'))

            resp_503 = MagicMock(status_code=503, content=b'', headers={})
            resp_raw_wrong = MagicMock(status_code=200, content=good_raw, headers={})

            def _fallback_http(url, **kw):
                return resp_503 if url.endswith('.xz') else resp_raw_wrong

            with patch.object(sync, '_paths', return_value=fake_paths), \
                 patch.object(sync, '_get_setting', return_value=''), \
                 patch.object(sync, '_set_setting'), \
                 patch.object(sync, '_fetch_mappings_manifest_sha256', return_value='0' * 64), \
                 patch.dict(sync._hooks, {'http_get_fn': _fallback_http}):
                # Must fail because fallback URL now also validates manifest_sha!
                self.assertFalse(sync.update_mappings_db())

            # 3. _maybe_sync_daily_mappings does NOT stamp update.time.30 when metadata sync fails
            stamped = []
            with patch.object(sync, '_abort_requested', return_value=False), \
                 patch.object(sync, '_is_standby', return_value=False), \
                 patch.object(sync.xbmc, 'Player', return_value=MagicMock(**{'isPlayingVideo.return_value': False})), \
                 patch.object(sync, '_get_int', return_value=0), \
                 patch.object(sync, '_set_int', side_effect=lambda k, v: stamped.append((k, v))), \
                 patch.object(sync, 'update_mappings_db', return_value=True), \
                 patch.object(sync, 'update_metadata_db', return_value=False):
                self.assertTrue(sync._maybe_sync_daily_mappings())
                self.assertEqual(stamped, [])

    def test_manifest_sha_short_circuit_and_weekly_metadata_cadence(self):
        """Local manifest SHA-256 short-circuits downloads and metadata syncs weekly after first install."""
        import hashlib
        import lzma
        import sqlite3
        import tempfile
        import time
        from unittest.mock import MagicMock, patch
        from kanso_service import sync

        with tempfile.TemporaryDirectory() as td:
            src_map = os.path.join(td, 'src_map.db')
            cm = sqlite3.connect(src_map)
            cm.execute('CREATE TABLE anime (mal_id INTEGER PRIMARY KEY)')
            cm.execute('INSERT INTO anime VALUES (1)')
            cm.commit()
            cm.close()
            with open(src_map, 'rb') as f:
                map_raw = f.read()
            map_xz = lzma.compress(map_raw)
            map_sha = hashlib.sha256(map_raw).hexdigest()

            src_meta = os.path.join(td, 'src_meta.db')
            cd = sqlite3.connect(src_meta)
            cd.execute('CREATE TABLE anime_metadata (mal_id INTEGER PRIMARY KEY)')
            cd.execute('INSERT INTO anime_metadata VALUES (1)')
            cd.commit()
            cd.close()
            with open(src_meta, 'rb') as f:
                meta_raw = f.read()
            meta_xz = lzma.compress(meta_raw)
            meta_sha = hashlib.sha256(meta_raw).hexdigest()

            fake_paths = {
                'data_path': td,
                'mapping_db': os.path.join(td, 'mappings.db'),
                'metadata_db': os.path.join(td, 'anime_metadata.db'),
                'maldub_file': os.path.join(td, 'mal_dub.json'),
            }
            manifest_payload = {
                'files': {
                    'raw': {'sha256': map_sha, 'content_sha256': 'a' * 64},
                    'metadata_raw': {'sha256': meta_sha, 'content_sha256': 'b' * 64},
                }
            }
            downloads = []

            def _fake_http(url, **kw):
                if url.endswith('manifest.json'):
                    r = MagicMock(status_code=200, headers={})
                    r.json.return_value = manifest_payload
                    return r
                downloads.append(url)
                if url.endswith('anime_mappings.db.xz'):
                    return MagicMock(status_code=200, content=map_xz, headers={'ETag': '"m1"'})
                if url.endswith('anime_metadata.db.xz'):
                    return MagicMock(status_code=200, content=meta_xz, headers={'ETag': '"d1"'})
                return MagicMock(status_code=404, content=b'', headers={})

            sync._LAST_MANIFEST['data'] = None
            with patch.object(sync, '_paths', return_value=fake_paths), \
                 patch.object(sync, '_get_setting', return_value=''), \
                 patch.object(sync, '_set_setting'), \
                 patch.dict(sync._hooks, {'http_get_fn': _fake_http}):
                # First sync downloads both .xz files
                self.assertTrue(sync.update_mappings_db())
                self.assertTrue(sync.update_metadata_db())
                self.assertEqual(len(downloads), 2)

                # Second sync with matching content_sha256 short-circuits with 0 .xz downloads!
                self.assertTrue(sync.update_mappings_db())
                self.assertTrue(sync.update_metadata_db())
                self.assertEqual(len(downloads), 2)

            # Weekly cadence: when anime_metadata.db.last_sync is recent, _maybe_sync_daily_mappings skips metadata
            stamped = []
            meta_calls = []
            with patch.object(sync, '_paths', return_value=fake_paths), \
                 patch.object(sync, '_abort_requested', return_value=False), \
                 patch.object(sync, '_is_standby', return_value=False), \
                 patch.object(sync.xbmc, 'Player', return_value=MagicMock(**{'isPlayingVideo.return_value': False})), \
                 patch.object(sync, '_get_int', return_value=0), \
                 patch.object(sync, '_set_int', side_effect=lambda k, v: stamped.append((k, v))), \
                 patch.object(sync, 'update_mappings_db', return_value=True), \
                 patch.object(sync, 'update_metadata_db', side_effect=lambda: (meta_calls.append(1) or True)):
                self.assertTrue(sync._maybe_sync_daily_mappings())
                self.assertEqual(meta_calls, [])
                self.assertEqual(len(stamped), 1)

                # Once last_sync is > 7 days old, metadata sync runs again
                sync._write_sidecar(f"{fake_paths['metadata_db']}.last_sync", str(int(time.time()) - 8 * 86400))
                self.assertTrue(sync._maybe_sync_daily_mappings())
                self.assertEqual(len(meta_calls), 1)

    def test_hot_update_readiness_wait_outlasts_multi_addon_upgrade_and_sync_logs_info(self):
        """Regression for <device-ip> 18:03: service.kanso waits >30s for plugin upgrade & logs DB sync at info."""
        import hashlib
        import importlib.util
        import inspect
        import lzma
        import tempfile
        from unittest.mock import patch

        spec = importlib.util.spec_from_file_location(
            'service_kanso_entry_test',
            os.path.join(REPO_ROOT, 'service.py'),
        )
        svc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(svc)

        self.assertGreaterEqual(inspect.signature(svc._wait_for_compatible_plugin).parameters['max_wait_s'].default, 120.0)
        self.assertGreaterEqual(inspect.signature(svc.run_service_loop).parameters['max_wait_s'].default, 120.0)

        clock = {'t': 100.0}
        mon = MagicMock()
        mon.abortRequested.return_value = False

        def fake_wait(secs):
            clock['t'] += secs
            return False

        mon.waitForAbort.side_effect = fake_wait

        # Plugin becomes registered at t=145s (45s after service start, past old 30s timeout)
        import sys
        try:
            with patch.object(svc.time, 'monotonic', side_effect=lambda: clock['t']), \
                 patch.object(svc, '_locate_kanso_plugin_path', side_effect=lambda require_registered=False: '/fake/plugin' if clock['t'] >= 145.0 else None), \
                 patch.object(svc, '_plugin_supports_service_addon', return_value=True):
                found = svc._wait_for_compatible_plugin(mon)
        finally:
            while '/fake/plugin' in sys.path:
                sys.path.remove('/fake/plugin')
        self.assertEqual(found, '/fake/plugin')
        self.assertGreaterEqual(clock['t'], 145.0)

        # Verify DB sync milestone logs emit at 'info' level
        with tempfile.TemporaryDirectory() as td:
            src_map = os.path.join(td, 'src_map.db')
            cm = sqlite3.connect(src_map)
            cm.execute('CREATE TABLE anime (mal_id INTEGER PRIMARY KEY)')
            cm.execute('INSERT INTO anime VALUES (1)')
            cm.commit()
            cm.close()
            with open(src_map, 'rb') as f:
                map_raw = f.read()
            map_xz = lzma.compress(map_raw)
            map_sha = hashlib.sha256(map_raw).hexdigest()

            fake_paths = {
                'data_path': td,
                'mapping_db': os.path.join(td, 'mappings.db'),
                'metadata_db': os.path.join(td, 'anime_metadata.db'),
                'maldub_file': os.path.join(td, 'mal_dub.json'),
            }
            manifest_payload = {'files': {'raw': {'sha256': map_sha, 'content_sha256': 'c' * 64}}}
            logged = []

            def _fake_http(url, **kw):
                if url.endswith('manifest.json'):
                    r = MagicMock(status_code=200, headers={})
                    r.json.return_value = manifest_payload
                    return r
                return MagicMock(status_code=200, content=map_xz, headers={'ETag': '"m2"'})

            sync._LAST_MANIFEST['data'] = None
            with patch.object(sync, '_paths', return_value=fake_paths), \
                 patch.object(sync, '_get_setting', return_value=''), \
                 patch.object(sync, '_set_setting'), \
                 patch.dict(sync._hooks, {'http_get_fn': _fake_http, 'log_fn': lambda msg, level='debug': logged.append((level, msg))}):
                self.assertTrue(sync.update_mappings_db())
                self.assertTrue(sync.update_mappings_db())

            info_msgs = [m for lvl, m in logged if lvl == 'info']
            self.assertTrue(any('Mappings updated successfully' in m for m in info_msgs), info_msgs)
            self.assertTrue(any('Mappings already up to date (manifest SHA match)' in m for m in info_msgs), info_msgs)

    def test_low_memory_readonly_sqlite_caps_cache_shrink_and_watchdog_interval(self):
        """C-55/C-59: RO low-memory connections cap cache_size to 2 MiB, shrink_thread_connections works, and 60s watchdog is wired."""
        import importlib.util
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, 'mappings.db')
            c = sqlite3.connect(db_path)
            c.execute('CREATE TABLE anime (mal_id INTEGER PRIMARY KEY)')
            c.execute('INSERT INTO anime VALUES (1)')
            c.commit()
            c.close()

            conn = sqlite_pool.open_sqlite_connection(db_path, is_readonly=True, low_memory=True)
            try:
                cache_sz = conn.execute('PRAGMA cache_size').fetchone()['cache_size']
                mmap_sz = conn.execute('PRAGMA mmap_size').fetchone()['mmap_size']
                self.assertEqual(cache_sz, -2048)
                self.assertEqual(mmap_sz, 0)

                conns = sqlite_pool.get_thread_conns()
                conns[(os.path.abspath(db_path), True)] = (conn, None)
                self.assertEqual(sqlite_pool.shrink_thread_connections(), 1)
            finally:
                sqlite_pool.close_thread_connections(db_path)
            # Empty thread pool returns 0 cleanly
            self.assertEqual(sqlite_pool.shrink_thread_connections(), 0)

        spec = importlib.util.spec_from_file_location('service_kanso_wd_test', os.path.join(REPO_ROOT, 'service.py'))
        svc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(svc)
        self.assertEqual(svc._MEMORY_WATCHDOG_INTERVAL_S, 60.0)




