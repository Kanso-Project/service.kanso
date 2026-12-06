"""Offline hermetic Kodi mocks for service.kanso tests."""

import os
import socket
import sys
import types
from unittest.mock import MagicMock

_SERVICE_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
_LIB_ROOT = os.path.join(_SERVICE_ROOT, 'resources', 'lib')
if _LIB_ROOT not in sys.path:
    sys.path.insert(0, _LIB_ROOT)


def _blocked_connect(*args, **kwargs):
    raise OSError("Network access blocked in hermetic offline tests")


socket.socket.connect = _blocked_connect  # type: ignore[method-assign]

for mod_name in ('xbmc', 'xbmcaddon', 'xbmcgui', 'xbmcvfs', 'xbmcplugin'):
    if mod_name not in sys.modules:
        sys.modules[mod_name] = types.ModuleType(mod_name)

xbmc = sys.modules['xbmc']
xbmc.LOGINFO = 1
xbmc.LOGWARNING = 3
xbmc.LOGERROR = 4
xbmc.LOGDEBUG = 0
xbmc.LOGNONE = 7
xbmc.PLAYLIST_VIDEO = 1
xbmc.PLAYLIST_MUSIC = 0
xbmc.log = MagicMock()
xbmc.getCondVisibility = MagicMock(return_value=True)
xbmc.Monitor = MagicMock
xbmc.Player = MagicMock
xbmc.PlayList = MagicMock

xbmcaddon = sys.modules['xbmcaddon']
xbmcaddon.Addon = MagicMock

xbmcgui = sys.modules['xbmcgui']
xbmcgui.Window = MagicMock
xbmcgui.Dialog = MagicMock
xbmcgui.DialogProgress = MagicMock
xbmcgui.DialogProgressBG = MagicMock
xbmcgui.getCurrentWindowId = MagicMock(return_value=10000)

xbmcvfs = sys.modules['xbmcvfs']
xbmcvfs.translatePath = lambda p: p
xbmcvfs.exists = os.path.exists
xbmcvfs.mkdirs = lambda p: os.makedirs(p, exist_ok=True)
