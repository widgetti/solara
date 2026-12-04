"""Serve file-backed ipyvue Template and VueComponent sources over HTTP.

When enabled via ``SOLARA_SERVER_VUE_TEMPLATES_HTTP=1``, Solara creates and
updates file-backed ``ipyvue.Template`` and ``ipyvue.VueComponent`` widgets with
a content-addressed URL ``/_solara/vue-template/<sha256[:32]>.vue`` instead of
sending every static ``.vue`` template and file-backed ``solara.Style(Path)``
payload inline over the WebSocket on every page load. Browsers fetch the URL
over HTTP/2 and cache it permanently via ``Cache-Control: max-age=31536000, immutable``.

Only file-backed (shareable) sources with ``source_path`` enter this process-wide
HTTP store; dynamic or session-specific strings stay on the private WebSocket comm.
If an HTTP fetch fails (for example during a rolling deploy or after LRU eviction),
the frontend requests an inline fallback over the widget comm and Solara's
stateless ``on_msg`` handler restores the inline source on the widget.
"""

import hashlib
import logging
import re
import threading
from collections import OrderedDict
from typing import Any, Dict, Optional, Tuple

import ipyvue

from . import compression, settings

logger = logging.getLogger("solara.server.vue_templates")

_FILENAME_RE = re.compile(r"^([0-9a-f]{32})\.vue$")

# Templates smaller than this stay inline: the URL + HTTP overhead would cost
# more than the raw text over the existing WebSocket.
MIN_TEMPLATE_BYTES = 256
MAX_TEMPLATE_BYTES = 8 * 1024 * 1024
MAX_TEMPLATES = 4096
MAX_CACHE_BYTES = 64 * 1024 * 1024
# Match SolaraGZipMiddleware(minimum_size=1000) so pre-compressed responses
# are never re-compressed on every request by middleware.
MIN_COMPRESS_BYTES = 1000

_lock = threading.Lock()
_templates: "OrderedDict[str, bytes]" = OrderedDict()
_template_bytes = 0
_compressed: "OrderedDict[Tuple[str, str], bytes]" = OrderedDict()
_compressed_bytes = 0
_key_locks: Dict[Tuple[str, str], threading.Lock] = {}


def clear() -> None:
    """Clear all stored templates and compressed variants (mainly for tests)."""
    global _template_bytes, _compressed_bytes
    with _lock:
        _templates.clear()
        _template_bytes = 0
        _compressed.clear()
        _compressed_bytes = 0
        _key_locks.clear()


def _drop_compressed_for_sha(sha: str) -> None:
    global _compressed_bytes
    for enc in ("br", "gzip"):
        old = _compressed.pop((sha, enc), None)
        if old is not None:
            _compressed_bytes -= len(old)


def register_template(content: str, source_path: Optional[str] = None) -> Optional[str]:
    """Store a file-backed template under its content hash and return its HTTP URL.

    Returns ``None`` (keeping the source inline on the WebSocket comm) when
    ``source_path`` is ``None`` (session-specific / dynamic strings) or when
    the encoded payload is outside ``[MIN_TEMPLATE_BYTES, MAX_TEMPLATE_BYTES]``.
    """
    global _template_bytes
    if source_path is None:
        return None
    raw = content.encode("utf-8")
    size = len(raw)
    if size < MIN_TEMPLATE_BYTES or size > MAX_TEMPLATE_BYTES:
        return None

    sha = hashlib.sha256(raw).hexdigest()[:32]
    with _lock:
        if sha in _templates:
            _templates.move_to_end(sha)
        else:
            _templates[sha] = raw
            _template_bytes += size
            while (len(_templates) > MAX_TEMPLATES or _template_bytes > MAX_CACHE_BYTES) and len(_templates) > 1:
                evicted_sha, evicted_raw = _templates.popitem(last=False)
                _template_bytes -= len(evicted_raw)
                _drop_compressed_for_sha(evicted_sha)

    root_path = (settings.main.root_path or "").rstrip("/")
    return f"{root_path}/_solara/vue-template/{sha}.vue"


def lookup_template(filename: str) -> Optional[Tuple[str, bytes]]:
    """Return ``(sha, raw_bytes)`` for a valid registered filename, or ``None``."""
    match = _FILENAME_RE.match(filename)
    if match is None:
        return None
    sha = match.group(1)
    with _lock:
        raw = _templates.get(sha)
        if raw is None:
            return None
        _templates.move_to_end(sha)
    return sha, raw


def get_cached_compressed(sha: str, encoding: str) -> Optional[bytes]:
    """Fast-path cache check for an already compressed variant."""
    key = (sha, encoding)
    with _lock:
        cached = _compressed.get(key)
        if cached is not None:
            _compressed.move_to_end(key)
        return cached


def compress_and_cache(sha: str, raw: bytes, encoding: str) -> bytes:
    """Compress ``raw`` with ``encoding`` once per key and store in the bounded LRU."""
    global _compressed_bytes
    key = (sha, encoding)
    with _lock:
        cached = _compressed.get(key)
        if cached is not None:
            _compressed.move_to_end(key)
            return cached
        key_lock = _key_locks.setdefault(key, threading.Lock())

    with key_lock:
        with _lock:
            cached = _compressed.get(key)
            if cached is not None:
                _compressed.move_to_end(key)
                return cached
        try:
            data = compression.compress_bytes(raw, encoding)
            data_size = len(data)
            if data_size <= MAX_CACHE_BYTES:
                with _lock:
                    if sha in _templates:
                        old = _compressed.pop(key, None)
                        if old is not None:
                            _compressed_bytes -= len(old)
                        _compressed[key] = data
                        _compressed_bytes += data_size
                        while _compressed_bytes > MAX_CACHE_BYTES and len(_compressed) > 1:
                            _, evicted = _compressed.popitem(last=False)
                            _compressed_bytes -= len(evicted)
        finally:
            with _lock:
                if _key_locks.get(key) is key_lock:
                    del _key_locks[key]
    return data


def etag_matches(if_none_match: Optional[str], etag: str) -> bool:
    """RFC 9110 weak ETag comparison for If-None-Match headers."""
    if not if_none_match:
        return False
    target = etag[2:] if etag.startswith("W/") else etag
    for raw_tag in if_none_match.split(","):
        tag = raw_tag.strip()
        if tag == "*":
            return True
        if tag.startswith("W/"):
            tag = tag[2:]
        if tag == target:
            return True
    return False


def prepare_template_response(
    filename: str,
    accept_encoding: str = "",
    if_none_match: Optional[str] = None,
    *,
    strict_gzip_q: bool = False,
) -> Optional[Tuple[int, Optional[bytes], Dict[str, str], Optional[Tuple[str, bytes, str]]]]:
    """Resolve lookup, headers, and 304 validation without running cold compression.

    Returns ``None`` on 404, or ``(status, body, headers, pending_compression)``.
    When ``pending_compression`` is not ``None``, it is ``(sha, raw, encoding)``
    so async servers can run :func:`compress_and_cache` off the event loop.
    """
    entry = lookup_template(filename)
    if entry is None:
        return None
    sha, raw = entry

    visibility = "private" if settings.oauth.private else "public"
    headers: Dict[str, str] = {
        "Content-Type": "text/plain; charset=utf-8",
        "Cache-Control": f"{visibility}, max-age=31536000, immutable",
        "X-Content-Type-Options": "nosniff",
        "ETag": f'"{sha}"',
    }

    encoding: Optional[str] = None
    if settings.server.http_gzip and len(raw) >= MIN_COMPRESS_BYTES:
        headers["Vary"] = "Accept-Encoding"
        encoding = compression.choose_encoding(accept_encoding, strict_gzip_q=strict_gzip_q)
        if encoding is not None:
            headers["Content-Encoding"] = encoding
            headers["ETag"] = f'W/"{sha}"'

    # Check conditional validators before doing any compression work.
    if etag_matches(if_none_match, headers["ETag"]):
        not_modified_headers = {k: v for k, v in headers.items() if k in ("Cache-Control", "ETag", "Vary")}
        return 304, b"", not_modified_headers, None

    if encoding is not None:
        cached = get_cached_compressed(sha, encoding)
        if cached is not None:
            return 200, cached, headers, None
        return 200, None, headers, (sha, raw, encoding)

    return 200, raw, headers, None


def get_template_response(
    filename: str,
    accept_encoding: str = "",
    *,
    strict_gzip_q: bool = False,
) -> Optional[Tuple[bytes, Dict[str, str]]]:
    """Return ``(body_bytes, headers)`` for a content-addressed template filename, or ``None``."""
    prepared = prepare_template_response(filename, accept_encoding, strict_gzip_q=strict_gzip_q)
    if prepared is None:
        return None
    _, body, headers, pending = prepared
    if pending is not None:
        sha, raw, encoding = pending
        body = compress_and_cache(sha, raw, encoding)
    assert body is not None
    return body, headers


def ipyvue_supports_http_templates() -> bool:
    """Return True when the installed ipyvue exposes template_url and component_url traits."""
    return "template_url" in ipyvue.Template.class_traits() and "component_url" in ipyvue.VueComponent.class_traits()


def is_enabled() -> bool:
    """Return True when HTTP Vue template delivery is enabled and supported by ipyvue."""
    return bool(settings.server.vue_templates_http) and ipyvue_supports_http_templates()


def warn_if_unsupported() -> bool:
    """Log a warning when HTTP Vue template delivery is enabled on an unsupported ipyvue."""
    if not ipyvue_supports_http_templates():
        logger.warning(
            "SOLARA_SERVER_VUE_TEMPLATES_HTTP is enabled, but the installed ipyvue does not support template_url/component_url; keeping inline templates."
        )
        return False
    return True


def _handle_template_fallback(widget: Any, content: Any, buffers: Any) -> None:
    if not isinstance(content, dict) or content.get("event") != "template_fallback":
        return
    if widget.template is not None:
        return
    url = content.get("url")
    if not url or url != widget.template_url:
        return
    state = getattr(widget, "_solara_inline_state", None)
    if state is not None and state[0] == url:
        widget.template = state[1]


def _handle_component_fallback(widget: Any, content: Any, buffers: Any) -> None:
    if not isinstance(content, dict) or content.get("event") != "component_fallback":
        return
    if widget.component is not None:
        return
    url = content.get("url")
    if not url or url != widget.component_url:
        return
    state = getattr(widget, "_solara_inline_state", None)
    if state is not None and state[0] == url:
        widget.component = state[1]


def _ensure_fallback_handler(widget: Any, handler: Any) -> None:
    if not getattr(widget, "_solara_fallback_registered", False):
        widget.on_msg(handler)
        widget._solara_fallback_registered = True


def create_template(
    content: str,
    *,
    source_path: Optional[str] = None,
    **extra_kwargs: Any,
) -> ipyvue.Template:
    """Create an ipyvue.Template, using template_url when HTTP delivery is enabled."""
    url = register_template(content, source_path=source_path) if is_enabled() else None
    if url is not None:
        widget = ipyvue.Template(template=None, template_url=url, **extra_kwargs)
        widget._solara_inline_state = (url, content)
        _ensure_fallback_handler(widget, _handle_template_fallback)
        return widget
    return ipyvue.Template(template=content, **extra_kwargs)


def update_template(
    widget: ipyvue.Template,
    content: str,
    *,
    source_path: Optional[str] = None,
) -> None:
    """Update an existing ipyvue.Template via template_url when enabled, or inline."""
    if getattr(widget, "esm_module", None):
        widget.template = content
        return
    url = register_template(content, source_path=source_path) if is_enabled() else None
    if url is not None:
        state = getattr(widget, "_solara_inline_state", None)
        if url == widget.template_url and state == (url, content) and widget.template in (None, content):
            # Preserve inline fallback text if a repeat read sees identical content.
            return
        widget._solara_inline_state = (url, content)
        _ensure_fallback_handler(widget, _handle_template_fallback)
        with widget.hold_sync():
            widget.template = None
            widget.template_url = url
        return
    widget._solara_inline_state = None
    with widget.hold_sync():
        if "template_url" in widget.traits():
            widget.template_url = None
        widget.template = content


def create_component(
    name: str,
    content: str,
    *,
    source_path: Optional[str] = None,
    **extra_kwargs: Any,
) -> ipyvue.VueComponent:
    """Create an ipyvue.VueComponent, using component_url when HTTP delivery is enabled."""
    url = register_template(content, source_path=source_path) if is_enabled() else None
    if url is not None:
        widget = ipyvue.VueComponent(name=name, component=None, component_url=url, **extra_kwargs)
        widget._solara_inline_state = (url, content)
        _ensure_fallback_handler(widget, _handle_component_fallback)
        return widget
    return ipyvue.VueComponent(name=name, component=content, **extra_kwargs)


def update_component(
    widget: ipyvue.VueComponent,
    content: str,
    *,
    source_path: Optional[str] = None,
    source_url: Optional[str] = None,
) -> None:
    """Update an existing ipyvue.VueComponent via component_url when enabled, or inline."""
    has_source_url = "source_url" in widget.traits()
    url = register_template(content, source_path=source_path) if is_enabled() else None
    if url is not None:
        state = getattr(widget, "_solara_inline_state", None)
        if url == widget.component_url and state == (url, content) and widget.component in (None, content):
            if has_source_url and source_url is not None:
                widget.source_url = source_url
            return
        widget._solara_inline_state = (url, content)
        _ensure_fallback_handler(widget, _handle_component_fallback)
        with widget.hold_sync():
            if has_source_url and source_url is not None:
                widget.source_url = source_url
            widget.component = None
            widget.component_url = url
        return
    widget._solara_inline_state = None
    with widget.hold_sync():
        if has_source_url and source_url is not None:
            widget.source_url = source_url
        if "component_url" in widget.traits():
            widget.component_url = None
        widget.component = content
