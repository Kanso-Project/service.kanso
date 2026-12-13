# -*- coding: utf-8 -*-
"""Self-contained pre-prune settings migration from plugin.video.kanso to service.kanso.

Invariants:
  - ZERO imports from plugin.video.kanso (runs safely before parent upgrade finishes).
  - Supports both Kodi v2 (<setting id="k">val</setting>) and legacy v1 (<setting id="k" value="val"/>).
  - Idempotent: guarded by `service.migrated_from_plugin_v1` boolean setting in service.kanso.
  - Parses raw XML with ElementTree because Kodi 22 CAddonSettings drops removed IDs from the
    parent add-on's runtime API immediately upon schema update even while the XML tags remain on disk.
"""

import os
import xml.etree.ElementTree as ET

import xbmc
import xbmcaddon
import xbmcvfs

from kanso_service import metrics

SERVICE_ADDON_ID = 'service.kanso'
SUBTITLE_ADDON_ID = 'service.subtitles.kanso'
SCRAPER_ADDON_ID = 'service.scraper.kanso'
PLUGIN_ADDON_ID = 'plugin.video.kanso'
MIGRATION_MARKER_ID = 'service.migrated_from_plugin_v1'
SUBTITLE_MIGRATION_MARKER_ID = 'subtitles.migrated_from_plugin_v1'
SCRAPER_MIGRATION_MARKER_ID = 'scraper.migrated_from_plugin_v1'

# Canonical map of all 30 non-action value settings owned by service.kanso:
# setting_id -> (kodi_type, canonical_default_str)
SERVICE_SETTING_SPECS = {
    # Category 1: Cache & Database
    'general.kodi.cache': ('boolean', 'true'),
    'cache.scrapers.ttl': ('integer', '8'),
    'cache.torrents.ttl': ('integer', '24'),
    'cache.metadata.ttl': ('integer', '24'),
    'cache.calendar.ttl': ('integer', '24'),
    'db.sqlite.cache_size_mb': ('integer', '16'),
    'db.sqlite.mmap_size_mb': ('integer', '32'),
    'db.sqlite.synchronous': ('string', '1'),
    'db.sqlite.temp_store_ram': ('boolean', 'true'),
    # Category 2: Service, Storage & Maintenance
    'general.memory_watermark_mb': ('integer', '900'),
    'general.standby_throttling': ('boolean', 'true'),
    'download.location': ('path', ''),
    'dub.etag': ('string', ''),
    'mappings.etag': ('string', ''),
    'mappings.last_modified': ('string', ''),
    'update.time.1': ('integer', '0'),
    'update.time.7': ('integer', '0'),
    'update.time.30': ('integer', '0'),
    'clean.memory': ('boolean', 'false'),
    'service.migrated_from_plugin_v1': ('boolean', 'false'),
    # Category 3: Solvers, Network & Debug
    'fs_enable': ('boolean', 'false'),
    'fs_url': ('string', 'http://localhost:8191/v1'),
    'fs_timeout': ('integer', '60'),
    'ms_enable': ('boolean', 'false'),
    'ms_url': ('string', 'http://localhost:4000/'),
    'ipv6.status': ('string', 'Enabled'),
    'http2.status': ('string', 'Enabled'),
    'webpdb.enabled': ('boolean', 'false'),
    'webpdb.port': ('integer', '5566'),
    'webpdb.mode': ('integer', '0'),
}

# Canonical map of all 24 non-action value settings owned by service.subtitles.kanso:
# setting_id -> (kodi_type, canonical_default_str)
SUBTITLE_SETTING_SPECS = {
    # Category 1: SubtitleService
    'subtitles.enabled': ('boolean', 'true'),
    'subtitles.auto_search': ('boolean', 'true'),
    'subtitles.auto_download': ('boolean', 'true'),
    'subtitles.prefer_sdh': ('boolean', 'false'),
    'subtitles.prefer_forced': ('boolean', 'false'),
    'subtitles.strip_sdh_tags': ('boolean', 'false'),
    'subtitles.auto_calibrate_chapters': ('boolean', 'false'),
    'subtitles.use_chardet': ('boolean', 'true'),
    'subtitles.timeout': ('integer', '15'),
    'subtitles.results_limit': ('integer', '20'),
    'subtitles.migrated_from_plugin_v1': ('boolean', 'false'),
    # Category 2: SubtitleProviders
    'subtitles.provider.opensubtitles': ('boolean', 'true'),
    'subtitles.opensubtitles.username': ('string', ''),
    'subtitles.opensubtitles.password': ('string', ''),
    'subtitles.provider.subdl': ('boolean', 'true'),
    'subtitles.subdl.apikey': ('string', ''),
    'subtitles.provider.subsource': ('boolean', 'true'),
    'subtitles.subsource.apikey': ('string', ''),
    'subtitles.provider.podnadpisi': ('boolean', 'true'),
    'subtitles.provider.bsplayer': ('boolean', 'true'),
    'subtitles.provider.addic7ed': ('boolean', 'true'),
    'subtitles.provider.jimaku': ('boolean', 'true'),
    'subtitles.jimaku.apikey': ('string', ''),
    'subtitles.provider.animetosho': ('boolean', 'true'),
}

# Canonical map of all 24 non-action value settings owned by service.scraper.kanso:
# setting_id -> (kodi_type, canonical_default_str)
SCRAPER_SETTING_SPECS = {
    # Category 1: Torrent Providers
    'provider.nyaa': ('boolean', 'true'),
    'provider.nyaaalt': ('boolean', 'false'),
    'provider.animetosho': ('boolean', 'true'),
    'provider.animetoshoalt': ('boolean', 'false'),
    'animetosho.paging': ('integer', '1'),
    'provider.nekobt': ('boolean', 'false'),
    'provider.seadex': ('boolean', 'true'),
    'provider.tsukihime': ('boolean', 'true'),
    'provider.torrentio': ('boolean', 'true'),
    'torrentio.config': (
        'list[string]',
        'yts,eztv,rarbg,1337x,thepiratebay,kickasstorrents,torrentgalaxy,magnetdl,'
        'horriblesubs,nyaasi,tokyotosho,anidex,rutor,rutracker,comando,bludv,'
        'torrent9,mejortorrent,wolfmax4k,cinecalidad',
    ),
    'provider.bitsearch': ('boolean', 'true'),
    'provider.piratebay': ('boolean', 'true'),
    # Category 2: Embed Providers
    'embed.config': (
        'list[string]',
        'ayame,doodstream,filelions,filemoon,hd-1,hd-2,hd-3,iga,kwik,megacloud,'
        'megaf,moonf,mp4upload,mp4u,mycloud,noads,noadsalt,ryu,swish,streamtape,'
        'streamwish,t-cloud,vidcdn,vidhide,vidplay,vidsrc,vidstream,volt,yourupload,zto',
    ),
    'provider.anikoto': ('boolean', 'true'),
    'provider.animepahe': ('boolean', 'false'),
    'provider.animepahealt': ('boolean', 'false'),
    'provider.gogo': ('boolean', 'false'),
    'provider.gogoalt': ('boolean', 'false'),
    'provider.hianime': ('boolean', 'true'),
    'provider.watchnixtoons2': ('boolean', 'true'),
    'embed.umbrella_direct_passthrough': ('boolean', 'false'),
    # Category 3: External API & Internal Marker
    'http.enabled': ('boolean', 'false'),
    'http.host': ('string', '127.0.0.1'),
    'http.port': ('integer', '5124'),
    'debug.enabled': ('boolean', 'false'),
    'scraper.migrated_from_plugin_v1': ('boolean', 'false'),
}


def _log(msg, level=xbmc.LOGINFO):
    try:
        xbmc.log(f'KANSO SERVICE (0): {msg}', level)
    except Exception:
        pass


def _extract_raw_value(elem):
    """Extract raw string value supporting both Kodi v2 text and legacy v1 value attribute."""
    if elem.text is not None and elem.text != '':
        return elem.text
    if 'value' in elem.attrib:
        return elem.attrib.get('value', '')
    return ''


def _write_typed(svc_settings, setting_id, setting_type, raw_val):
    """Coerce raw_val to setting_type and write safely via Kodi Settings API."""
    text = str(raw_val if raw_val is not None else '').strip()
    if setting_type == 'boolean':
        svc_settings.setBool(setting_id, text.lower() == 'true')
        return True
    if setting_type == 'integer':
        try:
            int_val = int(float(text))
        except (ValueError, TypeError):
            return False
        svc_settings.setInt(setting_id, int_val)
        return True
    if setting_type == 'number':
        try:
            num_val = float(text)
        except (ValueError, TypeError):
            return False
        svc_settings.setNumber(setting_id, num_val)
        return True
    if setting_type in ('list[string]', 'list[String]'):
        items = [x.strip() for x in text.split(',') if x.strip()]
        svc_settings.setStringList(setting_id, items)
        return True
    # string / path / folder / file / addon
    svc_settings.setString(setting_id, str(raw_val if raw_val is not None else ''))
    return True


def migrate_service_settings(plugin_settings_xml=None, service_addon=None):
    """Copy non-default moved settings from plugin.video.kanso/settings.xml into service.kanso.

    Returns the number of migrated settings (0 if already migrated, fresh install, or on error).
    """
    addon = None
    svc_settings = None
    try:
        try:
            addon = service_addon if service_addon is not None else xbmcaddon.Addon(SERVICE_ADDON_ID)
            svc_settings = addon.getSettings()
        except Exception as e:
            _log(f'migration: Unable to open {SERVICE_ADDON_ID} settings: {e}', xbmc.LOGWARNING)
            return 0

        try:
            if svc_settings.getBool(MIGRATION_MARKER_ID):
                return 0
        except Exception:
            pass

        if not plugin_settings_xml:
            try:
                profile_dir = xbmcvfs.translatePath(f'special://profile/addon_data/{PLUGIN_ADDON_ID}/')
                plugin_settings_xml = os.path.join(profile_dir, 'settings.xml')
            except Exception as e:
                _log(f'migration: Failed to resolve plugin profile path: {e}', xbmc.LOGWARNING)
                return 0

        if not plugin_settings_xml or not os.path.exists(plugin_settings_xml):
            try:
                svc_settings.setBool(MIGRATION_MARKER_ID, True)
            except Exception:
                pass
            _log('migration: Fresh install (no plugin settings.xml); marked migrated')
            return 0

        try:
            tree = ET.parse(plugin_settings_xml)
            root = tree.getroot()
        except Exception as e:
            _log(f'migration: Failed to parse {plugin_settings_xml}: {e}', xbmc.LOGWARNING)
            return 0

        migrated = 0
        for elem in root.iter('setting'):
            sid = (elem.get('id') or '').strip()
            if not sid or sid == MIGRATION_MARKER_ID or sid not in SERVICE_SETTING_SPECS:
                continue
            if str(elem.get('default') or '').strip().lower() == 'true':
                continue
            raw_val = _extract_raw_value(elem)
            stype, default_val = SERVICE_SETTING_SPECS[sid]
            if raw_val == '' and default_val == '':
                continue
            if stype == 'boolean' and raw_val.strip() == '':
                continue
            if stype in ('integer', 'number') and raw_val.strip() == '':
                continue
            try:
                if _write_typed(svc_settings, sid, stype, raw_val):
                    migrated += 1
            except Exception as e:
                _log(f'migration: Failed migrating {sid}: {e}', xbmc.LOGWARNING)

        try:
            svc_settings.setBool(MIGRATION_MARKER_ID, True)
        except Exception as e:
            _log(f'migration: Failed setting {MIGRATION_MARKER_ID}: {e}', xbmc.LOGWARNING)

        _log(metrics.format_metric_line('service_settings_migrated', count=migrated))
        return migrated
    finally:
        svc_settings = None
        if service_addon is None:
            addon = None


def is_addon_registered(addon_id):
    """Return True if *addon_id* is registered in Kodi's AddonManager (or under stub harnesses).

    Prevents Kodi C++ from logging 'EXCEPTION: Unknown addon id' during simultaneous
    quad-addon upgrades before AddonManager finishes indexing companion add-ons.
    """
    if not addon_id:
        return True
    try:
        if xbmc.getCondVisibility(f'System.HasAddon({addon_id})'):
            return True
        if (
            xbmc.getCondVisibility('System.HasAddon(xbmc.python)')
            or xbmc.getCondVisibility('System.HasAddon(xbmc.addon)')
        ):
            return False
    except Exception:
        pass
    return True


def _subtitle_addon_supports_settings_split(subtitle_addon_path=None, subtitle_addon=None):
    """Verify on disk that service.subtitles.kanso (v1.1.0+) declares subtitles.migrated_from_plugin_v1.

    Prevents Kodi 22 Invalid setting type errors during an in-progress upgrade when v1.0.3 is still on disk.
    """
    sub_path = subtitle_addon_path
    if not sub_path and subtitle_addon is not None:
        try:
            raw_path = subtitle_addon.getAddonInfo('path')
            if raw_path:
                sub_path = xbmcvfs.translatePath(raw_path)
        except Exception:
            sub_path = None
    if not sub_path and is_addon_registered(SUBTITLE_ADDON_ID):
        tmp_addon = None
        try:
            tmp_addon = xbmcaddon.Addon(SUBTITLE_ADDON_ID)
            raw_path = tmp_addon.getAddonInfo('path')
            if raw_path:
                sub_path = xbmcvfs.translatePath(raw_path)
        except Exception:
            sub_path = None
        finally:
            tmp_addon = None
    if not sub_path:
        try:
            sub_path = xbmcvfs.translatePath(f'special://home/addons/{SUBTITLE_ADDON_ID}/')
        except Exception:
            sub_path = None

    if not sub_path:
        return False
    settings_xml = os.path.join(sub_path, 'resources', 'settings.xml')
    if not os.path.isfile(settings_xml):
        return False
    try:
        root = ET.parse(settings_xml).getroot()
        return any((e.get('id') or '').strip() == SUBTITLE_MIGRATION_MARKER_ID for e in root.iter('setting'))
    except Exception:
        return False


def migrate_subtitle_settings(plugin_settings_xml=None, subtitle_addon=None, subtitle_addon_path=None):
    """Copy non-default moved subtitle settings from plugin.video.kanso/settings.xml into service.subtitles.kanso.

    Guardrail 1: Checks on disk that service.subtitles.kanso/resources/settings.xml declares
    `subtitles.migrated_from_plugin_v1` (v1.1.0+) BEFORE touching its CAddonSettings API. If v1.0.3
    is still on disk or the add-on is absent, returns 0 without setting the marker so clean_settings.py
    continues protecting SUBTITLE_SETTING_IDS until migration succeeds.
    """
    if subtitle_addon is None and not is_addon_registered(SUBTITLE_ADDON_ID):
        _log(f'migration: {SUBTITLE_ADDON_ID} not yet registered in AddonManager; deferring migration', xbmc.LOGINFO)
        return 0
    addon = None
    sub_settings = None
    try:
        try:
            addon = subtitle_addon if subtitle_addon is not None else xbmcaddon.Addon(SUBTITLE_ADDON_ID)
        except Exception as e:
            _log(f'migration: Unable to open {SUBTITLE_ADDON_ID}: {e}', xbmc.LOGWARNING)
            return 0

        if not _subtitle_addon_supports_settings_split(subtitle_addon_path=subtitle_addon_path, subtitle_addon=addon):
            _log(
                f'migration: {SUBTITLE_ADDON_ID} v1.1.0+ schema not ready on disk; deferring subtitle settings migration',
                xbmc.LOGWARNING,
            )
            return 0

        try:
            sub_settings = addon.getSettings()
        except Exception as e:
            _log(f'migration: Unable to open {SUBTITLE_ADDON_ID} settings: {e}', xbmc.LOGWARNING)
            return 0

        try:
            if sub_settings.getBool(SUBTITLE_MIGRATION_MARKER_ID):
                return 0
        except Exception:
            pass

        if not plugin_settings_xml:
            try:
                profile_dir = xbmcvfs.translatePath(f'special://profile/addon_data/{PLUGIN_ADDON_ID}/')
                plugin_settings_xml = os.path.join(profile_dir, 'settings.xml')
            except Exception as e:
                _log(f'migration: Failed to resolve plugin profile path for subtitle migration: {e}', xbmc.LOGWARNING)
                return 0

        if not plugin_settings_xml or not os.path.exists(plugin_settings_xml):
            try:
                sub_settings.setBool(SUBTITLE_MIGRATION_MARKER_ID, True)
            except Exception:
                pass
            _log('migration: Fresh install (no plugin settings.xml); marked subtitle settings migrated')
            return 0

        try:
            tree = ET.parse(plugin_settings_xml)
            root = tree.getroot()
        except Exception as e:
            _log(f'migration: Failed to parse {plugin_settings_xml} for subtitle migration: {e}', xbmc.LOGWARNING)
            return 0

        migrated = 0
        for elem in root.iter('setting'):
            sid = (elem.get('id') or '').strip()
            if not sid or sid == SUBTITLE_MIGRATION_MARKER_ID or sid not in SUBTITLE_SETTING_SPECS:
                continue
            if str(elem.get('default') or '').strip().lower() == 'true':
                continue
            raw_val = _extract_raw_value(elem)
            stype, default_val = SUBTITLE_SETTING_SPECS[sid]
            if raw_val == '' and default_val == '':
                continue
            if stype == 'boolean' and raw_val.strip() == '':
                continue
            if stype in ('integer', 'number') and raw_val.strip() == '':
                continue
            try:
                if _write_typed(sub_settings, sid, stype, raw_val):
                    migrated += 1
            except Exception as e:
                _log(f'migration: Failed migrating subtitle setting {sid}: {e}', xbmc.LOGWARNING)

        try:
            sub_settings.setBool(SUBTITLE_MIGRATION_MARKER_ID, True)
        except Exception as e:
            _log(f'migration: Failed setting {SUBTITLE_MIGRATION_MARKER_ID}: {e}', xbmc.LOGWARNING)

        _log(metrics.format_metric_line('subtitle_settings_migrated', count=migrated))
        return migrated
    finally:
        sub_settings = None
        if subtitle_addon is None:
            addon = None


def _scraper_addon_supports_settings_split(scraper_addon_path=None, scraper_addon=None):
    """Verify on disk that service.scraper.kanso declares scraper.migrated_from_plugin_v1."""
    scr_path = scraper_addon_path
    if not scr_path and scraper_addon is not None:
        try:
            raw_path = scraper_addon.getAddonInfo('path')
            if raw_path:
                scr_path = xbmcvfs.translatePath(raw_path)
        except Exception:
            scr_path = None
    if not scr_path and is_addon_registered(SCRAPER_ADDON_ID):
        tmp_addon = None
        try:
            tmp_addon = xbmcaddon.Addon(SCRAPER_ADDON_ID)
            raw_path = tmp_addon.getAddonInfo('path')
            if raw_path:
                scr_path = xbmcvfs.translatePath(raw_path)
        except Exception:
            scr_path = None
        finally:
            tmp_addon = None
    if not scr_path:
        try:
            scr_path = xbmcvfs.translatePath(f'special://home/addons/{SCRAPER_ADDON_ID}/')
        except Exception:
            scr_path = None
    if not scr_path:
        return False
    settings_xml = os.path.join(scr_path, 'resources', 'settings.xml')
    if not os.path.isfile(settings_xml):
        return False
    try:
        root = ET.parse(settings_xml).getroot()
        return any((e.get('id') or '').strip() == SCRAPER_MIGRATION_MARKER_ID for e in root.iter('setting'))
    except Exception:
        return False


def migrate_scraper_settings(plugin_settings_xml=None, scraper_addon=None, scraper_addon_path=None):
    """Copy non-default moved provider settings from plugin.video.kanso/settings.xml into service.scraper.kanso."""
    if scraper_addon is None and not is_addon_registered(SCRAPER_ADDON_ID):
        _log(f'migration: {SCRAPER_ADDON_ID} not yet registered in AddonManager; deferring migration', xbmc.LOGINFO)
        return 0
    addon = None
    scr_settings = None
    try:
        try:
            addon = scraper_addon if scraper_addon is not None else xbmcaddon.Addon(SCRAPER_ADDON_ID)
        except Exception as e:
            _log(f'migration: Unable to open {SCRAPER_ADDON_ID}: {e}', xbmc.LOGWARNING)
            return 0

        if not _scraper_addon_supports_settings_split(scraper_addon_path=scraper_addon_path, scraper_addon=addon):
            _log(f'migration: {SCRAPER_ADDON_ID} schema not ready on disk; deferring scraper migration', xbmc.LOGWARNING)
            return 0

        try:
            scr_settings = addon.getSettings()
        except Exception as e:
            _log(f'migration: Unable to open {SCRAPER_ADDON_ID} settings: {e}', xbmc.LOGWARNING)
            return 0

        try:
            if scr_settings.getBool(SCRAPER_MIGRATION_MARKER_ID):
                return 0
        except Exception:
            pass

        if not plugin_settings_xml:
            try:
                profile_dir = xbmcvfs.translatePath(f'special://profile/addon_data/{PLUGIN_ADDON_ID}/')
                plugin_settings_xml = os.path.join(profile_dir, 'settings.xml')
            except Exception as e:
                _log(f'migration: Failed to resolve plugin profile path for scraper migration: {e}', xbmc.LOGWARNING)
                return 0

        if not plugin_settings_xml or not os.path.exists(plugin_settings_xml):
            try:
                scr_settings.setBool(SCRAPER_MIGRATION_MARKER_ID, True)
            except Exception:
                pass
            _log('migration: Fresh install (no plugin settings.xml); marked scraper settings migrated')
            return 0

        try:
            tree = ET.parse(plugin_settings_xml)
            root = tree.getroot()
        except Exception as e:
            _log(f'migration: Failed to parse {plugin_settings_xml} for scraper migration: {e}', xbmc.LOGWARNING)
            return 0

        migrated = 0
        for elem in root.iter('setting'):
            sid = (elem.get('id') or '').strip()
            if not sid or sid == SCRAPER_MIGRATION_MARKER_ID or sid not in SCRAPER_SETTING_SPECS:
                continue
            if str(elem.get('default') or '').strip().lower() == 'true':
                continue
            raw_val = _extract_raw_value(elem)
            stype, default_val = SCRAPER_SETTING_SPECS[sid]
            if raw_val == '' and default_val == '':
                continue
            if stype in ('boolean', 'integer', 'number') and raw_val.strip() == '':
                continue
            try:
                if _write_typed(scr_settings, sid, stype, raw_val):
                    migrated += 1
            except Exception as e:
                _log(f'migration: Failed migrating scraper setting {sid}: {e}', xbmc.LOGWARNING)

        try:
            scr_settings.setBool(SCRAPER_MIGRATION_MARKER_ID, True)
        except Exception as e:
            _log(f'migration: Failed setting {SCRAPER_MIGRATION_MARKER_ID}: {e}', xbmc.LOGWARNING)

        _log(metrics.format_metric_line('scraper_settings_migrated', count=migrated))
        return migrated
    finally:
        scr_settings = None
        if scraper_addon is None:
            addon = None
