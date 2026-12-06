# -*- coding: utf-8 -*-
"""
    Kanso Shared Service Leaf #8 - Kodi SWIG Proxies & 3-Way Settings Router
    ZERO imports from plugin.video.kanso (resources.*) and ZERO 3rd-party packages.

    Provides session-cached SWIG proxies (_SettingsProxy, _AddonProxy, _WindowProxy,
    _PlayListProxy, _ProgressDialogProxy, _MonitorProxy) and the 3-way cached settings
    router across plugin.video.kanso, service.kanso, and
    service.subtitles.kanso with cross-addon epoch/mtime invalidation.
"""

import json
import os
import time

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from kanso_service import migration, safe_json

# Explicit service/subtitle-native keys (merged with migration.*_SPECS so future
# native keys never silently drop out of 3-way routing even if unmigrated).
SERVICE_NATIVE_SETTING_IDS = frozenset({
    migration.MIGRATION_MARKER_ID,
})
SUBTITLE_NATIVE_SETTING_IDS = frozenset({
    migration.SUBTITLE_MIGRATION_MARKER_ID,
})
SCRAPER_NATIVE_SETTING_IDS = frozenset({
    migration.SCRAPER_MIGRATION_MARKER_ID,
})

SERVICE_SETTING_IDS = frozenset(migration.SERVICE_SETTING_SPECS) | SERVICE_NATIVE_SETTING_IDS
SUBTITLE_SETTING_IDS = frozenset(migration.SUBTITLE_SETTING_SPECS) | SUBTITLE_NATIVE_SETTING_IDS
SCRAPER_SETTING_IDS = frozenset(migration.SCRAPER_SETTING_SPECS) | SCRAPER_NATIVE_SETTING_IDS

_UNSET_STAT = object()
_SERVICE_SETTINGS_EPOCH_PROP = 'kanso.service_settings_epoch'
_SUBTITLE_SETTINGS_EPOCH_PROP = 'kanso.subtitle_settings_epoch'
_SCRAPER_SETTINGS_EPOCH_PROP = 'kanso.scraper_settings_epoch'
_CACHE_PREFIXES = ('s_', 'gs_', 'b_', 'i_', 'n_', 'sl_', 'bl_', 'il_', 'nl_')


class _SettingsProxy:
    """Session-cached proxy for xbmcaddon.Settings avoiding persistent SWIG wrapper leaks."""

    def __init__(self, addon_id=None):
        self._addon_id = addon_id
        self._addon = None
        self._cached = None
        self._unavailable_warned = False

    def _get_addon(self):
        if self._addon is None:
            try:
                if self._addon_id and not migration.is_addon_registered(self._addon_id):
                    raise RuntimeError(f'Companion add-on {self._addon_id} not registered in AddonManager')
                self._addon = xbmcaddon.Addon(self._addon_id) if self._addon_id else xbmcaddon.Addon()
            except Exception as e:
                if self._addon_id and not self._unavailable_warned:
                    self._unavailable_warned = True
                    try:
                        xbmc.log(
                            f'KANSO (0): Companion add-on {self._addon_id} unavailable ({e}); falling back to defaults',
                            xbmc.LOGWARNING,
                        )
                    except Exception:
                        pass
                raise
        return self._addon

    def _get_settings(self):
        if self._cached is None:
            self._cached = self._get_addon().getSettings()
        return self._cached

    def cleanup(self):
        self._cached = None
        self._addon = None
        self._unavailable_warned = False

    def getBool(self, key, default=False):
        try:
            return self._get_settings().getBool(key)
        except Exception:
            return default

    def getInt(self, key, default=0):
        try:
            return self._get_settings().getInt(key)
        except Exception:
            return default

    def getNumber(self, key, default=0.0):
        try:
            return self._get_settings().getNumber(key)
        except Exception:
            return default

    def getString(self, key, default=''):
        try:
            return self._get_settings().getString(key)
        except Exception:
            return default

    def getBoolList(self, key, default=None):
        if default is None:
            default = []
        try:
            return self._get_settings().getBoolList(key)
        except Exception:
            return default

    def getIntList(self, key, default=None):
        if default is None:
            default = []
        try:
            return self._get_settings().getIntList(key)
        except Exception:
            return default

    def getStringList(self, key, default=None):
        if default is None:
            default = []
        try:
            return self._get_settings().getStringList(key)
        except Exception:
            return default

    def getNumberList(self, key, default=None):
        if default is None:
            default = []
        try:
            return self._get_settings().getNumberList(key)
        except Exception:
            return default

    def setBool(self, key, value):
        try:
            return self._get_settings().setBool(key, bool(value))
        except Exception:
            return False

    def setInt(self, key, value):
        try:
            return self._get_settings().setInt(key, int(value))
        except Exception:
            return False

    def setNumber(self, key, value):
        try:
            return self._get_settings().setNumber(key, float(value))
        except Exception:
            return False

    def setString(self, key, value):
        try:
            return self._get_settings().setString(key, str(value))
        except Exception:
            return False

    def setStringList(self, key, value):
        try:
            return self._get_settings().setStringList(key, value)
        except Exception:
            return False

    def setBoolList(self, key, value):
        try:
            return self._get_settings().setBoolList(key, value)
        except Exception:
            return False

    def setIntList(self, key, value):
        try:
            return self._get_settings().setIntList(key, value)
        except Exception:
            return False

    def setNumberList(self, key, value):
        try:
            return self._get_settings().setNumberList(key, value)
        except Exception:
            return False


class _AddonProxy:
    """Lightweight session-cached proxy for xbmcaddon.Addon avoiding persistent SWIG wrapper leaks."""

    def __init__(self, addon_id=None):
        self._addon_id = addon_id
        self._cached = None

    def _get_addon(self):
        if self._cached is None:
            if self._addon_id:
                if not migration.is_addon_registered(self._addon_id):
                    raise RuntimeError(f'Companion add-on {self._addon_id} not registered in AddonManager')
                self._cached = xbmcaddon.Addon(self._addon_id)
            else:
                self._cached = xbmcaddon.Addon()
        return self._cached

    def cleanup(self):
        self._cached = None

    def getAddonInfo(self, info_id):
        return self._get_addon().getAddonInfo(info_id)

    def getLocalizedString(self, string_id):
        return self._get_addon().getLocalizedString(string_id)

    def getSetting(self, setting_id):
        try:
            return self._get_addon().getSetting(setting_id)
        except Exception:
            return ''

    def setSetting(self, setting_id, value):
        try:
            return self._get_addon().setSetting(str(setting_id or ''), str(value if value is not None else ''))
        except Exception:
            return None

    def getSettings(self):
        return _SettingsProxy(self._addon_id)

    def openSettings(self):
        return self._get_addon().openSettings()


class _WindowProxy:
    """Lightweight session-cached proxy for xbmcgui.Window avoiding persistent SWIG wrapper leaks."""

    def __init__(self, window_id=10000):
        self._window_id = window_id
        self._cached = None

    def _get_win(self):
        if self._cached is None:
            self._cached = xbmcgui.Window(self._window_id)
        return self._cached

    def cleanup(self):
        self._cached = None

    def getProperty(self, key):
        return self._get_win().getProperty(key)

    def setProperty(self, key, value):
        val_str = str(value if value is not None else '')
        encoded_len = len(val_str.encode('utf-8'))
        if encoded_len > 65536:
            try:
                xbmc.log(
                    f"KANSO (0): Window property '{key}' exceeds 64KB ceiling ({encoded_len} bytes), rejecting write",
                    xbmc.LOGWARNING,
                )
            except Exception:
                pass
            return
        self._get_win().setProperty(key, val_str)

    def clearProperty(self, key):
        self._get_win().clearProperty(key)

    def clearProperties(self):
        self._get_win().clearProperties()


class _PlayListProxy:
    """Lightweight session-cached proxy for xbmc.PlayList avoiding persistent SWIG wrapper leaks."""

    def __init__(self, playlist_type=xbmc.PLAYLIST_VIDEO):
        self._type = playlist_type
        self._cached = None

    def _get_pl(self):
        if self._cached is None:
            self._cached = xbmc.PlayList(self._type)
        return self._cached

    def cleanup(self):
        self._cached = None

    def clear(self):
        self._get_pl().clear()

    def add(self, url, listitem=None, index=-1):
        pl = self._get_pl()
        if listitem is not None:
            pl.add(url=url, listitem=listitem, index=index)
        else:
            pl.add(url=url, index=index)

    def size(self):
        return self._get_pl().size()

    def getposition(self):
        return self._get_pl().getposition()

    def __getitem__(self, index):
        return self._get_pl()[index]

    def __len__(self):
        return self._get_pl().size()


class _ProgressDialogProxy:
    """Lightweight on-demand proxy for xbmcgui.DialogProgress avoiding persistent SWIG wrapper leaks."""

    def __init__(self):
        self._dialog = None

    def _ensure_dialog(self):
        if self._dialog is None:
            self._dialog = xbmcgui.DialogProgress()
        return self._dialog

    def create(self, heading, *args):
        self._ensure_dialog()
        try:
            return self._dialog.create(heading, *args)
        except TypeError:
            msg = "\n".join(str(a) for a in args if a)
            return self._dialog.create(heading, msg)

    def update(self, percent, *args):
        if self._dialog is not None:
            try:
                return self._dialog.update(percent, *args)
            except TypeError:
                msg = "\n".join(str(a) for a in args if a)
                return self._dialog.update(percent, msg)

    def iscanceled(self):
        if self._dialog is not None:
            return self._dialog.iscanceled()
        return False

    def close(self):
        if self._dialog is not None:
            try:
                self._dialog.close()
            except Exception:
                pass
            self._dialog = None

    def cleanup(self):
        self.close()


class _MonitorProxy:
    """Lightweight session-cached proxy for xbmc.Monitor avoiding repeated SWIG instantiation."""

    def __init__(self):
        self._cached = None

    def _get_monitor(self):
        if self._cached is None:
            self._cached = xbmc.Monitor()
        return self._cached

    def abortRequested(self):
        return self._get_monitor().abortRequested()

    def waitForAbort(self, timeout=1.0):
        return self._get_monitor().waitForAbort(timeout)

    def cleanup(self):
        self._cached = None


def release_proxies(proxies):
    """Release an iterable of Kodi SWIG proxy wrappers cleanly without raising."""
    for proxy in proxies:
        try:
            proxy.cleanup()
        except Exception:
            pass


class SettingsRouter:
    """3-way cached settings router across plugin, service, and subtitle companion add-ons.

    When *state_host* is supplied (e.g. ``resources.lib.ui.control``), all mutable
    caches, epoch/stat trackers, proxy references, and cross-method calls resolve
    dynamically through *state_host* so existing test patches on ``control.*``
    remain 100% transparent. When *state_host* is ``None``, operates standalone
    (e.g. inside ``service.kanso`` or ``service.subtitles.kanso``).
    """

    def __init__(
        self,
        state_host=None,
        addon_id=migration.PLUGIN_ADDON_ID,
        service_addon_id=migration.SERVICE_ADDON_ID,
        subtitle_addon_id=migration.SUBTITLE_ADDON_ID,
        scraper_addon_id=migration.SCRAPER_ADDON_ID,
    ):
        self._state_host = state_host
        self.ADDON_ID = addon_id
        self.SERVICE_ADDON_ID = service_addon_id
        self.SUBTITLE_ADDON_ID = subtitle_addon_id
        self.SCRAPER_ADDON_ID = scraper_addon_id
        self.SERVICE_SETTING_IDS = SERVICE_SETTING_IDS
        self.SUBTITLE_SETTING_IDS = SUBTITLE_SETTING_IDS
        self.SCRAPER_SETTING_IDS = SCRAPER_SETTING_IDS
        self.homeWindow = _WindowProxy(10000)
        self.settings = _SettingsProxy(addon_id)
        self.service_settings = _SettingsProxy(service_addon_id)
        self.subtitle_settings = _SettingsProxy(subtitle_addon_id)
        self.scraper_settings = _SettingsProxy(scraper_addon_id)
        self.xbmcvfs = xbmcvfs
        self._settings_cache = {}
        self._artwork_cache = {}
        self._last_service_settings_epoch = ''
        self._last_subtitle_settings_epoch = ''
        self._last_subtitle_settings_stat = _UNSET_STAT
        self._last_subtitle_stat_check_ts = 0.0
        self._last_scraper_settings_epoch = ''
        self._last_scraper_settings_stat = _UNSET_STAT
        self._last_scraper_stat_check_ts = 0.0

    def _host_get(self, name):
        host = self._state_host
        if host is not None and hasattr(host, name):
            return getattr(host, name)
        return getattr(self, name)

    def _host_set(self, name, value):
        host = self._state_host
        if host is not None and hasattr(host, name):
            setattr(host, name, value)
        else:
            setattr(self, name, value)

    def _host_call(self, name, *args, **kwargs):
        host = self._state_host
        if host is not None:
            fn = getattr(host, name, None)
            if callable(fn):
                return fn(*args, **kwargs)
        return getattr(self, name)(*args, **kwargs)

    def _settings_target(self, key):
        if key in self._host_get('SERVICE_SETTING_IDS'):
            return self._host_get('service_settings'), self._host_get('SERVICE_ADDON_ID')
        if key in self._host_get('SUBTITLE_SETTING_IDS'):
            return self._host_get('subtitle_settings'), self._host_get('SUBTITLE_ADDON_ID')
        if key in self._host_get('SCRAPER_SETTING_IDS'):
            return self._host_get('scraper_settings'), self._host_get('SCRAPER_ADDON_ID')
        return self._host_get('settings'), self._host_get('ADDON_ID')

    def bump_service_settings_epoch(self):
        """Increment shared Window(10000) epoch so plugin & service immediately observe cross-addon writes."""
        hw = self._host_get('homeWindow')
        try:
            cur = hw.getProperty(_SERVICE_SETTINGS_EPOCH_PROP) or '0'
            next_epoch = str(int(cur) + 1)
        except (ValueError, TypeError):
            next_epoch = '1'
        self._host_set('_last_service_settings_epoch', next_epoch)
        try:
            hw.setProperty(_SERVICE_SETTINGS_EPOCH_PROP, next_epoch)
        except Exception:
            pass
        return next_epoch

    def _sync_service_settings_epoch(self):
        """Evict cached SERVICE_SETTING_IDS entries if another invoker/addon bumped kanso.service_settings_epoch."""
        hw = self._host_get('homeWindow')
        try:
            cur = hw.getProperty(_SERVICE_SETTINGS_EPOCH_PROP) or ''
        except Exception:
            cur = ''
        if cur and cur != self._host_get('_last_service_settings_epoch'):
            self._host_set('_last_service_settings_epoch', cur)
            cache = self._host_get('_settings_cache')
            for sid in self._host_get('SERVICE_SETTING_IDS'):
                for prefix in _CACHE_PREFIXES:
                    cache.pop(f'{prefix}{sid}', None)
            self._host_get('service_settings').cleanup()

    def _stat_subtitle_settings_file(self):
        """Return (st_mtime_ns, st_size) for service.subtitles.kanso/settings.xml, or None."""
        try:
            vfs = self._host_get('xbmcvfs')
            sub_aid = self._host_get('SUBTITLE_ADDON_ID')
            sub_profile = vfs.translatePath(f'special://profile/addon_data/{sub_aid}/')
            if not sub_profile:
                return None
            st = os.stat(os.path.join(sub_profile, 'settings.xml'))
            return (st.st_mtime_ns, st.st_size)
        except (OSError, Exception):
            return None

    def _evict_subtitle_settings_cache(self):
        cache = self._host_get('_settings_cache')
        for sid in self._host_get('SUBTITLE_SETTING_IDS'):
            for prefix in _CACHE_PREFIXES:
                cache.pop(f'{prefix}{sid}', None)
        self._host_get('subtitle_settings').cleanup()

    def bump_subtitle_settings_epoch(self):
        """Increment shared Window(10000) epoch so plugin, daemon & subtitle service observe writes immediately."""
        hw = self._host_get('homeWindow')
        try:
            cur = hw.getProperty(_SUBTITLE_SETTINGS_EPOCH_PROP) or '0'
            next_epoch = str(int(cur) + 1)
        except (ValueError, TypeError):
            next_epoch = '1'
        self._host_set('_last_subtitle_settings_epoch', next_epoch)
        self._host_set('_last_subtitle_settings_stat', self._host_call('_stat_subtitle_settings_file'))
        try:
            hw.setProperty(_SUBTITLE_SETTINGS_EPOCH_PROP, next_epoch)
        except Exception:
            pass
        return next_epoch

    def _sync_subtitle_settings_epoch(self, force_stat=False):
        """Evict cached SUBTITLE_SETTING_IDS if epoch changed or subtitle settings.xml mtime/size changed."""
        evicted = False
        hw = self._host_get('homeWindow')
        try:
            cur = hw.getProperty(_SUBTITLE_SETTINGS_EPOCH_PROP) or ''
        except Exception:
            cur = ''
        if cur and cur != self._host_get('_last_subtitle_settings_epoch'):
            self._host_set('_last_subtitle_settings_epoch', cur)
            self._host_call('_evict_subtitle_settings_cache')
            evicted = True

        now = time.monotonic()
        last_ts = self._host_get('_last_subtitle_stat_check_ts')
        if force_stat or (now - last_ts) >= 0.5:
            self._host_set('_last_subtitle_stat_check_ts', now)
            cur_stat = self._host_call('_stat_subtitle_settings_file')
            prev_stat = self._host_get('_last_subtitle_settings_stat')
            if prev_stat is _UNSET_STAT:
                self._host_set('_last_subtitle_settings_stat', cur_stat)
            elif cur_stat != prev_stat:
                self._host_set('_last_subtitle_settings_stat', cur_stat)
                if not evicted:
                    self._host_call('_evict_subtitle_settings_cache')

    def _stat_scraper_settings_file(self):
        """Return (st_mtime_ns, st_size) for service.scraper.kanso/settings.xml, or None."""
        try:
            vfs = self._host_get('xbmcvfs')
            scr_aid = self._host_get('SCRAPER_ADDON_ID')
            scr_profile = vfs.translatePath(f'special://profile/addon_data/{scr_aid}/')
            if not scr_profile:
                return None
            st = os.stat(os.path.join(scr_profile, 'settings.xml'))
            return (st.st_mtime_ns, st.st_size)
        except (OSError, Exception):
            return None

    def _evict_scraper_settings_cache(self):
        cache = self._host_get('_settings_cache')
        for sid in self._host_get('SCRAPER_SETTING_IDS'):
            for prefix in _CACHE_PREFIXES:
                cache.pop(f'{prefix}{sid}', None)
        self._host_get('scraper_settings').cleanup()

    def bump_scraper_settings_epoch(self):
        """Increment shared Window(10000) epoch so plugin & scraper service observe writes immediately."""
        hw = self._host_get('homeWindow')
        try:
            cur = hw.getProperty(_SCRAPER_SETTINGS_EPOCH_PROP) or '0'
            next_epoch = str(int(cur) + 1)
        except (ValueError, TypeError):
            next_epoch = '1'
        self._host_set('_last_scraper_settings_epoch', next_epoch)
        self._host_set('_last_scraper_settings_stat', self._host_call('_stat_scraper_settings_file'))
        try:
            hw.setProperty(_SCRAPER_SETTINGS_EPOCH_PROP, next_epoch)
        except Exception:
            pass
        return next_epoch

    def _sync_scraper_settings_epoch(self, force_stat=False):
        """Evict cached SCRAPER_SETTING_IDS if epoch changed or scraper settings.xml mtime/size changed."""
        evicted = False
        hw = self._host_get('homeWindow')
        try:
            cur = hw.getProperty(_SCRAPER_SETTINGS_EPOCH_PROP) or ''
        except Exception:
            cur = ''
        if cur and cur != self._host_get('_last_scraper_settings_epoch'):
            self._host_set('_last_scraper_settings_epoch', cur)
            self._host_call('_evict_scraper_settings_cache')
            evicted = True

        now = time.monotonic()
        last_ts = self._host_get('_last_scraper_stat_check_ts')
        if force_stat or (now - last_ts) >= 0.5:
            self._host_set('_last_scraper_stat_check_ts', now)
            cur_stat = self._host_call('_stat_scraper_settings_file')
            prev_stat = self._host_get('_last_scraper_settings_stat')
            if prev_stat is _UNSET_STAT:
                self._host_set('_last_scraper_settings_stat', cur_stat)
            elif cur_stat != prev_stat:
                self._host_set('_last_scraper_settings_stat', cur_stat)
                if not evicted:
                    self._host_call('_evict_scraper_settings_cache')

    def _sync_companion_epoch_for_key(self, key):
        if key in self._host_get('SERVICE_SETTING_IDS'):
            self._host_call('_sync_service_settings_epoch')
        elif key in self._host_get('SUBTITLE_SETTING_IDS'):
            self._host_call('_sync_subtitle_settings_epoch')
        elif key in self._host_get('SCRAPER_SETTING_IDS'):
            self._host_call('_sync_scraper_settings_epoch')

    def _bump_companion_epoch_for_addon(self, aid):
        if aid == self._host_get('SERVICE_ADDON_ID'):
            self._host_call('bump_service_settings_epoch')
        elif aid == self._host_get('SUBTITLE_ADDON_ID'):
            self._host_call('bump_subtitle_settings_epoch')
        elif aid == self._host_get('SCRAPER_ADDON_ID'):
            self._host_call('bump_scraper_settings_epoch')

    def getSetting(self, key):
        """Get setting as string - checks in-memory cache, then Kodi API, then window property fallback"""
        self._host_call('_sync_companion_epoch_for_key', key)
        cache = self._host_get('_settings_cache')
        ck = f's_{key}'
        if ck in cache:
            return cache[ck]
        proxy, aid = self._host_call('_settings_target', key)
        try:
            val = proxy.getString(key)
            cache[ck] = val
            return val
        except Exception:
            pass
        prop = self._host_get('homeWindow').getProperty(f'{aid}_{key}')
        if prop:
            cache[ck] = prop
            return prop
        cache[ck] = ''
        return ''

    def getBool(self, key, default=False):
        """Get setting as boolean - checks in-memory cache, then Kodi API, then window property fallback"""
        self._host_call('_sync_companion_epoch_for_key', key)
        cache = self._host_get('_settings_cache')
        ck = f'b_{key}'
        if ck in cache:
            return cache[ck]
        proxy, aid = self._host_call('_settings_target', key)
        try:
            val = proxy.getBool(key, default)
            cache[ck] = val
            return val
        except Exception:
            pass
        prop = self._host_get('homeWindow').getProperty(f'{aid}_{key}')
        if prop:
            val = (prop == 'true')
            cache[ck] = val
            return val
        cache[ck] = default
        return default

    def getInt(self, key, default=0):
        """Get setting as integer - checks in-memory cache, then Kodi API, then window property fallback"""
        self._host_call('_sync_companion_epoch_for_key', key)
        cache = self._host_get('_settings_cache')
        ck = f'i_{key}'
        if ck in cache:
            return cache[ck]
        proxy, aid = self._host_call('_settings_target', key)
        try:
            val = proxy.getInt(key, default)
            cache[ck] = val
            return val
        except Exception:
            pass
        prop = self._host_get('homeWindow').getProperty(f'{aid}_{key}')
        if prop:
            try:
                val = int(prop)
                cache[ck] = val
                return val
            except ValueError:
                pass
        cache[ck] = default
        return default

    def getStr(self, key):
        """Get setting as string - honors host patches on getSetting."""
        return self._host_call('getSetting', key)

    def getNumber(self, key, default=0.0):
        """Get setting as float/number - checks in-memory cache, then Kodi API, then window property fallback"""
        self._host_call('_sync_companion_epoch_for_key', key)
        cache = self._host_get('_settings_cache')
        ck = f'n_{key}'
        if ck in cache:
            return cache[ck]
        proxy, aid = self._host_call('_settings_target', key)
        try:
            val = proxy.getNumber(key, default)
            cache[ck] = val
            return val
        except Exception:
            pass
        prop = self._host_get('homeWindow').getProperty(f'{aid}_{key}')
        if prop:
            try:
                val = float(prop)
                cache[ck] = val
                return val
            except ValueError:
                pass
        cache[ck] = default
        return default

    def getStringList(self, settingid):
        """Get setting as list of strings - checks in-memory cache, then Kodi API, then window property fallback"""
        self._host_call('_sync_companion_epoch_for_key', settingid)
        cache = self._host_get('_settings_cache')
        ck = f'sl_{settingid}'
        if ck in cache:
            return cache[ck]
        proxy, aid = self._host_call('_settings_target', settingid)
        try:
            val = proxy.getStringList(settingid)
            cache[ck] = val
            return val
        except Exception:
            pass
        prop = self._host_get('homeWindow').getProperty(f'{aid}_{settingid}')
        if prop:
            val = safe_json.loads_json(prop, default=None)
            if isinstance(val, list):
                cache[ck] = val
                return val
        cache[ck] = []
        return []

    def getBoolList(self, settingid):
        """Get setting as list of booleans - checks in-memory cache, then Kodi API, then window property fallback"""
        self._host_call('_sync_companion_epoch_for_key', settingid)
        cache = self._host_get('_settings_cache')
        ck = f'bl_{settingid}'
        if ck in cache:
            return cache[ck]
        proxy, aid = self._host_call('_settings_target', settingid)
        try:
            val = proxy.getBoolList(settingid)
            cache[ck] = val
            return val
        except Exception:
            pass
        prop = self._host_get('homeWindow').getProperty(f'{aid}_{settingid}')
        if prop:
            val = safe_json.loads_json(prop, default=None)
            if isinstance(val, list):
                cache[ck] = val
                return val
        cache[ck] = []
        return []

    def getIntList(self, settingid):
        """Get setting as list of integers - checks in-memory cache, then Kodi API, then window property fallback"""
        self._host_call('_sync_companion_epoch_for_key', settingid)
        cache = self._host_get('_settings_cache')
        ck = f'il_{settingid}'
        if ck in cache:
            return cache[ck]
        proxy, aid = self._host_call('_settings_target', settingid)
        try:
            val = proxy.getIntList(settingid)
            cache[ck] = val
            return val
        except Exception:
            pass
        prop = self._host_get('homeWindow').getProperty(f'{aid}_{settingid}')
        if prop:
            val = safe_json.loads_json(prop, default=None)
            if isinstance(val, list):
                cache[ck] = val
                return val
        cache[ck] = []
        return []

    def getNumberList(self, settingid):
        """Get setting as list of numbers - checks in-memory cache, then Kodi API, then window property fallback"""
        self._host_call('_sync_companion_epoch_for_key', settingid)
        cache = self._host_get('_settings_cache')
        ck = f'nl_{settingid}'
        if ck in cache:
            return cache[ck]
        proxy, aid = self._host_call('_settings_target', settingid)
        try:
            val = proxy.getNumberList(settingid)
            cache[ck] = val
            return val
        except Exception:
            pass
        prop = self._host_get('homeWindow').getProperty(f'{aid}_{settingid}')
        if prop:
            val = safe_json.loads_json(prop, default=None)
            if isinstance(val, list):
                cache[ck] = val
                return val
        cache[ck] = []
        return []

    def _evict_setting(self, settingid):
        """Evict all cached variants of a setting key."""
        cache = self._host_get('_settings_cache')
        for prefix in _CACHE_PREFIXES:
            cache.pop(f'{prefix}{settingid}', None)
        _, aid = self._host_call('_settings_target', settingid)
        self._host_get('homeWindow').clearProperty(f'{aid}_{settingid}')

    def setSetting(self, settingid, value):
        """Set setting as string - kept for backward compatibility"""
        val_str = str(value if value is not None else '')
        sid_str = str(settingid or '')
        proxy, aid = self._host_call('_settings_target', sid_str)
        try:
            proxy.setString(sid_str, val_str)
        except Exception:
            pass
        self._host_call('_evict_setting', sid_str)
        self._host_get('_settings_cache')[f's_{sid_str}'] = val_str
        self._host_get('homeWindow').setProperty(f'{aid}_{sid_str}', val_str)
        self._host_call('_bump_companion_epoch_for_addon', aid)

    def setBool(self, settingid, value):
        """Set setting as boolean"""
        sid_str = str(settingid or '')
        val_bool = bool(value)
        proxy, aid = self._host_call('_settings_target', sid_str)
        try:
            proxy.setBool(sid_str, val_bool)
        except Exception:
            pass
        self._host_call('_evict_setting', sid_str)
        self._host_get('_settings_cache')[f'b_{sid_str}'] = val_bool
        self._host_get('homeWindow').setProperty(f'{aid}_{sid_str}', 'true' if val_bool else 'false')
        self._host_call('_bump_companion_epoch_for_addon', aid)

    def setInt(self, settingid, value):
        """Set setting as integer"""
        sid_str = str(settingid or '')
        try:
            val_int = int(value)
        except (ValueError, TypeError):
            val_int = 0
        proxy, aid = self._host_call('_settings_target', sid_str)
        try:
            proxy.setInt(sid_str, val_int)
        except Exception:
            pass
        self._host_call('_evict_setting', sid_str)
        self._host_get('_settings_cache')[f'i_{sid_str}'] = val_int
        self._host_get('homeWindow').setProperty(f'{aid}_{sid_str}', str(val_int))
        self._host_call('_bump_companion_epoch_for_addon', aid)

    def setStr(self, settingid, value):
        """Set setting as string"""
        sid_str = str(settingid or '')
        val_str = str(value if value is not None else '')
        proxy, aid = self._host_call('_settings_target', sid_str)
        try:
            proxy.setString(sid_str, val_str)
        except Exception:
            pass
        self._host_call('_evict_setting', sid_str)
        self._host_get('_settings_cache')[f's_{sid_str}'] = val_str
        self._host_get('homeWindow').setProperty(f'{aid}_{sid_str}', val_str)
        self._host_call('_bump_companion_epoch_for_addon', aid)

    def setNumber(self, settingid, value):
        """Set setting as float/number"""
        sid_str = str(settingid or '')
        try:
            val_num = float(value)
        except (ValueError, TypeError):
            val_num = 0.0
        proxy, aid = self._host_call('_settings_target', sid_str)
        try:
            proxy.setNumber(sid_str, val_num)
        except Exception:
            pass
        self._host_call('_evict_setting', sid_str)
        self._host_get('_settings_cache')[f'n_{sid_str}'] = val_num
        self._host_get('homeWindow').setProperty(f'{aid}_{sid_str}', str(val_num))
        self._host_call('_bump_companion_epoch_for_addon', aid)

    def setStringList(self, settingid, value):
        """Set setting as list of strings"""
        sid_str = str(settingid or '')
        val_list = [str(x) for x in value] if isinstance(value, (list, tuple)) else []
        proxy, aid = self._host_call('_settings_target', sid_str)
        try:
            proxy.setStringList(sid_str, val_list)
        except Exception:
            pass
        self._host_call('_evict_setting', sid_str)
        self._host_get('_settings_cache')[f'sl_{sid_str}'] = val_list
        try:
            self._host_get('homeWindow').setProperty(f'{aid}_{sid_str}', json.dumps(val_list))
        except Exception:
            pass
        self._host_call('_bump_companion_epoch_for_addon', aid)

    def setBoolList(self, settingid, value):
        """Set setting as list of booleans"""
        sid_str = str(settingid or '')
        val_list = [bool(x) for x in value] if isinstance(value, (list, tuple)) else []
        proxy, aid = self._host_call('_settings_target', sid_str)
        try:
            proxy.setBoolList(sid_str, val_list)
        except Exception:
            pass
        self._host_call('_evict_setting', sid_str)
        self._host_get('_settings_cache')[f'bl_{sid_str}'] = val_list
        try:
            self._host_get('homeWindow').setProperty(f'{aid}_{sid_str}', json.dumps(val_list))
        except Exception:
            pass
        self._host_call('_bump_companion_epoch_for_addon', aid)

    def setIntList(self, settingid, value):
        """Set setting as list of integers"""
        sid_str = str(settingid or '')
        val_list = []
        if isinstance(value, (list, tuple)):
            for x in value:
                try:
                    val_list.append(int(x))
                except (ValueError, TypeError):
                    val_list.append(0)
        proxy, aid = self._host_call('_settings_target', sid_str)
        try:
            proxy.setIntList(sid_str, val_list)
        except Exception:
            pass
        self._host_call('_evict_setting', sid_str)
        self._host_get('_settings_cache')[f'il_{sid_str}'] = val_list
        try:
            self._host_get('homeWindow').setProperty(f'{aid}_{sid_str}', json.dumps(val_list))
        except Exception:
            pass
        self._host_call('_bump_companion_epoch_for_addon', aid)

    def setNumberList(self, settingid, value):
        """Set setting as list of numbers"""
        sid_str = str(settingid or '')
        val_list = []
        if isinstance(value, (list, tuple)):
            for x in value:
                try:
                    val_list.append(float(x))
                except (ValueError, TypeError):
                    val_list.append(0.0)
        proxy, aid = self._host_call('_settings_target', sid_str)
        try:
            proxy.setNumberList(sid_str, val_list)
        except Exception:
            pass
        self._host_call('_evict_setting', sid_str)
        self._host_get('_settings_cache')[f'nl_{sid_str}'] = val_list
        try:
            self._host_get('homeWindow').setProperty(f'{aid}_{sid_str}', json.dumps(val_list))
        except Exception:
            pass
        self._host_call('_bump_companion_epoch_for_addon', aid)

    def clearSettingsCache(self):
        """Clear the in-memory settings and artwork caches and release settings proxies."""
        self._host_get('_settings_cache').clear()
        self._host_get('_artwork_cache').clear()
        self._host_get('settings').cleanup()
        self._host_get('service_settings').cleanup()
        self._host_get('subtitle_settings').cleanup()
        self._host_get('scraper_settings').cleanup()

    def cleanup(self):
        """Release all SWIG proxies owned directly by this router and clear its local caches."""
        self._settings_cache.clear()
        self._artwork_cache.clear()
        release_proxies((
            self.homeWindow,
            self.settings,
            self.service_settings,
            self.subtitle_settings,
            self.scraper_settings,
        ))

    getString = getSetting
    setString = setSetting
