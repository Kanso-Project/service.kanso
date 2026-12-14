# -*- coding: utf-8 -*-
"""
    Kanso Shared Service Leaf #10 - Offline Mappings, Correlated Metadata & Dub Index Sync
    ZERO imports from plugin.video.kanso (resources.*) and ZERO 3rd-party packages.

    Operates cleanly in standalone daemon mode via kanso_service.{http_client, safe_json,
    settings_proxy, sqlite_pool, vfs} + xbmcvfs.translatePath(), while accepting optional
    host hooks via configure_hooks() when loaded alongside plugin.video.kanso.
"""

import gzip
import hashlib
import lzma
import os
import shutil
import threading
import time
import urllib.error
import urllib.request
import zlib

import xbmc
import xbmcvfs

from kanso_service import http_client, safe_json, settings_proxy, sqlite_pool, vfs

MAPPINGS_XZ_URL = 'https://github.com/Kanso-Project/database.anime.kanso/releases/download/latest/anime_mappings.db.xz'
MAPPINGS_MANIFEST_URL = 'https://github.com/Kanso-Project/database.anime.kanso/releases/download/latest/manifest.json'
MAPPINGS_FALLBACK_URL = 'https://github.com/Kanso-Project/database.anime.kanso/releases/download/latest/anime_mappings.db'
METADATA_XZ_URL = 'https://github.com/Kanso-Project/database.anime.kanso/releases/download/latest/anime_metadata.db.xz'

_MAPPINGS_SYNC_LOCK = threading.Lock()
_STANDALONE_SETTINGS = None
_STANDBY_POWER_STATES = frozenset({
    'standby', 'suspend', 'sleep', 'off', 'dpms', 'in_standby',
    'in_transition_to_standby', 'transition_to_standby',
})
_ACTIVE_POWER_STATES = frozenset({'on', 'active', 'in_transition_to_on', 'transition_to_on'})
_CEC_INT_POWER_MAP = {0: 'on', 1: 'standby', 2: 'in_transition_to_on', 3: 'in_transition_to_standby'}


def _default_log(msg, level='debug'):
    lvl_map = {
        'info': xbmc.LOGINFO,
        'warning': xbmc.LOGWARNING,
        'error': xbmc.LOGERROR,
        'debug': xbmc.LOGDEBUG,
    }
    try:
        xbmc.log(f'KANSO SYNC (0): {msg}', lvl_map.get(level, xbmc.LOGDEBUG))
    except Exception:
        pass


def _default_data_path():
    try:
        return xbmcvfs.translatePath('special://profile/addon_data/plugin.video.kanso/')
    except Exception:
        return ''


def _default_settings():
    global _STANDALONE_SETTINGS
    if _STANDALONE_SETTINGS is None:
        _STANDALONE_SETTINGS = settings_proxy.SettingsRouter(state_host=None)
    return _STANDALONE_SETTINGS


def cleanup_proxies():
    """Release any standalone SettingsRouter SWIG proxies created before/without host hooks."""
    global _STANDALONE_SETTINGS
    router = _STANDALONE_SETTINGS
    _STANDALONE_SETTINGS = None
    if router is not None:
        try:
            router.cleanup()
        except Exception:
            pass


def _default_is_standby():
    if not _default_settings().getBool('general.standby_throttling', True):
        return False
    getter = getattr(xbmc, 'getDevicePowerStatus', None)
    if callable(getter):
        try:
            status = getter()
            if isinstance(status, int) and not isinstance(status, bool):
                mapped = _CEC_INT_POWER_MAP.get(status, 'unknown')
                if mapped in _STANDBY_POWER_STATES:
                    return True
                if mapped in _ACTIVE_POWER_STATES:
                    return False
            elif isinstance(status, str):
                norm = status.strip().lower()
                if norm in _STANDBY_POWER_STATES:
                    return True
                if norm in _ACTIVE_POWER_STATES:
                    return False
        except Exception:
            pass
    try:
        return bool(xbmc.getCondVisibility('System.DPMSActive | System.ScreenSaverActive'))
    except Exception:
        return False


def _default_abort_requested():
    try:
        return bool(xbmc.Monitor().abortRequested())
    except Exception:
        return False


_hooks = {
    'settings_host': None,
    'get_paths_fn': None,
    'is_standby_fn': None,
    'abort_requested_fn': None,
    'http_get_fn': None,
    'log_fn': None,
    'close_db_fn': None,
}


def configure_hooks(
    *,
    settings_host=None,
    get_paths_fn=None,
    is_standby_fn=None,
    abort_requested_fn=None,
    http_get_fn=None,
    log_fn=None,
    close_db_fn=None,
):
    """Register optional plugin host hooks so sync.py remains a zero-plugin-import leaf."""
    if settings_host is not None:
        _hooks['settings_host'] = settings_host
    if get_paths_fn is not None:
        _hooks['get_paths_fn'] = get_paths_fn
    if is_standby_fn is not None:
        _hooks['is_standby_fn'] = is_standby_fn
    if abort_requested_fn is not None:
        _hooks['abort_requested_fn'] = abort_requested_fn
    if http_get_fn is not None:
        _hooks['http_get_fn'] = http_get_fn
    if log_fn is not None:
        _hooks['log_fn'] = log_fn
    if close_db_fn is not None:
        _hooks['close_db_fn'] = close_db_fn


def _log(msg, level='debug'):
    fn = _hooks.get('log_fn')
    if callable(fn):
        return fn(msg, level)
    host = _hooks.get('settings_host')
    if host is not None and callable(getattr(host, 'log', None)):
        return host.log(msg, level)
    return _default_log(msg, level)


def _paths():
    fn = _hooks.get('get_paths_fn')
    if callable(fn):
        return fn()
    host = _hooks.get('settings_host')
    if host is not None:
        data_path = getattr(host, 'dataPath', None) or _default_data_path()
        return {
            'data_path': data_path,
            'mapping_db': getattr(host, 'mappingDB', None) or os.path.join(data_path, 'mappings.db'),
            'metadata_db': getattr(host, 'metadataDB', None) or os.path.join(data_path, 'anime_metadata.db'),
            'maldub_file': getattr(host, 'maldubFile', None) or os.path.join(data_path, 'mal_dub.json'),
        }
    data_path = _default_data_path()
    return {
        'data_path': data_path,
        'mapping_db': os.path.join(data_path, 'mappings.db'),
        'metadata_db': os.path.join(data_path, 'anime_metadata.db'),
        'maldub_file': os.path.join(data_path, 'mal_dub.json'),
    }


def _http_get(url, **kwargs):
    fn = _hooks.get('http_get_fn')
    if callable(fn):
        return fn(url, **kwargs)
    return http_client.get(url, **kwargs)


def _get_setting(key):
    host = _hooks.get('settings_host')
    if host is not None and callable(getattr(host, 'getSetting', None)):
        return host.getSetting(key)
    return _default_settings().getSetting(key)


def _set_setting(key, value):
    host = _hooks.get('settings_host')
    if host is not None and callable(getattr(host, 'setSetting', None)):
        return host.setSetting(key, value)
    return _default_settings().setSetting(key, value)


def _get_int(key, default=0):
    host = _hooks.get('settings_host')
    if host is not None and callable(getattr(host, 'getInt', None)):
        return host.getInt(key, default)
    return _default_settings().getInt(key, default)


def _set_int(key, value):
    host = _hooks.get('settings_host')
    if host is not None and callable(getattr(host, 'setInt', None)):
        return host.setInt(key, value)
    return _default_settings().setInt(key, value)


def _is_standby():
    fn = _hooks.get('is_standby_fn')
    if callable(fn):
        return bool(fn())
    host = _hooks.get('settings_host')
    if host is not None and callable(getattr(host, 'is_device_in_standby', None)):
        return bool(host.is_device_in_standby())
    return _default_is_standby()


def _abort_requested():
    fn = _hooks.get('abort_requested_fn')
    if callable(fn):
        return bool(fn())
    host = _hooks.get('settings_host')
    if host is not None and callable(getattr(host, 'abort_requested', None)):
        return bool(host.abort_requested())
    return _default_abort_requested()


def _atomic_write_bytes(path, data):
    host = _hooks.get('settings_host')
    if host is not None and callable(getattr(host, 'atomic_write_bytes', None)):
        return host.atomic_write_bytes(path, data)
    return vfs.atomic_write_bytes(path, data)


def _atomic_write_json(path, data):
    host = _hooks.get('settings_host')
    if host is not None and callable(getattr(host, 'atomic_write_json', None)):
        return host.atomic_write_json(path, data)
    return vfs.atomic_write_json(path, data)


def _close_db(path):
    fn = _hooks.get('close_db_fn')
    if callable(fn):
        return fn(path)
    return sqlite_pool.close_all_connections(path=path, log_fn=_log)


def _decompress_mappings_payload(raw_bytes, url=''):
    """Decompress .xz or .gz mappings payload if compressed, or return raw SQLite bytes."""
    if not raw_bytes:
        return b''
    if raw_bytes.startswith(b'\xfd7zXZ\x00') or str(url).lower().endswith('.xz'):
        return lzma.decompress(raw_bytes)
    if raw_bytes.startswith(b'\x1f\x8b') or str(url).lower().endswith('.gz'):
        return gzip.decompress(raw_bytes)
    return raw_bytes


def _decompress_chunks_to_file(chunk_iter, dest_tmp_path, url=''):
    """Stream compressed (.xz/.gz) or raw chunks directly to disk while computing SHA-256."""
    os.makedirs(os.path.dirname(dest_tmp_path), exist_ok=True)
    hasher = hashlib.sha256()
    total_written = 0
    header_bytes = bytearray()
    mode = None
    decomp = None

    with open(dest_tmp_path, 'wb') as tf:
        for chunk in chunk_iter:
            if not chunk:
                continue
            if mode is None:
                url_l = str(url or '').lower()
                if chunk.startswith(b'\xfd7zXZ\x00') or url_l.endswith('.xz'):
                    mode = 'xz'
                    decomp = lzma.LZMADecompressor()
                elif chunk.startswith(b'\x1f\x8b') or url_l.endswith('.gz'):
                    mode = 'gz'
                    decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
                else:
                    mode = 'raw'
            if mode == 'raw':
                out = chunk
            else:
                out = decomp.decompress(chunk)
            if out:
                if len(header_bytes) < 16:
                    header_bytes.extend(out[:16 - len(header_bytes)])
                hasher.update(out)
                tf.write(out)
                total_written += len(out)

        if mode == 'gz' and decomp is not None:
            tail = decomp.flush()
            if tail:
                if len(header_bytes) < 16:
                    header_bytes.extend(tail[:16 - len(header_bytes)])
                hasher.update(tail)
                tf.write(tail)
                total_written += len(tail)
        elif mode == 'xz' and decomp is not None and not decomp.eof:
            raise lzma.LZMAError("Truncated .xz stream (EOF not reached)")

        try:
            tf.flush()
            os.fsync(tf.fileno())
        except OSError:
            pass

    return hasher.hexdigest().lower(), total_written, bytes(header_bytes)


def _iter_bytes_chunks(raw_bytes, chunk_size=65536):
    mv = memoryview(raw_bytes)
    for offset in range(0, len(mv), chunk_size):
        yield bytes(mv[offset:offset + chunk_size])


def _download_payload_to_file(url, tmp_path, headers=None, timeout=30):
    """Fetch *url* and stream-decompress into *tmp_path*.

    Returns ``(status_code, resp_headers, sha256_hex, bytes_written, first16)``.
    Uses direct chunked urllib streaming in standalone daemon mode (keeping peak RAM ~8 MB on
    1 GB Android TV boxes) and chunked decompression over `_http_get` when a host hook is active.
    """
    req_headers = dict(headers or {})
    if _hooks.get('http_get_fn') is None:
        safe_url = http_client._validate_url_scheme(url)
        if http_client.is_connectivity_gate_tripped():
            return 0, {}, '', 0, b''
        req_headers.setdefault('User-Agent', http_client._get_cached_useragent(mobile=False))
        req = urllib.request.Request(safe_url, headers=req_headers)
        verify = True
        try:
            verify = bool(http_client._hooks['verify_ssl_fn']())
        except Exception:
            verify = True
        ssl_fn = http_client._hooks.get('ssl_context_fn') or http_client._get_ssl_context
        ctx = ssl_fn(verify=verify)
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx))
        try:
            resp = opener.open(req, timeout=float(timeout))
        except urllib.error.HTTPError as exc:
            code = getattr(exc, 'code', 0) or 0
            hdrs = dict(exc.headers.items()) if getattr(exc, 'headers', None) else {}
            try:
                exc.close()
            except Exception:
                pass
            return code, hdrs, '', 0, b''
        try:
            code = getattr(resp, 'status', None) or getattr(resp, 'code', 200)
            hdrs = dict(resp.headers.items()) if getattr(resp, 'headers', None) else {}
            if code != 200:
                return code, hdrs, '', 0, b''

            def _stream_chunks():
                while True:
                    block = resp.read(65536)
                    if not block:
                        break
                    yield block

            sha_hex, written, first16 = _decompress_chunks_to_file(_stream_chunks(), tmp_path, url=url)
            return code, hdrs, sha_hex, written, first16
        finally:
            try:
                resp.close()
            except Exception:
                pass

    response = _http_get(url, headers=req_headers, timeout=timeout)
    if not response:
        return 0, {}, '', 0, b''
    hdrs = dict(response.headers) if hasattr(response, 'headers') and response.headers else {}
    code = getattr(response, 'status_code', 0) or 0
    if code == 304:
        return 304, hdrs, '', 0, b''
    if code == 200 and response.content:
        sha_hex, written, first16 = _decompress_chunks_to_file(
            _iter_bytes_chunks(response.content), tmp_path, url=url
        )
        return 200, hdrs, sha_hex, written, first16
    return code, hdrs, '', 0, b''


def _header_ci(headers, key):
    if not headers:
        return ''
    kl = key.lower()
    for hk, hv in headers.items():
        if str(hk).lower() == kl:
            return str(hv or '')
    return ''


_LAST_MANIFEST = {'url': '', 'data': None}


def _read_sidecar(path):
    try:
        if path and os.path.exists(path):
            with open(path, 'r', encoding='utf-8') as fh:
                return fh.read().strip()
    except OSError:
        pass
    return ''


def _write_sidecar(path, value):
    try:
        if path:
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write(str(value or '').strip())
    except OSError:
        pass


def _fetch_mappings_manifest_doc():
    """Fetch database.anime.kanso manifest.json fresh and retain parsed doc for same-call field lookup."""
    url = MAPPINGS_MANIFEST_URL
    _LAST_MANIFEST['url'] = url
    _LAST_MANIFEST['data'] = None
    try:
        resp = _http_get(url, timeout=6)
        if resp and resp.status_code == 200:
            data = safe_json.safe_json(resp, default={})
            if isinstance(data, dict) and data:
                _LAST_MANIFEST['data'] = data
                return data
    except Exception:
        pass
    return {}


def _fetch_mappings_manifest_sha256(file_key='raw'):
    """Fetch expected raw SHA-256 checksum from database.anime.kanso manifest.json if reachable."""
    try:
        data = _fetch_mappings_manifest_doc()
        raw_sha = ((data.get('files') or {}).get(file_key) or {}).get('sha256')
        if raw_sha and len(str(raw_sha).strip()) == 64:
            return str(raw_sha).strip().lower()
    except Exception:
        pass
    return None


def _get_cached_manifest_content_sha256(file_key='raw'):
    """Return logical content_sha256 from the manifest.json just fetched in the current call."""
    try:
        if _LAST_MANIFEST.get('url') != MAPPINGS_MANIFEST_URL:
            return None
        data = _LAST_MANIFEST.get('data') or {}
        csha = ((data.get('files') or {}).get(file_key) or {}).get('content_sha256')
        if csha and len(str(csha).strip()) == 64:
            return str(csha).strip().lower()
    except Exception:
        pass
    return None


def update_metadata_db(url=None, expected_sha256=None):
    """Download, verify SHA-256 + PRAGMA quick_check, and atomically swap anime_metadata.db with .bak rollback."""
    target_url = url or METADATA_XZ_URL
    paths = _paths()
    dest_path = paths['metadata_db']
    bak_path = f"{dest_path}.bak"
    tmp_path = f"{dest_path}.candidate.tmp"
    etag_path = f"{dest_path}.etag"
    sha_path = f"{dest_path}.sha256"
    csha_path = f"{dest_path}.content_sha256"
    last_sync_path = f"{dest_path}.last_sync"
    using_default = (url is None)
    manifest_sha = expected_sha256 if not using_default else _fetch_mappings_manifest_sha256('metadata_raw')
    manifest_csha = _get_cached_manifest_content_sha256('metadata_raw') if using_default else None

    # Local manifest SHA / logical content_sha256 short-circuit (0 bytes downloaded, 0 flash writes)
    if using_default and os.path.exists(dest_path):
        local_sha = _read_sidecar(sha_path).lower()
        local_csha = _read_sidecar(csha_path).lower()
        if (manifest_csha and local_csha and local_csha == manifest_csha) or (
            manifest_sha and local_sha and local_sha == manifest_sha
        ):
            _write_sidecar(last_sync_path, str(int(time.time())))
            _log("### Metadata DB already up to date (manifest SHA match)", 'info')
            return True

    try:
        headers = {}
        if os.path.exists(dest_path) and os.path.exists(etag_path):
            saved_etag = _read_sidecar(etag_path)
            if saved_etag:
                headers['If-None-Match'] = saved_etag
        status_code, resp_headers, actual_sha, written, _first16 = _download_payload_to_file(
            target_url, tmp_path, headers=headers, timeout=45
        )
        if status_code == 304:
            if manifest_sha:
                _write_sidecar(sha_path, manifest_sha)
            if manifest_csha:
                _write_sidecar(csha_path, manifest_csha)
            _write_sidecar(last_sync_path, str(int(time.time())))
            _log("### Metadata DB unchanged (304 Not Modified)", 'info')
            return True
        if status_code == 200 and written > 0:
            if manifest_sha and actual_sha != str(manifest_sha).strip().lower():
                _log(f"### Metadata DB SHA-256 mismatch: expected {manifest_sha}, got {actual_sha}", 'error')
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
                return False
            ok_check, reason = sqlite_pool.verify_sqlite_integrity(tmp_path, required_tables=('anime_metadata',))
            if not ok_check:
                _log(f"### Candidate anime_metadata.db failed quick_check ({reason})", 'warning')
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
                if (not os.path.exists(dest_path) or not sqlite_pool.verify_sqlite_integrity(dest_path, required_tables=('anime_metadata',))[0]) and os.path.exists(bak_path):
                    shutil.copy2(bak_path, dest_path)
                return False
            if os.path.exists(dest_path) and sqlite_pool.verify_sqlite_integrity(dest_path, required_tables=('anime_metadata',))[0]:
                try:
                    shutil.copy2(dest_path, bak_path)
                except OSError:
                    pass
            _close_db(dest_path)
            os.replace(tmp_path, dest_path)
            _close_db(dest_path)
            new_etag = _header_ci(resp_headers, 'ETag')
            if new_etag:
                _write_sidecar(etag_path, new_etag)
            _write_sidecar(sha_path, actual_sha)
            if manifest_csha:
                _write_sidecar(csha_path, manifest_csha)
            _write_sidecar(last_sync_path, str(int(time.time())))
            _log(f"### Metadata DB updated successfully ({written // 1024} KB)", 'info')
            return True
    except Exception as e:
        _log(f"### Failed to update Metadata DB: {e}", 'warning')
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
    return False


def update_mappings_db(url=None, expected_sha256=None):
    """Download, verify SHA-256 + PRAGMA quick_check, and atomically swap mappings.db with .bak rollback."""
    _log("### Updating Mappings")
    using_default = (url is None)
    target_url = url or MAPPINGS_XZ_URL
    paths = _paths()
    dest_path = os.path.join(paths['data_path'], 'mappings.db')
    bak_path = f"{dest_path}.bak"
    tmp_path = f"{dest_path}.candidate.tmp"
    sha_path = f"{dest_path}.sha256"
    csha_path = f"{dest_path}.content_sha256"
    headers = {}
    saved_etag = _get_setting('mappings.etag')
    saved_mtime = _get_setting('mappings.last_modified')
    if os.path.exists(dest_path):
        if saved_etag:
            headers['If-None-Match'] = saved_etag
        if saved_mtime:
            headers['If-Modified-Since'] = saved_mtime

    manifest_sha = expected_sha256
    if using_default and manifest_sha is None:
        manifest_sha = _fetch_mappings_manifest_sha256()
    manifest_csha = _get_cached_manifest_content_sha256('raw') if (using_default and expected_sha256 is None) else None

    # Local manifest SHA / logical content_sha256 short-circuit (0 bytes downloaded, 0 flash writes)
    if using_default and os.path.exists(dest_path):
        local_sha = _read_sidecar(sha_path).lower()
        local_csha = _read_sidecar(csha_path).lower()
        if (manifest_csha and local_csha and local_csha == manifest_csha) or (
            manifest_sha and local_sha and local_sha == manifest_sha
        ):
            _log("### Mappings already up to date (manifest SHA match)", 'info')
            return True

    candidate_urls = [target_url]
    if using_default and MAPPINGS_FALLBACK_URL not in candidate_urls:
        candidate_urls.append(MAPPINGS_FALLBACK_URL)

    for idx, fetch_url in enumerate(candidate_urls):
        try:
            status_code, resp_headers, actual_sha, written, first16 = _download_payload_to_file(
                fetch_url, tmp_path, headers=headers, timeout=30
            )
            if status_code == 304:
                if manifest_sha:
                    _write_sidecar(sha_path, manifest_sha)
                if manifest_csha:
                    _write_sidecar(csha_path, manifest_csha)
                _log("### Mappings unchanged (304 Not Modified)", 'info')
                return True
            if status_code == 200 and written > 0:
                sha_header = (
                    (manifest_sha if using_default else expected_sha256)
                    or _header_ci(resp_headers, 'X-Checksum-Sha256')
                    or None
                )
                if sha_header and actual_sha != str(sha_header).strip().lower():
                    _log(f"### Mappings SHA-256 mismatch: expected {sha_header}, got {actual_sha}", 'error')
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
                    return False

                if first16.startswith(b'SQLite format 3\x00') or os.path.exists(dest_path):
                    ok_check, reason = sqlite_pool.verify_sqlite_integrity(tmp_path, required_tables=('anime',))
                    if not ok_check:
                        _log(f"### Candidate mappings.db failed quick_check ({reason}); keeping existing DB", 'warning')
                        try:
                            os.remove(tmp_path)
                        except OSError:
                            pass
                        if (not os.path.exists(dest_path) or not sqlite_pool.verify_sqlite_integrity(dest_path, required_tables=('anime',))[0]) and os.path.exists(bak_path):
                            shutil.copy2(bak_path, dest_path)
                        return False

                if os.path.exists(dest_path) and sqlite_pool.verify_sqlite_integrity(dest_path, required_tables=('anime',))[0]:
                    try:
                        shutil.copy2(dest_path, bak_path)
                    except OSError:
                        pass

                _close_db(dest_path)
                atomic_ok = False
                try:
                    os.replace(tmp_path, dest_path)
                    atomic_ok = os.path.exists(dest_path)
                except OSError:
                    try:
                        with open(tmp_path, 'rb') as rf:
                            atomic_ok = _atomic_write_bytes(dest_path, rf.read())
                    except OSError:
                        atomic_ok = False
                    try:
                        if os.path.exists(tmp_path):
                            os.remove(tmp_path)
                    except OSError:
                        pass

                if atomic_ok:
                    _close_db(dest_path)
                    new_etag = _header_ci(resp_headers, 'ETag')
                    new_mtime = _header_ci(resp_headers, 'Last-Modified')
                    if new_etag:
                        _set_setting('mappings.etag', new_etag)
                    if new_mtime:
                        _set_setting('mappings.last_modified', new_mtime)
                    _write_sidecar(sha_path, actual_sha)
                    if manifest_csha:
                        _write_sidecar(csha_path, manifest_csha)
                    _log(f"### Mappings updated successfully ({written // 1024} KB)", 'info')
                    return True
                _log("### Failed to save mappings atomically")
                if os.path.exists(bak_path) and not os.path.exists(dest_path):
                    shutil.copy2(bak_path, dest_path)
                return False
            _log(f"### Failed to update mappings from {fetch_url}: HTTP {status_code or 'unknown'}")
        except Exception as e:
            _log(f"### Failed to update mappings from {fetch_url}: {e}")
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
        if idx + 1 < len(candidate_urls):
            headers.pop('If-None-Match', None)
            headers.pop('If-Modified-Since', None)
    return False


def _maybe_sync_daily_mappings(interval_s=86_400, metadata_interval_s=7 * 86_400):
    """Run daily mappings.db sync and weekly anime_metadata.db sync (immediate on fresh install) while idle."""
    if _abort_requested() or _is_standby():
        return False
    try:
        if xbmc.Player().isPlayingVideo():
            return False
    except Exception:
        pass
    now_ts = time.time()
    last_sync = _get_int('update.time.30')
    if last_sync and now_ts <= last_sync + interval_s:
        return False
    if not _MAPPINGS_SYNC_LOCK.acquire(blocking=False):
        return False
    try:
        ok_map = update_mappings_db()
        meta_path = _paths().get('metadata_db', '')
        meta_due = True
        if meta_path and os.path.exists(meta_path):
            raw_last_meta = _read_sidecar(f"{meta_path}.last_sync")
            try:
                last_meta_ts = int(raw_last_meta) if raw_last_meta else 0
            except ValueError:
                last_meta_ts = 0
            if last_meta_ts and now_ts <= last_meta_ts + metadata_interval_s:
                meta_due = False
        ok_meta = update_metadata_db() if meta_due else True
        if ok_map and ok_meta:
            _set_int('update.time.30', int(now_ts))
        return bool(ok_map or (meta_due and ok_meta))
    finally:
        _MAPPINGS_SYNC_LOCK.release()


def _mappings_has_dub_data():
    """Return True if local read-only mappings.db already contains mal_dub_id rows."""
    conn = None
    try:
        mapping_path = _paths()['mapping_db']
        if not mapping_path or not os.path.exists(mapping_path):
            return False
        conn = sqlite_pool.open_sqlite_connection(mapping_path, is_readonly=True, log_fn=_log)
        cur = conn.cursor()
        row = cur.execute('SELECT 1 FROM anime WHERE mal_dub_id IS NOT NULL LIMIT 1').fetchone()
        return bool(row)
    except Exception:
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def update_dub_json(force=False):
    """Fetch fallback dubInfo.json if mappings.db does not already supply mal_dub_id."""
    if not force and _mappings_has_dub_data():
        _log("### Dub index served by mappings.db; skipping redundant dubInfo.json fetch")
        return
    _log("### Updating Dub json")
    url = 'https://raw.githubusercontent.com/MAL-Dubs/MAL-Dubs/main/data/dubInfo.json'
    maldub_file = _paths()['maldub_file']
    headers = {}
    saved_etag = _get_setting('dub.etag')
    if os.path.exists(maldub_file) and saved_etag:
        headers['If-None-Match'] = saved_etag

    try:
        response = _http_get(url, headers=headers, timeout=20)
        if response and response.status_code == 304:
            _log("### Dubs unchanged (304 Not Modified)")
            return
        if response and response.status_code == 200:
            data = response.json()
            if isinstance(data, dict) and "dubbed" in data:
                mal_dub_list = data["dubbed"]
                mal_dub = {str(item): {'dub': True} for item in mal_dub_list}
                if _atomic_write_json(maldub_file, mal_dub):
                    new_etag = response.headers.get('Etag') or response.headers.get('ETag', '')
                    if new_etag:
                        _set_setting('dub.etag', new_etag)
                    _log("### Dubs updated successfully")
                else:
                    _log("### Failed to save Dubs atomically")
            else:
                _log("### Failed to parse Dubs payload")
        else:
            _log(f"### Failed to update Dubs: HTTP {getattr(response, 'status_code', 'unknown')}")
    except Exception as e:
        _log(f"### Failed to update Dubs: {e}")
