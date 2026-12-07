"""Origin check for the kernel websocket handshake.

Only the app's own pages should open its kernel websocket. A browser sends the
page's origin in the ``Origin`` header of the handshake, and also sends the
app's cookies, so the server compares that header with its own origin. This is
the same default as Tornado's ``WebSocketHandler.check_origin``.

Use ``SOLARA_ALLOWED_ORIGINS`` to allow extra origins, or ``*`` to allow all.
"""

import ipaddress
import logging
import re
import threading
import warnings
from typing import FrozenSet, List, Optional, Set, Tuple
from urllib.parse import urlparse

from . import settings

logger = logging.getLogger("solara.server.websocket_origin")

# Policy violation. A close before accept makes uvicorn answer the handshake with HTTP 403.
CLOSE_CODE_POLICY_VIOLATION = 1008
ALLOW_ALL = "*"
_DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}
_MAX_LOG_HEADER_LENGTH = 200
_INVALID_HOST_CHARS = frozenset("/@?#\\ \t\r\n")
# An authority with a bracket must be exactly an IPv6 literal with an optional port.
_BRACKETED_HOST = re.compile(r"\[[0-9A-Fa-f:.]+\](:[0-9]*)?")

_lock = threading.Lock()
_cache_key: Optional[Tuple[str, ...]] = None
_cache_value: Tuple[bool, FrozenSet[str]] = (False, frozenset())
# Every base_url that the server derived from a request's Host header, when the user did not configure one.
# A set, filled before the assignment: concurrent first requests (threaded Flask) cannot leave a derived value unmarked.
_base_urls_from_request: Set[str] = set()


def _truncate_header(value: Optional[str]) -> Optional[str]:
    if value is None or len(value) <= _MAX_LOG_HEADER_LENGTH:
        return value
    return value[:_MAX_LOG_HEADER_LENGTH] + "...(truncated)"


def refusal_warning(origin: Optional[str], host: Optional[str], forwarded_host: Optional[str] = None) -> str:
    """Format a single warning line for a refused kernel websocket handshake."""
    msg = f"refused kernel websocket: Origin {_truncate_header(origin)!r} is not allowed for Host {_truncate_header(host)!r}"
    if forwarded_host:
        msg += f" (X-Forwarded-Host {_truncate_header(forwarded_host)!r})"
    msg += ". Set SOLARA_BASE_URL or SOLARA_ALLOWED_ORIGINS if your proxy rewrites Host or another origin opens the websocket."
    return msg


def normalize_origin(url: str) -> Optional[str]:
    """Return ``scheme://host[:port]`` of a URL, lowercase, without a default port.

    IPv6 literals are normalized to their canonical form via ``ipaddress``.
    Returns None when the URL does not parse or has no scheme or host (such as ``"null"``).

    >>> normalize_origin("HTTPS://Example.com:443/path")
    'https://example.com'
    >>> normalize_origin("http://[0:0:0:0:0:0:0:1]:8765")
    'http://[::1]:8765'
    >>> normalize_origin("null") is None
    True
    """
    try:
        parsed = urlparse(url.strip())
        port = parsed.port
    except ValueError:
        return None
    if not parsed.scheme or not parsed.hostname:
        return None
    scheme = parsed.scheme.lower()
    hostname = parsed.hostname.lower()
    # Python 3.8's urlparse takes the text between any brackets as the host (such as
    # "[not-ipv6]" or "prefix[app.example.com]"), and newer versions accept a zone id.
    # So a host with a bracket must be a plain IPv6 literal on every Python version.
    hostport = parsed.netloc.rpartition("@")[2]
    bracketed = "[" in hostport or "]" in hostport
    if bracketed and not _BRACKETED_HOST.fullmatch(hostport):
        return None
    if bracketed or ":" in hostname:
        try:
            hostname = str(ipaddress.IPv6Address(hostname))
        except ValueError:
            return None
        host = f"[{hostname}]"
    else:
        host = hostname
    if port is not None and port != _DEFAULT_PORTS.get(scheme):
        host = f"{host}:{port}"
    return f"{scheme}://{host}"


_REFUSAL_HINT = (
    "Solara refused a kernel websocket connection: its Origin header does not match the origin of the app. "
    "If the page stays on 'Loading', your proxy probably rewrites the Host header: set SOLARA_BASE_URL or SOLARA_ALLOWED_ORIGINS. "
    "Use --log-level=warning to see each refused connection."
)


def log_refusal(log: logging.Logger, origin: Optional[str], host: Optional[str], forwarded_host: Optional[str] = None) -> None:
    """Log a warning line for a refused kernel websocket handshake.

    `solara run` hides the warnings of the solara loggers by default. So this also raises a
    Python warning with a fixed text, which Python shows once per process.
    """
    log.warning("%s", refusal_warning(origin, host, forwarded_host))
    try:
        warnings.warn(_REFUSAL_HINT, stacklevel=2)
    except Warning:
        # with warnings as errors (such as -W error), the caller must still close the websocket
        pass


def _first_header_value(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    first = value.split(",", 1)[0].strip()
    return first or None


def _normalize_host_as_origin(scheme: str, host: str) -> Optional[str]:
    host = host.strip()
    if not host or any(ch in _INVALID_HOST_CHARS for ch in host):
        return None
    return normalize_origin(f"{scheme}://{host}")


def _host_has_port(host: str) -> bool:
    try:
        return urlparse(f"http://{host}").port is not None
    except ValueError:
        return True


def _candidate_hosts(host: Optional[str], forwarded_host: Optional[str], forwarded_port: Optional[str]) -> List[str]:
    candidates: List[str] = []
    fp = _first_header_value(forwarded_port)
    non_default_port: Optional[int] = None
    if fp is not None and fp.isascii() and fp.isdigit():
        port_num = int(fp)
        if 1 <= port_num <= 65535 and port_num not in (80, 443):
            non_default_port = port_num

    for raw in (host.strip() if host else None, _first_header_value(forwarded_host)):
        if not raw:
            continue
        if non_default_port is not None and not _host_has_port(raw):
            candidates.append(f"{raw}:{non_default_port}")
        else:
            candidates.append(raw)
    return candidates


def _is_https(scheme: Optional[str], forwarded_proto: Optional[str], base_url_origin: Optional[str]) -> bool:
    if scheme and scheme.strip().lower() in ("wss", "https"):
        return True
    proto = _first_header_value(forwarded_proto)
    if proto and proto.lower() in ("https", "wss"):
        return True
    if base_url_origin and base_url_origin.startswith("https://"):
        return True
    return False


def is_origin_allowed(
    origin: Optional[str],
    host: Optional[str],
    base_url_origin: Optional[str],
    allowed_origins: FrozenSet[str],
    allow_all: bool = False,
    *,
    scheme: Optional[str] = None,
    forwarded_proto: Optional[str] = None,
    forwarded_host: Optional[str] = None,
    forwarded_port: Optional[str] = None,
) -> bool:
    """Return True when a websocket handshake with this Origin header may continue.

    A missing Origin header means a non-browser client, which is allowed. An Origin
    that does not parse counts as a different origin.

    An ``http:`` Origin passes the Host / X-Forwarded-Host check only when nothing
    says the app is served over HTTPS (request scheme is ``wss``/``https``,
    ``X-Forwarded-Proto`` is ``https``, or configured ``SOLARA_BASE_URL`` is ``https``).
    An ``https:`` Origin still passes on a plain ``ws`` request (TLS ended at a proxy).

    Comparing against ``X-Forwarded-Host`` (and ``X-Forwarded-Port``) is safe against
    cross-site websocket hijacking: browsers forbid page JavaScript from setting custom
    headers on ``new WebSocket()`` handshakes, so an attacker page in a victim's browser
    cannot forge ``X-Forwarded-Host``. Non-browser clients that can set arbitrary headers
    can already omit ``Origin`` and do not carry the victim's browser cookies.
    """
    if origin is None or allow_all:
        return True
    normalized = normalize_origin(origin)
    if normalized is None:
        return False

    origin_scheme = normalized.split("://", 1)[0]
    https = _is_https(scheme, forwarded_proto, base_url_origin)
    if origin_scheme == "https" or (origin_scheme == "http" and not https):
        for candidate in _candidate_hosts(host, forwarded_host, forwarded_port):
            if _normalize_host_as_origin(origin_scheme, candidate) == normalized:
                return True

    if base_url_origin is not None and normalized == base_url_origin:
        return True
    return normalized in allowed_origins


def parse_allowed_origins(entries: List[str]) -> Tuple[bool, FrozenSet[str]]:
    """Return (allow_all, normalized origins) for the ``SOLARA_ALLOWED_ORIGINS`` entries."""
    allow_all = False
    allowed = set()
    for entry in entries:
        entry = entry.strip()
        if not entry:
            continue
        if entry == ALLOW_ALL:
            allow_all = True
            continue
        normalized = normalize_origin(entry)
        if normalized is None:
            logger.warning("Ignoring SOLARA_ALLOWED_ORIGINS entry %r: it has no scheme or host, use e.g. https://app.example.com", entry)
        else:
            allowed.add(normalized)
    if allow_all:
        logger.warning(
            "SOLARA_ALLOWED_ORIGINS contains '*': the kernel websocket accepts connections started by any website. "
            "List the origins you need instead, e.g. SOLARA_ALLOWED_ORIGINS=https://app.example.com"
        )
    return allow_all, frozenset(allowed)


def _allowed_origins() -> Tuple[bool, FrozenSet[str]]:
    # parse once per distinct setting value, so each warning is logged once
    global _cache_key, _cache_value
    key = tuple(settings.main.allowed_origins)
    with _lock:
        if key != _cache_key:
            _cache_value = parse_allowed_origins(list(key))
            _cache_key = key
        return _cache_value


def set_base_url_from_request(base_url: str) -> None:
    """Set ``settings.main.base_url`` from a request, when the user did not configure it.

    The origin check does not trust this value, because a client chooses the Host header
    it is based on.
    """
    with _lock:
        _base_urls_from_request.add(base_url)
        settings.main.base_url = base_url


def _base_url_origin() -> Optional[str]:
    base_url = settings.main.base_url
    with _lock:
        if not base_url or base_url in _base_urls_from_request:
            return None
    return normalize_origin(base_url)


def check_origin(
    origin: Optional[str],
    host: Optional[str],
    *,
    scheme: Optional[str] = None,
    forwarded_proto: Optional[str] = None,
    forwarded_host: Optional[str] = None,
    forwarded_port: Optional[str] = None,
) -> bool:
    """Return True when a kernel websocket handshake with these headers may continue."""
    allow_all, allowed_origins = _allowed_origins()
    return is_origin_allowed(
        origin,
        host,
        _base_url_origin(),
        allowed_origins,
        allow_all=allow_all,
        scheme=scheme,
        forwarded_proto=forwarded_proto,
        forwarded_host=forwarded_host,
        forwarded_port=forwarded_port,
    )
