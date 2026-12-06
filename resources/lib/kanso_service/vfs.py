# -*- coding: utf-8 -*-
"""
    Kanso Shared Service Leaf #7 - Atomic VFS Writes & SWIG Artwork Sanitization
    ZERO imports from plugin.video.kanso (resources.*) and ZERO 3rd-party packages.
"""

import json
import os
import threading

import xbmc
import xbmcvfs


def _log(msg, level=xbmc.LOGERROR):
    try:
        xbmc.log(f'KANSO (0): {msg}', level)
    except Exception:
        pass


def clean_art_dict(art):
    """Sanitize an artwork dictionary to guarantee string keys and string values
    required by Kodi's C++ SWIG contracts (ListItem.setArt).
    Unwraps single-item lists/tuples to their first string element and drops non-strings.
    """
    if not isinstance(art, dict):
        return {}
    clean = {}
    for k, v in art.items():
        if not k or v is None:
            continue
        key_str = str(k)
        val = None
        if isinstance(v, str):
            val = v.strip()
        elif isinstance(v, (list, tuple)) and v:
            first = v[0]
            if isinstance(first, str):
                val = first.strip()
        if val:
            if val.startswith(('http://', 'https://')) and ' ' in val:
                val = val.replace(' ', '%20')
            clean[key_str] = val
    return clean


def atomic_write_json(file_path: str, data, indent: int = 2) -> bool:
    """Atomically write JSON data to file_path via temporary swap."""
    parent_dir = os.path.dirname(os.path.abspath(file_path))
    if not os.path.exists(parent_dir):
        os.makedirs(parent_dir, exist_ok=True)
    tmp_path = f"{file_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, file_path)
        return True
    except Exception as e:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError as rm_err:
                _log(f"Failed to remove tmp file {tmp_path}: {rm_err}", xbmc.LOGDEBUG)
        _log(f"atomic_write_json failed for {file_path}: {e}", xbmc.LOGERROR)
        return False


def atomic_write_text(file_path: str, content: str, encoding: str = 'utf-8', vfs_path=None) -> bool:
    """Atomically write text content to file_path via temporary swap and Kodi VFS registration."""
    parent_dir = os.path.dirname(os.path.abspath(file_path))
    if not os.path.exists(parent_dir):
        os.makedirs(parent_dir, exist_ok=True)
    suffix = f".{os.getpid()}.{threading.get_ident()}.tmp"
    tmp_path = f"{file_path}{suffix}"
    try:
        with open(tmp_path, 'w', encoding=encoding) as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        renamed_via_vfs = False
        try:
            # Prefer xbmcvfs.rename() so Kodi C++ CFile::Rename() calls
            # g_directoryCache.ClearFile(tmp) + g_directoryCache.AddFile(dest).
            # When targeting special://temp/ (explicitly or by translated path),
            # rename via the special:// URI so COverrideFile::Rename() updates
            # BOTH the special:// and translated OS g_directoryCache keys.
            effective_vfs_path = vfs_path
            if not effective_vfs_path and hasattr(xbmcvfs, 'translatePath'):
                try:
                    temp_root = xbmcvfs.translatePath('special://temp/')
                    if temp_root and os.path.normpath(parent_dir) == os.path.normpath(temp_root):
                        effective_vfs_path = f"special://temp/{os.path.basename(file_path)}"
                except Exception:
                    pass
            if hasattr(xbmcvfs, 'rename'):
                if effective_vfs_path:
                    vfs_tmp = f"{effective_vfs_path}{suffix}"
                    if xbmcvfs.rename(vfs_tmp, effective_vfs_path):
                        if os.path.exists(file_path) and not os.path.exists(tmp_path):
                            renamed_via_vfs = True
                if not renamed_via_vfs and xbmcvfs.rename(tmp_path, file_path):
                    if os.path.exists(file_path) and not os.path.exists(tmp_path):
                        renamed_via_vfs = True
        except Exception:
            renamed_via_vfs = False
        if not renamed_via_vfs:
            os.replace(tmp_path, file_path)
        return True
    except Exception as e:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError as rm_err:
                _log(f"Failed to remove tmp file {tmp_path}: {rm_err}", xbmc.LOGDEBUG)
        _log(f"atomic_write_text failed for {file_path}: {e}", xbmc.LOGERROR)
        return False


def atomic_write_bytes(file_path: str, content: bytes) -> bool:
    """Atomically write binary content to file_path via temporary swap."""
    parent_dir = os.path.dirname(os.path.abspath(file_path))
    if not os.path.exists(parent_dir):
        os.makedirs(parent_dir, exist_ok=True)
    tmp_path = f"{file_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp_path, 'wb') as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, file_path)
        return True
    except Exception as e:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError as rm_err:
                _log(f"Failed to remove tmp file {tmp_path}: {rm_err}", xbmc.LOGDEBUG)
        _log(f"atomic_write_bytes failed for {file_path}: {e}", xbmc.LOGERROR)
        return False
