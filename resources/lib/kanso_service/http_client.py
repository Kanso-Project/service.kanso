# -*- coding: utf-8 -*-
"""
    Otaku Shared Service Leaf #9 - Pure-Python HTTP Transport Core
    ZERO imports from plugin.video.kanso (resources.*) and ZERO 3rd-party packages.

    Provides keep-alive opener/session pooling, PROTOCOL_TLS_CLIENT SSL contexts,
    float(timeout) precision, SSRF URL scheme validation, standalone default
    ConnectivityGate, opt-in Retry-After 429 backoff (retry_429=False default),
    requests-compatible Response & Session classes, and hook injection for plugin
    challenge solvers (Cloudflare/DDoS-Guard/FlareSolverr).
"""

import email.utils
import gzip
import http.client
import http.cookiejar
import io
import json
import os
import random
import re
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.response

import xbmc
import xbmcvfs

from kanso_service import safe_json
from kanso_service.connectivity import (
    _DNS_ERROR_SUBSTRINGS,
    _DNS_ERRNOS,
    _tls_req_state,
    ConnectivityGate as _LeafConnectivityGate,
    ConnectivityGatedError,
    bypass_connectivity_gate,
    is_dns_or_network_drop,
)

# ═══════════════════════════════════════════════════════════════════════════
#  Constants & Session State
# ═══════════════════════════════════════════════════════════════════════════

TRANSLATEPATH = xbmcvfs.translatePath
CERT_FILE = TRANSLATEPATH('special://xbmc/system/certs/cacert.pem')
_COOKIE_HEADER = "Cookie"
_HEADER_RE = re.compile(r"^([\w\d-]+?)=(.*?)$")

# Enforce a global default socket timeout so hung DNS/sockets never freeze worker threads indefinitely
try:
    if socket.getdefaulttimeout() is None or socket.getdefaulttimeout() > 15.0:
        socket.setdefaulttimeout(15.0)
except Exception:
    pass


class _SessionOpenerDict(dict):
    """Dict keyed by (domain, bool(verify)) with backward-compatible domain string lookup."""

    def get(self, key, default=None):
        if key in self:
            return super().get(key, default)
        if isinstance(key, str):
            return super().get((key, True), super().get((key, False), default))
        return default


_session_lock = threading.Lock()
_session_cookies = {}
_session_openers = _SessionOpenerDict()
_session_timestamps = {}
_SESSION_TIMEOUT = 600  # 10 minutes

_cached_useragent = None
_cached_useragent_time = 0
_cached_mobile_useragent = None
_cached_mobile_useragent_time = 0
_USERAGENT_CACHE_TTL = 3600  # 1 hour

_request_count = 0
_CLEANUP_EVERY_N_REQUESTS = 128

_VERIFIED_SSL_CONTEXT = None
_UNVERIFIED_SSL_CONTEXT = None

# Standalone default ConnectivityGate so service.kanso & service.subtitles.kanso
# can execute HTTP calls cleanly without importing plugin.video.kanso.
_connectivity_gate = _LeafConnectivityGate()


def _default_log(msg, level='debug'):
    lvl_map = {
        'info': xbmc.LOGINFO,
        'warning': xbmc.LOGWARNING,
        'error': xbmc.LOGERROR,
        'debug': xbmc.LOGDEBUG,
    }
    try:
        xbmc.log(f'KANSO HTTP (0): {msg}', lvl_map.get(level, xbmc.LOGDEBUG))
    except Exception:
        pass


def _default_wait_abort(seconds):
    try:
        return bool(xbmc.Monitor().waitForAbort(float(seconds)))
    except Exception:
        return False


_hooks = {
    'log_fn': _default_log,
    'verify_ssl_fn': lambda: True,
    'cookie_lookup_fn': None,
    'http_error_handler_fn': None,
    'body_challenge_handler_fn': None,
    'clear_solver_cache_fn': None,
    'connectivity_gate': _connectivity_gate,
    'wait_abort_fn': _default_wait_abort,
    'ssl_context_fn': None,
    'request_fn': None,
}


def configure_hooks(
    *,
    log_fn=None,
    verify_ssl_fn=None,
    cookie_lookup_fn=None,
    http_error_handler_fn=None,
    body_challenge_handler_fn=None,
    clear_solver_cache_fn=None,
    connectivity_gate=None,
    wait_abort_fn=None,
    ssl_context_fn=None,
    request_fn=None,
):
    """Register optional host hooks (used by plugin ui/client.py for FlareSolverr, control.log, etc.)."""
    global _connectivity_gate
    if log_fn is not None:
        _hooks['log_fn'] = log_fn
    if verify_ssl_fn is not None:
        _hooks['verify_ssl_fn'] = verify_ssl_fn
    if cookie_lookup_fn is not None:
        _hooks['cookie_lookup_fn'] = cookie_lookup_fn
    if http_error_handler_fn is not None:
        _hooks['http_error_handler_fn'] = http_error_handler_fn
    if body_challenge_handler_fn is not None:
        _hooks['body_challenge_handler_fn'] = body_challenge_handler_fn
    if clear_solver_cache_fn is not None:
        _hooks['clear_solver_cache_fn'] = clear_solver_cache_fn
    if connectivity_gate is not None:
        _connectivity_gate = connectivity_gate
        _hooks['connectivity_gate'] = connectivity_gate
    if wait_abort_fn is not None:
        _hooks['wait_abort_fn'] = wait_abort_fn
    if ssl_context_fn is not None:
        _hooks['ssl_context_fn'] = ssl_context_fn
    if request_fn is not None:
        _hooks['request_fn'] = request_fn


def _log(msg, level='debug'):
    try:
        _hooks['log_fn'](msg, level)
    except Exception:
        _default_log(msg, level)


def is_connectivity_gate_tripped() -> bool:
    return _hooks['connectivity_gate'].is_tripped()


def clear_connectivity_gate():
    _hooks['connectivity_gate'].reset()


def parse_retry_after(headers, max_wait=3.0, default_wait=0.5) -> float:
    """Parse HTTP Retry-After header (numeric seconds or RFC 7231 HTTP-date), capped to *max_wait*."""
    cap = max(0.1, float(max_wait))
    raw = None
    if headers is not None:
        try:
            raw = headers.get('Retry-After') or headers.get('retry-after')
        except Exception:
            raw = None
    if raw is None:
        return min(float(default_wait), cap)
    raw_str = str(raw).strip()
    if not raw_str:
        return min(float(default_wait), cap)
    try:
        secs = float(raw_str)
        if secs < 0:
            secs = 0.1
        return min(max(secs, 0.1), cap)
    except (ValueError, TypeError):
        pass
    try:
        dt = email.utils.parsedate_to_datetime(raw_str)
        if dt is not None:
            delta = dt.timestamp() - time.time()
            return min(max(delta, 0.1), cap)
    except Exception:
        pass
    return min(float(default_wait), cap)


def _validate_url_scheme(url: str) -> str:
    """Validate that the URL has an allowed HTTP/HTTPS scheme to prevent SSRF and LFI."""
    if not url or not isinstance(url, str):
        raise ValueError("URL must be a non-empty string")
    url = url.strip()
    if url.startswith('//'):
        url = 'https:' + url
    parsed = urllib.parse.urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in ('http', 'https'):
        raise ValueError(f"Unauthorized scheme '{scheme}'; only http and https are allowed")
    return url


def _get_ssl_context(verify=True):
    """Return a cached PROTOCOL_TLS_CLIENT SSLContext without mutating global ssl defaults."""
    global _VERIFIED_SSL_CONTEXT, _UNVERIFIED_SSL_CONTEXT
    if not verify:
        if _UNVERIFIED_SSL_CONTEXT is None:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            try:
                ctx.set_alpn_protocols(['http/1.1'])
            except (ssl.SSLError, NotImplementedError, AttributeError):
                pass
            _UNVERIFIED_SSL_CONTEXT = ctx
        return _UNVERIFIED_SSL_CONTEXT
    if _VERIFIED_SSL_CONTEXT is None:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        try:
            ctx.load_verify_locations(cafile=CERT_FILE)
        except (ssl.SSLError, OSError):
            ctx.load_default_certs()
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
        try:
            ctx.set_alpn_protocols(['http/1.1'])
        except (ssl.SSLError, NotImplementedError, AttributeError):
            pass
        _VERIFIED_SSL_CONTEXT = ctx
    return _VERIFIED_SSL_CONTEXT


def _cleanup_old_sessions():
    """Clean up sessions older than timeout to prevent memory leaks."""
    current_time = time.time()
    with _session_lock:
        expired_keys = [k for k, v in list(_session_timestamps.items()) if current_time - v > _SESSION_TIMEOUT]
        for key in expired_keys:
            domain_key = key[0] if isinstance(key, tuple) else key
            _session_cookies.pop(domain_key, None)
            _session_openers.pop(key, None)
            _session_timestamps.pop(key, None)


def _get_cached_useragent(mobile=False):
    """Get cached user agent from memory."""
    global _cached_useragent, _cached_useragent_time, _cached_mobile_useragent, _cached_mobile_useragent_time
    current_time = time.time()
    if mobile:
        if _cached_mobile_useragent and (current_time - _cached_mobile_useragent_time < _USERAGENT_CACHE_TTL):
            return _cached_mobile_useragent
    else:
        if _cached_useragent and (current_time - _cached_useragent_time < _USERAGENT_CACHE_TTL):
            return _cached_useragent

    ua = randommobileagent() if mobile else randomagent()
    if mobile:
        _cached_mobile_useragent = ua
        _cached_mobile_useragent_time = current_time
    else:
        _cached_useragent = ua
        _cached_useragent_time = current_time
    return ua


# ═══════════════════════════════════════════════════════════════════════════
#  Response - Requests-Compatible Response Object
# ═══════════════════════════════════════════════════════════════════════════

_JSON_RAISE = object()


class Response:
    """Requests-like Response object matching requests module API."""

    def __init__(self, content, status_code=200, headers=None, url='', cookies=None, is_binary=False, is_connectivity_drop=False):
        self._raw_content = content
        self._is_binary = is_binary
        self.status_code = status_code
        self.headers = headers or {}
        self.url = url
        self.cookies = cookies or {}
        self.ok = 200 <= status_code < 400
        self.is_connectivity_drop = bool(is_connectivity_drop)

    @property
    def text(self):
        """Response content as string"""
        if isinstance(self._raw_content, bytes):
            try:
                return self._raw_content.decode('utf-8', errors='ignore')
            except UnicodeDecodeError:
                return self._raw_content.decode('latin-1', errors='ignore')
        return self._raw_content or ''

    @property
    def content(self):
        """Response content as bytes"""
        if isinstance(self._raw_content, str):
            return self._raw_content.encode('utf-8', errors='ignore')
        return self._raw_content or b''

    def json(self, default=_JSON_RAISE):
        """Parse response content as JSON with optional default fallback."""
        if not self.text:
            return {} if default is _JSON_RAISE else default
        sentinel = object()
        parsed = safe_json.loads_json(self.text, default=sentinel)
        if parsed is sentinel:
            if default is not _JSON_RAISE:
                return default
            raise ValueError("Invalid JSON response")
        return parsed

    def __bool__(self):
        """Allow truthiness check like: if response:"""
        return self._raw_content is not None and self.ok

    def __repr__(self):
        return f"<Response [{self.status_code}]>"


# ═══════════════════════════════════════════════════════════════════════════
#  Core Transport - request()
# ═══════════════════════════════════════════════════════════════════════════

def request(
    url,
    close=True,
    redirect=True,
    error=False,
    verify=True,
    proxy=None,
    post=None,
    headers=None,
    mobile=False,
    XHR=False,
    limit=None,
    referer='',
    cookie=None,
    compression=True,
    output='',
    timeout=10,
    jpost=False,
    params=None,
    method='',
    use_session=False,
    tls_version=None,
    bypass_gate=False,
    retry_429=False,
):
    _tls_req_state.last_connectivity_drop = False
    gate = _hooks['connectivity_gate']
    try:
        if not url:
            return

        try:
            url = _validate_url_scheme(url)
        except ValueError as e:
            _log(f"client.request blocked URL: {e}", 'warning')
            return None

        if not (bypass_gate or getattr(_tls_req_state, 'bypass_dns_gate', False)) and gate.is_tripped():
            _tls_req_state.last_connectivity_drop = True
            _log(f"Request paused cleanly by active 15s DNS/connectivity gate: {url}", 'debug')
            return None

        global _request_count
        _request_count += 1
        if _request_count % _CLEANUP_EVERY_N_REQUESTS == 0:
            _cleanup_old_sessions()

        response = None
        _headers = {}
        if headers:
            _headers.update(headers)
        if _headers.get('verifypeer', '') == 'false':
            verify = False
            _headers.pop('verifypeer')

        if verify is True:
            try:
                if not _hooks['verify_ssl_fn']():
                    verify = False
            except Exception:
                pass

        uri = urllib.parse.urlparse(url)
        domain = uri.scheme + '://' + uri.netloc

        handlers = []
        if proxy is not None:
            handlers += [urllib.request.ProxyHandler({'http': '%s' % proxy}), urllib.request.HTTPHandler]

        if params is not None:
            if isinstance(params, dict):
                params = urllib.parse.urlencode(params, doseq=True)
            if params:
                sep = '&' if '?' in url else '?'
                url = url + sep + params

        cookies = None
        if output == 'cookie' or output == 'extended' or not close:
            cookies = http.cookiejar.LWPCookieJar()
            handlers += [urllib.request.HTTPHandler(), urllib.request.HTTPCookieProcessor(cookies)]

        start_time = (time.time() * 1000) if output == 'elapsed' else 0.0

        ssl_context_created = False
        if tls_version:
            try:
                ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                if not verify:
                    ssl_context.check_hostname = False
                    ssl_context.verify_mode = ssl.CERT_NONE
                else:
                    try:
                        ssl_context.load_verify_locations(cafile=CERT_FILE)
                    except (ssl.SSLError, OSError):
                        ssl_context.load_default_certs()
                    ssl_context.check_hostname = True
                    ssl_context.verify_mode = ssl.CERT_REQUIRED

                if hasattr(ssl, 'TLSVersion'):
                    if tls_version == 'TLSv1_1':
                        ssl_context.minimum_version = ssl.TLSVersion.TLSv1_1
                        ssl_context.maximum_version = ssl.TLSVersion.TLSv1_1
                    elif tls_version == 'TLSv1_2':
                        ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
                        ssl_context.maximum_version = ssl.TLSVersion.TLSv1_2

                ssl_context.set_alpn_protocols(['http/1.1'])
                handlers += [urllib.request.HTTPSHandler(context=ssl_context)]
                ssl_context_created = True
                _log(f"Using TLS version: {tls_version}")
            except Exception as e:
                _log(f"TLS override failed: {str(e)}")

        if not ssl_context_created:
            try:
                ssl_fn = _hooks.get('ssl_context_fn') or _get_ssl_context
                ssl_context = ssl_fn(verify=bool(verify))
                handlers += [urllib.request.HTTPSHandler(context=ssl_context)]
                ssl_context_created = True
            except (ssl.SSLError, OSError) as e:
                _log(f"client HTTPSHandler init error: {e}", 'debug')

        if redirect is False:
            class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
                def http_error_302(self, req, fp, code, msg, headers):
                    infourl = urllib.response.addinfourl(fp, headers, req.full_url)
                    if sys.version_info < (3, 9, 0):
                        infourl.status = code
                        infourl.code = code
                    return infourl
                http_error_300 = http_error_302
                http_error_301 = http_error_302
                http_error_303 = http_error_302
                http_error_307 = http_error_302

            handlers += [NoRedirectHandler()]

        can_use_session_opener = (use_session and redirect is not False and proxy is None and not tls_version)
        session_key = (domain, bool(verify))
        opener = None
        if can_use_session_opener:
            with _session_lock:
                opener = _session_openers.get(session_key)
                if opener is not None:
                    _session_timestamps[session_key] = time.time()
                    for h in getattr(opener, 'handlers', ()):
                        if isinstance(h, urllib.request.HTTPCookieProcessor):
                            cookies = h.cookiejar
                            break
        if opener is None:
            opener = urllib.request.build_opener(*handlers) if handlers else urllib.request.build_opener()
            if can_use_session_opener:
                with _session_lock:
                    _session_openers[session_key] = opener
                    _session_timestamps[session_key] = time.time()

        if url.startswith('//'):
            url = 'http:' + url

        if 'User-Agent' not in _headers:
            _headers['User-Agent'] = _get_cached_useragent(mobile=bool(mobile))

        if 'Referer' not in _headers and referer:
            _headers['Referer'] = referer

        if 'Accept-Language' not in _headers:
            _headers['Accept-Language'] = 'en-US,en'

        if 'Accept' not in _headers:
            _headers['Accept'] = '*/*'

        if 'Connection' not in _headers:
            if can_use_session_opener or not close:
                _headers['Connection'] = 'keep-alive'

        if 'X-Requested-With' not in _headers and XHR:
            _headers['X-Requested-With'] = 'XMLHttpRequest'

        if 'Cookie' in _headers:
            pass
        elif cookie:
            if isinstance(cookie, dict):
                cookie = '; '.join(['{0}={1}'.format(x, y) for x, y in cookie.items()])
            if cookie:
                _headers['Cookie'] = cookie
        else:
            session_cookie = None
            if use_session:
                with _session_lock:
                    session_cookie = _session_cookies.get(domain)
            if session_cookie:
                _headers['Cookie'] = session_cookie
            elif callable(_hooks.get('cookie_lookup_fn')):
                _hooks['cookie_lookup_fn'](url, _headers)

        if 'Accept-Encoding' not in _headers and compression and limit is None:
            _headers['Accept-Encoding'] = 'gzip'

        url = byteify(url.replace(' ', '%20'))
        req = urllib.request.Request(url)

        if post is not None:
            if jpost:
                if isinstance(post, bytes):
                    pass
                elif isinstance(post, str):
                    post = post.encode('utf8')
                else:
                    post = json.dumps(post).encode('utf8')
                req = urllib.request.Request(url, post)
                _headers.setdefault('Content-Type', 'application/json')
                req.add_header('Content-Type', _headers['Content-Type'])
            else:
                if isinstance(post, (dict, list, tuple)):
                    post = byteify(post)
                    post = urllib.parse.urlencode(post, doseq=True)
                if len(post) > 0:
                    post = post.encode('utf8')
                    req = urllib.request.Request(url, data=post)
                else:
                    req.get_method = lambda: 'POST'
                    req.has_header = lambda header_name: (
                        header_name == 'Content-type'
                        or urllib.request.Request.has_header(req, header_name)
                    )

        if limit == '0':
            req.get_method = lambda: 'HEAD'

        if method:
            req.get_method = lambda: method

        _add_request_header(req, _headers)

        req_timeout = float(timeout) if timeout is not None else 15.0
        try:
            response = opener.open(req, timeout=req_timeout)
        except urllib.error.HTTPError as e:
            if retry_429 and getattr(e, 'code', None) == 429:
                wait_s = parse_retry_after(e.info(), max_wait=3.0)
                jitter = random.uniform(0.0, 0.25)
                delay = min(wait_s + jitter, 3.0)
                _log(f"HTTP 429 for {url}; backing off {delay:.2f}s before single retry", 'warning')
                if _hooks['wait_abort_fn'](delay):
                    return None
                return request(
                    url,
                    close=close,
                    redirect=redirect,
                    error=error,
                    verify=verify,
                    proxy=proxy,
                    post=post,
                    headers=_headers,
                    mobile=mobile,
                    XHR=XHR,
                    limit=limit,
                    referer=referer,
                    cookie=cookie,
                    compression=compression,
                    output=output,
                    timeout=timeout,
                    jpost=jpost,
                    params=None,
                    method=method,
                    use_session=use_session,
                    tls_version=tls_version,
                    bypass_gate=bypass_gate,
                    retry_429=False,
                )

            if error is True:
                response = e

            handled = False
            err_handler = _hooks.get('http_error_handler_fn')
            if callable(err_handler):
                handled, action, payload = err_handler(
                    e=e,
                    url=url,
                    req_headers=_headers,
                    opener=opener,
                    post=post,
                    jpost=jpost,
                    close=close,
                    redirect=redirect,
                    error=error,
                    verify=verify,
                    timeout=timeout,
                    output=output,
                    tls_version=tls_version,
                    use_session=use_session,
                    start_time=start_time,
                )
                if handled:
                    if action == 'return':
                        return payload
                    if action == 'response':
                        response = payload

            if not handled:
                if output == 'extended':
                    response = e
                elif output == '':
                    _log('Request-HTTPError (%s): %s' % (e.code, url))
                    if not error:
                        return None
        except urllib.error.URLError as e:
            host = urllib.parse.urlparse(url).netloc
            if is_dns_or_network_drop(e):
                _tls_req_state.last_connectivity_drop = True
                if not (bypass_gate or getattr(_tls_req_state, 'bypass_dns_gate', False)):
                    gate.record_failure(host, e)
            if output == '':
                _log('Request-Error (%s): %s' % (e.reason, url))
            if not error:
                return None
            response = e

        if response is None:
            return None

        if output == 'cookie':
            result = ''
            try:
                result = '; '.join(['%s=%s' % (i.name, i.value) for i in (cookies or ())])
            except (AttributeError, TypeError, KeyError) as e:
                _log(f"client cookie parse error: {e}", 'debug')
            if close:
                response.close()
            return result

        elif output == 'elapsed':
            result = (time.time() * 1000) - start_time
            if close:
                response.close()
            return int(result)

        elif output == 'geturl':
            result = response.url
            if close:
                response.close()
            return result

        elif output == 'headers':
            result = response.headers
            if close:
                response.close()
            return result

        elif output == 'status_code':
            result = response.code
            if close:
                response.close()
            return result

        elif output == 'chunk':
            try:
                content = int(response.headers['Content-Length'])
            except Exception:
                content = (2049 * 1024)
            if content < (2048 * 1024):
                if close:
                    response.close()
                return
            result = response.read(16 * 1024)
            if close:
                response.close()
            return result

        elif output == 'file_size':
            try:
                content = int(response.headers['Content-Length'])
            except Exception:
                content = '0'
            response.close()
            return content

        if limit == '0' or limit == 0:
            result = response.read(1 * 1024)
        elif limit is not None:
            result = response.read(int(limit) * 1024)
        else:
            try:
                result = response.read()
            except http.client.IncompleteRead as e:
                _log(f'IncompleteRead: Got {len(e.partial)} bytes from {url}', 'warning')
                result = e.partial
                if not result:
                    if close:
                        response.close()
                    return None

        encoding = None
        text_content = False

        if response.headers.get('content-encoding', '').lower() == 'gzip':
            with gzip.GzipFile(fileobj=io.BytesIO(result)) as gz_f:
                result = gz_f.read()

        content_type = response.headers.get('content-type', '').lower()
        text_content = any(x in content_type for x in ['text', 'json', 'xml', 'mpegurl'])

        if 'charset=' in content_type:
            encoding = content_type.split('charset=')[-1].split(';')[0].strip().strip('"\'')

        if 'text/vtt' in content_type or url.endswith('.srt') or url.endswith('.vtt'):
            encoding = 'utf8'

        if encoding is None:
            epatterns = [
                r'<meta\s+http-equiv="Content-Type"\s+content="(?:.+?);\s+charset=(.+?)"',
                r'xml\s*version.+encoding="([^"]+)',
            ]
            for epattern in epatterns:
                epattern_b = epattern.encode('utf8')
                r = re.search(epattern_b, result, re.IGNORECASE)
                if r:
                    encoding = r.group(1).decode('utf8')
                    break

        if encoding is None:
            r = re.search(b'^#EXT', result, re.IGNORECASE)
            if r:
                encoding = 'utf8'

        if encoding is not None:
            result = result.decode(encoding, errors='ignore')
            text_content = True
        elif text_content and encoding is None:
            try:
                result = result.decode('utf-8')
            except UnicodeDecodeError:
                result = result.decode('latin-1', errors='ignore')
        else:
            _log('Unknown Page Encoding')

        body_handler = _hooks.get('body_challenge_handler_fn')
        if isinstance(result, str) and callable(body_handler):
            handled, solved_payload = body_handler(
                url=url,
                response=response,
                result=result,
                req_headers=_headers,
                post=post,
                jpost=jpost,
                timeout=timeout,
                output=output,
                start_time=start_time,
                use_session=use_session,
                close=close,
            )
            if handled:
                return solved_payload

        if output == 'extended':
            try:
                response_headers = dict([(item[0].title(), item[1]) for item in list(response.info().items())])
            except Exception:
                response_headers = response.headers
            response_url = response.url
            response_code = str(response.code)
            try:
                cookie = '; '.join(['%s=%s' % (i.name, i.value) for i in (cookies or ())])
            except (AttributeError, TypeError, KeyError) as e:
                _log(f"client response cookie parse error: {e}", 'debug')

            gate.record_success()
            if close:
                response.close()
            return (result, response_code, response_headers, _headers, cookie, response_url)
        else:
            gate.record_success()
            if close:
                response.close()
            return result
    except Exception as e:
        host = urllib.parse.urlparse(url).netloc if url else ''
        if is_dns_or_network_drop(e):
            _tls_req_state.last_connectivity_drop = True
            if not (bypass_gate or getattr(_tls_req_state, 'bypass_dns_gate', False)):
                gate.record_failure(host, e)
        _log('Request-Error: (%s) => %s' % (str(e), url))
        return


# ═══════════════════════════════════════════════════════════════════════════
#  HTTP Verbs - Requests-Compatible API
# ═══════════════════════════════════════════════════════════════════════════

def _build_response(result, url):
    """Convert a raw request() result tuple into a Response object."""
    is_drop = bool(getattr(_tls_req_state, 'last_connectivity_drop', False))
    if result and isinstance(result, tuple) and len(result) >= 5:
        content, status_code, response_headers, _req_headers, cookie, response_url = result
        content_type = response_headers.get('Content-Type', '').lower()
        is_binary = not any(x in content_type for x in ['text', 'json', 'xml', 'html', 'javascript'])
        cookie_dict = {}
        if cookie:
            for item in cookie.split('; '):
                if '=' in item:
                    key, val = item.split('=', 1)
                    cookie_dict[key] = val
        return Response(
            content=content,
            status_code=int(status_code) if status_code else 200,
            headers=response_headers,
            url=response_url or url,
            cookies=cookie_dict,
            is_binary=is_binary,
        )
    if result:
        return Response(content=result, status_code=200, url=url)
    return Response(content=None, status_code=0, url=url, is_connectivity_drop=is_drop)


def get(url, headers=None, timeout=10, verify=True, cookies=None, params=None, redirect=True, bypass_gate=False, retry_429=False):
    """Requests-like GET. Returns a Response object."""
    result = request(
        url, headers=headers or {}, timeout=timeout, verify=verify,
        cookie=cookies, params=params, redirect=redirect,
        output='extended', use_session=True, bypass_gate=bypass_gate, retry_429=retry_429,
    )
    return _build_response(result, url)


def post(url, data=None, json_data=None, headers=None, timeout=10, verify=True, cookies=None, params=None, retry_429=False):
    """Requests-like POST. Returns a Response object."""
    if json_data:
        result = request(
            url, post=json_data, jpost=True, headers=headers or {},
            timeout=timeout, verify=verify, cookie=cookies, params=params,
            output='extended', use_session=True, retry_429=retry_429,
        )
    else:
        result = request(
            url, post=data, headers=headers or {}, timeout=timeout,
            verify=verify, cookie=cookies, params=params,
            output='extended', use_session=True, retry_429=retry_429,
        )
    return _build_response(result, url)


def put(url, data=None, json_data=None, headers=None, timeout=10, verify=True, cookies=None, params=None, retry_429=False):
    """Requests-like PUT. Returns a Response object."""
    if json_data:
        result = request(
            url, post=json_data, jpost=True, method='PUT', headers=headers or {},
            timeout=timeout, verify=verify, cookie=cookies, params=params,
            output='extended', use_session=True, retry_429=retry_429,
        )
    else:
        result = request(
            url, post=data, method='PUT', headers=headers or {},
            timeout=timeout, verify=verify, cookie=cookies, params=params,
            output='extended', use_session=True, retry_429=retry_429,
        )
    return _build_response(result, url)


def patch(url, data=None, json_data=None, headers=None, timeout=10, verify=True, cookies=None, params=None, retry_429=False):
    """Requests-like PATCH. Returns a Response object."""
    if json_data:
        result = request(
            url, post=json_data, jpost=True, method='PATCH', headers=headers or {},
            timeout=timeout, verify=verify, cookie=cookies, params=params,
            output='extended', use_session=True, retry_429=retry_429,
        )
    else:
        result = request(
            url, post=data, method='PATCH', headers=headers or {},
            timeout=timeout, verify=verify, cookie=cookies, params=params,
            output='extended', use_session=True, retry_429=retry_429,
        )
    return _build_response(result, url)


def delete(url, data=None, json_data=None, headers=None, timeout=10, verify=True, cookies=None, params=None, retry_429=False):
    """Requests-like DELETE. Returns a Response object."""
    if json_data:
        result = request(
            url, post=json_data, jpost=True, method='DELETE', headers=headers or {},
            timeout=timeout, verify=verify, cookie=cookies, params=params,
            output='extended', use_session=True, retry_429=retry_429,
        )
    elif data:
        result = request(
            url, post=data, method='DELETE', headers=headers or {},
            timeout=timeout, verify=verify, cookie=cookies, params=params,
            output='extended', use_session=True, retry_429=retry_429,
        )
    else:
        result = request(
            url, method='DELETE', headers=headers or {}, timeout=timeout,
            verify=verify, cookie=cookies, params=params,
            output='extended', use_session=True, retry_429=retry_429,
        )
    return _build_response(result, url)


def head(url, headers=None, timeout=10, verify=True, cookies=None, params=None, retry_429=False):
    """Requests-like HEAD (headers only, no body). Returns a Response object."""
    result = request(
        url, headers=headers or {}, timeout=timeout, verify=verify,
        cookie=cookies, params=params, limit='0',
        output='extended', use_session=True, retry_429=retry_429,
    )
    resp = _build_response(result, url)
    resp._raw_content = ''
    return resp


def session_request(url, method='GET', data=None, headers=None, timeout=10, verify=True):
    """Session-based request maintaining domain cookies across calls."""
    uri = urllib.parse.urlparse(url)
    domain = uri.scheme + '://' + uri.netloc

    if method.upper() == 'POST':
        result = request(url, post=data, headers=headers or {}, timeout=timeout, verify=verify, use_session=True, output='extended')
    else:
        result = request(url, headers=headers or {}, timeout=timeout, verify=verify, use_session=True, output='extended')

    if result and isinstance(result, tuple) and len(result) >= 5:
        content, _response_code, _response_headers, _request_headers, cookie, _response_url = result
        if cookie:
            with _session_lock:
                _session_cookies[domain] = cookie
        return content
    if result:
        return result
    return None


def clear_session():
    """Clear all session cookies, openers, and optional solver negative cache."""
    with _session_lock:
        _session_cookies.clear()
        _session_openers.clear()
        _session_timestamps.clear()
    clear_solver = _hooks.get('clear_solver_cache_fn')
    if callable(clear_solver):
        try:
            clear_solver()
        except Exception:
            pass
    _log("Session cache cleared")


class Session:
    """Requests-like Session class for persistent cookies and settings."""

    def __init__(self):
        self.cookies = {}
        self.headers = {}
        self._domain_cookies = {}

    def _request(self, url, method='GET', data=None, json_data=None, headers=None, timeout=10, verify=True):
        merged_headers = self.headers.copy()
        if headers:
            merged_headers.update(headers)

        domain = urllib.parse.urlparse(url).netloc
        cookie_str = None
        if domain in self._domain_cookies:
            cookie_str = '; '.join([f'{k}={v}' for k, v in self._domain_cookies[domain].items()])

        kwargs = dict(
            headers=merged_headers, timeout=timeout, verify=verify,
            cookie=cookie_str, use_session=False, output='extended',
        )
        if method == 'POST':
            if json_data:
                kwargs.update(post=json_data, jpost=True)
            else:
                kwargs.update(post=data)

        req_fn = _hooks.get('request_fn') or request
        result = req_fn(url, **kwargs)

        if result and isinstance(result, tuple) and len(result) >= 5:
            cookie = result[4]
            if cookie:
                if domain not in self._domain_cookies:
                    self._domain_cookies[domain] = {}
                for item in cookie.split('; '):
                    if '=' in item:
                        key, val = item.split('=', 1)
                        self._domain_cookies[domain][key] = val
                        self.cookies[key] = val

        resp = _build_response(result, url)
        resp.cookies = self._domain_cookies.get(domain, {})
        return resp

    def get(self, url, headers=None, timeout=10, verify=True):
        return self._request(url, 'GET', headers=headers, timeout=timeout, verify=verify)

    def post(self, url, data=None, json_data=None, headers=None, timeout=10, verify=True):
        return self._request(url, 'POST', data=data, json_data=json_data, headers=headers, timeout=timeout, verify=verify)

    def close(self):
        self.cookies.clear()
        self._domain_cookies.clear()


# ═══════════════════════════════════════════════════════════════════════════
#  Low-Level Helpers
# ═══════════════════════════════════════════════════════════════════════════

def _basic_request(url, headers=None, post=None, timeout=60, jpost=False, limit=None):
    try:
        url = _validate_url_scheme(url)
        req = urllib.request.Request(url)
        if post is not None:
            if jpost:
                post_b = json.dumps(post).encode('utf8')
                req = urllib.request.Request(url, post_b)
                req.add_header('Content-Type', 'application/json')
            else:
                if isinstance(post, (dict, list, tuple)):
                    post = byteify(post)
                    post = urllib.parse.urlencode(post, doseq=True)
                if len(post) > 0:
                    post_b = post.encode('utf8')
                    req = urllib.request.Request(url, data=post_b)
                else:
                    req.get_method = lambda: 'POST'
                    req.has_header = lambda header_name: (
                        header_name == 'Content-type'
                        or urllib.request.Request.has_header(req, header_name)
                    )
        if headers is not None:
            _add_request_header(req, headers)
        req_timeout = float(timeout if timeout is not None else 60.0)
        response = urllib.request.urlopen(req, timeout=req_timeout)
        try:
            return _get_result(response, limit)
        finally:
            try:
                response.close()
            except Exception:
                pass
    except Exception:
        return


def _add_request_header(_request, headers):
    try:
        scheme = urllib.parse.urlparse(_request.get_full_url()).scheme
        host = _request.host
        referer = headers.get('Referer', '') or '%s://%s/' % (scheme, host)
        _request.add_unredirected_header('Host', host)
        _request.add_unredirected_header('Referer', referer)
        for key in headers:
            _request.add_header(key, headers[key])
    except Exception:
        return


def _get_result(response, limit=None):
    if limit == '0':
        result = response.read(224 * 1024)
    elif limit:
        result = response.read(int(limit) * 1024)
    else:
        result = response.read(5242880)

    try:
        encoding = response.headers.get('Content-Encoding')
    except Exception:
        encoding = None
    if encoding == 'gzip':
        with gzip.GzipFile(fileobj=io.BytesIO(result)) as gz_f:
            result = gz_f.read()

    return result


def randomagent():
    _agents = [
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:109.0) Gecko/20100101 Firefox/117.0',
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/117.0.8464.47 Safari/537.36 OPR/117.0.8464.47',
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/116.0.0.0 Safari/537.36 Edg/116.0.1938.62',
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/118.0.0.0 Safari/537.36',
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 17.1.2) AppleWebKit/800.6.25 (KHTML, like Gecko) Version/17.2 Safari/605.1.15',
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/116.0.0.0 Safari/537.36',
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:109.0) Gecko/20100101 Firefox/117.0',
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 13_5_2) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/117.0.0.0 Safari/537.36 Vivaldi/6.2.3105.48',
        'Mozilla/5.0 (MacBook Air; M1 Mac OS X 11_4) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/14.1.1 Safari/604.1',
        'Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:109.0) Gecko/20100101 Firefox/117.0',
        'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/113.0.0.0 Safari/537.36',
        'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.21 (KHTML, like Gecko) konqueror/4.14.26 Safari/537.21',
    ]
    return random.choice(_agents)


def randommobileagent():
    _mobagents = [
        'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1',
        'Mozilla/5.0 (iPad; CPU OS 16_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/15.4 Mobile/15E148 Safari/604.1',
        'Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/116.0.5845.177 Mobile/15E148 Safari/604.1',
        'Mozilla/5.0 (Linux; Android 12; motorola edge (2022)) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/99.0.4844.88 Mobile Safari/537.36',
        'Mozilla/5.0 (Linux; Android 13; SAMSUNG SM-A546B) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/22.0 Chrome/111.0.5563.116 Mobile Safari/537.3',
        'Mozilla/5.0 (Linux; Android 13; V2302A; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/87.0.4280.141 Mobile Safari/537.36 VivoBrowser/14.5.10.2',
    ]
    return random.choice(_mobagents)


def agent():
    return 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/113.0.0.0 Safari/537.36'


def byteify(data, ignore_dicts=False):
    if isinstance(data, list):
        return [byteify(item, ignore_dicts=True) for item in data]
    if isinstance(data, dict) and not ignore_dicts:
        return dict([(byteify(key, ignore_dicts=True), byteify(value, ignore_dicts=True)) for key, value in data.items()])
    return data


def strip_cookie_url(url):
    url, headers = _strip_url(url)
    if _COOKIE_HEADER in headers.keys():
        del headers[_COOKIE_HEADER]
    return _url_with_headers(url, headers)


def _url_with_headers(url, headers):
    if not len(headers.keys()):
        return url
    headers_arr = ["%s=%s" % (key, urllib.parse.quote_plus(value)) for key, value in headers.items()]
    return "|".join([url] + headers_arr)


def _strip_url(url):
    if url.find('|') == -1:
        return (url, {})
    headers = url.split('|')
    target_url = headers.pop(0)
    out_headers = {}
    for h in headers:
        m = _HEADER_RE.findall(h)
        if not len(m):
            continue
        out_headers[m[0][0]] = urllib.parse.unquote_plus(m[0][1])
    return (target_url, out_headers)
