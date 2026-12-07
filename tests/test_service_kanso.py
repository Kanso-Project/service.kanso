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
        """Regression for 10.13.0.16: 16s DNS timeout inside probe() must not expire dns_gate 2ms after tripping."""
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

