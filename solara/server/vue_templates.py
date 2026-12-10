"""Serve file-backed ipyvue Template and VueComponent sources over HTTP.

When enabled via ``SOLARA_SERVER_VUE_TEMPLATES_HTTP=1``, Solara creates and
updates file-backed ``ipyvue.Template`` and ``ipyvue.VueComponent`` widgets with
an HMAC-signed path URL ``/_solara/vue-template/<root>/<relpath>?v=<sha>&sig=<hmac>``
instead of sending every static ``.vue`` template and file-backed
``solara.Style(Path)`` payload inline over the WebSocket on every page load.

Because the URL carries both the path under an allowlisted root (the running
Solara app directory or an installed Python package) and an HMAC signature over
``(relpath, sha)``, any cold worker process sharing the signing secret verifies
the signature in constant time before touching ``sys.meta_path`` or the
filesystem, then resolves and serves the file directly from disk without sticky
HTTP routing or startup pre-registration. When ``?v=`` matches the file's
content hash, responses carry ``Cache-Control: max-age=31536000, immutable``;
on a version mismatch (such as during a rolling deploy), responses carry
``Cache-Control: no-store`` so caches never store stale content under a newer
hash.

Only file-backed sources under allowlisted roots with ``.vue`` (or ``.css`` for
``solara.Style(Path)``) extensions use HTTP delivery; dynamic strings and files
outside allowlisted roots stay on the private WebSocket comm.
"""

import hashlib
import hmac
import logging
import os
import re
import secrets
import sys
import threading
import urllib.parse
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

import ipyvue

from . import compression, settings

logger = logging.getLogger("solara.server.vue_templates")

_TOP_PKG_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_APP_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_ALLOWED_EXTENSIONS = (".vue", ".css")
_HMAC_KEY_SALT = b"solara-vue-template-key:v1"
_HMAC_DOMAIN = b"solara-vue-template:v1\x00"
_HMAC_HEX_LEN = 32
_EPHEMERAL_SECRET_KEY = secrets.token_bytes(32)

# Templates smaller than this stay inline: the URL + HTTP overhead would cost
# more than the raw text over the existing WebSocket.
MIN_TEMPLATE_BYTES = 256
MAX_TEMPLATE_BYTES = 8 * 1024 * 1024
MAX_TEMPLATES = 4096
MAX_CACHE_BYTES = 64 * 1024 * 1024
# Match SolaraGZipMiddleware(minimum_size=1000) so pre-compressed responses
# are never re-compressed on every request by middleware.
MIN_COMPRESS_BYTES = 1000


class _CacheEntry(NamedTuple):
    sha: str
    raw: bytes
    abs_path: Path
    mtime_ns: int
    size: int


_lock = threading.Lock()
_templates: "OrderedDict[str, _CacheEntry]" = OrderedDict()
_template_bytes = 0
_compressed: "OrderedDict[Tuple[str, str], bytes]" = OrderedDict()
_compressed_bytes = 0
_key_locks: Dict[Tuple[str, str], threading.Lock] = {}
_path_map_cache: "OrderedDict[Tuple[str, bool], Optional[Tuple[str, Path]]]" = OrderedDict()


def clear() -> None:
    """Clear all cached templates, compressed variants, and path mappings (mainly for tests)."""
    global _template_bytes, _compressed_bytes
    with _lock:
        _templates.clear()
        _template_bytes = 0
        _compressed.clear()
        _compressed_bytes = 0
        _key_locks.clear()
        _path_map_cache.clear()


def _is_relative_to(path: Path, base: Path) -> bool:
    """Python 3.8-compatible Path.is_relative_to."""
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


def _has_invalid_rel_parts(parts: Tuple[str, ...]) -> bool:
    if not parts:
        return True
    for part in parts:
        if not part or part in (".", "..") or part.startswith(".") or "\\" in part or "\x00" in part or ":" in part:
            return True
    return False


def _drop_compressed_for_sha_locked(sha: str) -> None:
    global _compressed_bytes
    if any(entry.sha == sha for entry in _templates.values()):
        return
    for enc in ("br", "gzip"):
        old = _compressed.pop((sha, enc), None)
        if old is not None:
            _compressed_bytes -= len(old)


def _store_entry(rel_key: str, entry: _CacheEntry) -> None:
    global _template_bytes
    size = len(entry.raw)
    with _lock:
        old = _templates.pop(rel_key, None)
        if old is not None:
            _template_bytes -= len(old.raw)
            if old.sha != entry.sha:
                _drop_compressed_for_sha_locked(old.sha)
        _templates[rel_key] = entry
        _template_bytes += size
        while (len(_templates) > MAX_TEMPLATES or _template_bytes > MAX_CACHE_BYTES) and len(_templates) > 1:
            _, evicted = _templates.popitem(last=False)
            _template_bytes -= len(evicted.raw)
            _drop_compressed_for_sha_locked(evicted.sha)


def _evict_entry(rel_key: str) -> None:
    global _template_bytes
    with _lock:
        old = _templates.pop(rel_key, None)
        if old is not None:
            _template_bytes -= len(old.raw)
            _drop_compressed_for_sha_locked(old.sha)


def _derive_signing_key(raw_key: bytes) -> bytes:
    """Derive a template-specific signing subkey via HKDF-Extract (RFC 5869).

    Using ``_HMAC_KEY_SALT`` as the HMAC key and ``raw_key`` as the message
    ensures that other HMAC(raw_key, ...) callers (such as
    ``solara.state.envelope.session_hmac``) cannot act as a signing oracle
    for template URLs or recover the derived subkey.
    """
    return hmac.new(_HMAC_KEY_SALT, raw_key, hashlib.sha256).digest()


def _signing_keys() -> Tuple[List[bytes], bool]:
    """Return ``(derived_keys, is_configured)`` (sign with keys[0], verify against any).

    Rejects the default placeholder ``"change me"`` everywhere and includes both
    valid ``SOLARA_STATE_SECRET_KEYS`` (preferred for signing) and a non-default
    ``SOLARA_SESSION_SECRET_KEY`` so rolling deployments switching between them
    keep verifying in-flight URLs.
    """
    raw_keys: List[bytes] = []
    for k in settings.state.secret_key_list():
        if k and k != settings.SESSION_SECRET_KEY_DEFAULT:
            encoded = k.encode("utf-8")
            if encoded not in raw_keys:
                raw_keys.append(encoded)
    session_key = settings.session.secret_key
    if session_key and session_key != settings.SESSION_SECRET_KEY_DEFAULT:
        encoded = session_key.encode("utf-8")
        if encoded not in raw_keys:
            raw_keys.append(encoded)
    if raw_keys:
        return [_derive_signing_key(k) for k in raw_keys], True
    return [_derive_signing_key(_EPHEMERAL_SECRET_KEY)], False


def sign_template_url(rel_key: str, version: str) -> str:
    """Compute a domain-separated 128-bit HMAC-SHA256 hex signature for ``(rel_key, version)``."""
    keys, _ = _signing_keys()
    payload = _HMAC_DOMAIN + rel_key.encode("utf-8") + b"\x00" + version.encode("utf-8")
    return hmac.new(keys[0], payload, hashlib.sha256).hexdigest()[:_HMAC_HEX_LEN]


def verify_template_signature(rel_key: str, version: Optional[str], sig: Optional[str]) -> bool:
    """Constant-time verification of a template URL HMAC against all active signing keys."""
    if not rel_key or not version or not sig:
        return False
    if len(sig) != _HMAC_HEX_LEN or not sig.isascii():
        return False
    if "\x00" in rel_key or "\x00" in version:
        return False
    try:
        sig_bytes = sig.encode("ascii")
        payload = _HMAC_DOMAIN + rel_key.encode("utf-8") + b"\x00" + version.encode("utf-8")
    except UnicodeEncodeError:
        return False
    keys, _ = _signing_keys()
    matched = False
    for key in keys:
        expected = hmac.new(key, payload, hashlib.sha256).hexdigest()[:_HMAC_HEX_LEN].encode("ascii")
        matched |= hmac.compare_digest(expected, sig_bytes)
    return matched


def _cold_find_spec(top_pkg: str) -> Any:
    """Find a top-level package spec via sys.meta_path without consulting sys.modules."""
    for finder in list(sys.meta_path):
        find_spec = getattr(finder, "find_spec", None)
        if find_spec is None:
            continue
        try:
            spec = find_spec(top_pkg, None)
        except Exception:
            continue
        if spec is not None:
            return spec
    return None


def _resolve_pkg_roots(top_pkg: str) -> List[Path]:
    """Return cold-discoverable package directories for a top-level regular package without executing code."""
    if not _TOP_PKG_RE.match(top_pkg):
        return []
    # Always inspect sys.meta_path finders rather than sys.modules[top_pkg].__path__ so warm
    # and cold workers resolve the exact same roots even when a package mutates __path__ at
    # import time. Single-segment find_spec never imports or executes package code, and
    # requiring spec.origin excludes arbitrary PEP 420 namespace folders on sys.path.
    spec = _cold_find_spec(top_pkg)
    if spec is None or spec.origin is None or not spec.submodule_search_locations:
        return []
    roots: List[Path] = []
    for p in spec.submodule_search_locations:
        try:
            roots.append(Path(p).resolve())
        except (OSError, RuntimeError):
            continue
    return roots


def _get_app_roots() -> Tuple[Optional[Path], Dict[str, Path]]:
    """Return (default_app_root, named_app_roots) from solara.server.app.apps."""
    # Lazy import: solara.server.app imports patch, which imports this module.
    appmod = sys.modules.get("solara.server.app")
    if appmod is None:
        return None, {}
    default_root: Optional[Path] = None
    named: Dict[str, Path] = {}
    for app_name, app_script in list(appmod.apps.items()):
        directory = getattr(app_script, "directory", None)
        if directory is None:
            continue
        try:
            resolved = Path(directory).resolve()
        except (OSError, RuntimeError):
            continue
        if app_name == "__default__":
            default_root = resolved
        elif _APP_NAME_RE.match(app_name) and not app_name.startswith("."):
            named[app_name] = resolved
    return default_root, named


def resolve_rel_key(rel_key: str) -> Optional[Path]:
    """Resolve a URL relative key to an allowlisted .vue or .css file on disk."""
    if not rel_key or rel_key.startswith("/") or "\\" in rel_key or "\x00" in rel_key:
        return None
    parts = rel_key.split("/")
    if len(parts) < 2:
        return None

    namespace = parts[0]
    roots: List[Path] = []
    if namespace == "app":
        rel_parts = tuple(parts[1:])
        default_root, _ = _get_app_roots()
        if default_root is not None:
            roots = [default_root]
    elif namespace == "apps":
        if len(parts) < 3:
            return None
        app_name = parts[1]
        if app_name == "__default__" or not _APP_NAME_RE.match(app_name) or app_name.startswith("."):
            return None
        rel_parts = tuple(parts[2:])
        _, named_roots = _get_app_roots()
        root = named_roots.get(app_name)
        if root is not None:
            roots = [root]
    elif namespace == "pkg":
        if len(parts) < 3:
            return None
        top_pkg = parts[1]
        rel_parts = tuple(parts[2:])
        roots = _resolve_pkg_roots(top_pkg)
    else:
        return None

    if not roots or _has_invalid_rel_parts(rel_parts):
        return None

    expected_ext = os.path.splitext(rel_parts[-1])[1].lower()
    if expected_ext not in _ALLOWED_EXTENSIONS:
        return None

    for root in roots:
        candidate = root.joinpath(*rel_parts)
        try:
            resolved = candidate.resolve()
        except (OSError, RuntimeError):
            continue
        if not _is_relative_to(resolved, root):
            continue
        resolved_rel = resolved.relative_to(root)
        if _has_invalid_rel_parts(resolved_rel.parts):
            continue
        if resolved.suffix.lower() != expected_ext:
            continue
        try:
            if resolved.is_file():
                return resolved
        except OSError:
            continue
    return None


def _compute_path_to_rel_key(source_path: str, *, is_style: bool = False) -> Optional[Tuple[str, Path]]:
    """Map an on-disk source_path to its canonical allowlisted rel_key and resolved Path."""
    try:
        resolved = Path(source_path).resolve()
    except (OSError, RuntimeError):
        return None
    expected_ext = ".css" if is_style else ".vue"
    if resolved.suffix.lower() != expected_ext:
        return None
    try:
        if not resolved.is_file():
            return None
    except OSError:
        return None

    candidates: List[Tuple[int, str]] = []

    default_root, named_roots = _get_app_roots()
    if default_root is not None and _is_relative_to(resolved, default_root):
        rel = resolved.relative_to(default_root)
        if not _has_invalid_rel_parts(rel.parts):
            rel_key = "app/" + rel.as_posix()
            if resolve_rel_key(rel_key) == resolved:
                return rel_key, resolved

    for app_name in sorted(named_roots):
        root = named_roots[app_name]
        if _is_relative_to(resolved, root):
            rel = resolved.relative_to(root)
            if not _has_invalid_rel_parts(rel.parts):
                rel_key = f"apps/{app_name}/" + rel.as_posix()
                if resolve_rel_key(rel_key) == resolved:
                    return rel_key, resolved

    for mod_name, mod in list(sys.modules.items()):
        if "." in mod_name or not _TOP_PKG_RE.match(mod_name):
            continue
        try:
            mod_path = getattr(mod, "__path__", None)
            mod_file = getattr(mod, "__file__", None)
        except Exception:
            continue
        if not mod_path or mod_file is None:
            continue
        for p in mod_path:
            try:
                root = Path(p).resolve()
            except (OSError, RuntimeError):
                continue
            if _is_relative_to(resolved, root):
                rel = resolved.relative_to(root)
                if not _has_invalid_rel_parts(rel.parts):
                    candidates.append((len(root.parts), f"pkg/{mod_name}/" + rel.as_posix()))

    # Prefer the most specific (deepest) package root, and confirm cold-worker round-trip resolution.
    candidates.sort(key=lambda item: (-item[0], item[1]))
    for _, rel_key in candidates:
        if resolve_rel_key(rel_key) == resolved:
            return rel_key, resolved
    logger.debug("Vue template %r is outside allowlisted HTTP roots; falling back to inline WebSocket delivery.", source_path)
    return None


def _path_to_rel_key(source_path: str, *, is_style: bool = False) -> Optional[Tuple[str, Path]]:
    """Map source_path to its allowlisted rel_key, memoized in production mode."""
    if settings.main.mode != "production":
        return _compute_path_to_rel_key(source_path, is_style=is_style)

    cache_key = (source_path, is_style)
    with _lock:
        if cache_key in _path_map_cache:
            _path_map_cache.move_to_end(cache_key)
            return _path_map_cache[cache_key]

    result = _compute_path_to_rel_key(source_path, is_style=is_style)
    if result is not None or any(_get_app_roots()):
        with _lock:
            _path_map_cache[cache_key] = result
            _path_map_cache.move_to_end(cache_key)
            while len(_path_map_cache) > MAX_TEMPLATES:
                _path_map_cache.popitem(last=False)
    return result


def _encode_rel_key(rel_key: str) -> str:
    return "/".join(urllib.parse.quote(part, safe="") for part in rel_key.split("/"))


def _read_template_from_path(resolved: Path) -> Optional[_CacheEntry]:
    try:
        st = resolved.stat()
    except OSError:
        return None
    if st.st_size > MAX_TEMPLATE_BYTES:
        return None
    try:
        text = resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None

    if resolved.suffix.lower() == ".css":
        # Lazy import: solara.components.style imports solara.server.vue_templates.
        from ..components.style import _hash_and_build_style_template

        _, content = _hash_and_build_style_template(text)
    else:
        content = text

    raw = content.encode("utf-8")
    if len(raw) > MAX_TEMPLATE_BYTES:
        return None
    sha = hashlib.sha256(raw).hexdigest()[:32]
    return _CacheEntry(sha=sha, raw=raw, abs_path=resolved, mtime_ns=st.st_mtime_ns, size=st.st_size)


def register_template(
    content: str,
    source_path: Optional[str] = None,
    *,
    is_style: bool = False,
) -> Optional[str]:
    """Cache a file-backed template under its allowlisted path and return its versioned HTTP URL.

    Returns ``None`` (keeping the source inline on the WebSocket comm) when
    ``source_path`` is ``None`` (dynamic strings), outside allowlisted roots,
    or outside ``[MIN_TEMPLATE_BYTES, MAX_TEMPLATE_BYTES]``.
    """
    if source_path is None:
        return None
    raw = content.encode("utf-8")
    size = len(raw)
    if size < MIN_TEMPLATE_BYTES or size > MAX_TEMPLATE_BYTES:
        return None

    mapped = _path_to_rel_key(source_path, is_style=is_style)
    if mapped is None:
        return None
    rel_key, resolved = mapped

    try:
        st = resolved.stat()
    except OSError:
        return None

    sha = hashlib.sha256(raw).hexdigest()[:32]
    _store_entry(rel_key, _CacheEntry(sha=sha, raw=raw, abs_path=resolved, mtime_ns=st.st_mtime_ns, size=st.st_size))

    # Lazy import: solara.server.server imports app, which imports patch, which imports this module.
    from . import server

    # SOLARA_ROOT_PATH, else the root path of the current kernel session, else "".
    root_path = server.get_root_path()
    sig = sign_template_url(rel_key, sha)
    return f"{root_path}/_solara/vue-template/{_encode_rel_key(rel_key)}?v={sha}&sig={sig}"


def get_cached_entry(rel_key: str) -> Optional[Tuple[str, bytes]]:
    """Fast production-mode RAM lookup without touching the filesystem."""
    if not settings.server.vue_templates_http or settings.main.mode != "production":
        return None
    with _lock:
        entry = _templates.get(rel_key)
        if entry is None:
            return None
        _templates.move_to_end(rel_key)
        return entry.sha, entry.raw


def lookup_template(rel_key: str) -> Optional[Tuple[str, bytes]]:
    """Return ``(sha, raw_bytes)`` for an allowlisted template key, reading from disk on a cold miss."""
    if not settings.server.vue_templates_http:
        return None
    in_production = settings.main.mode == "production"
    with _lock:
        cached = _templates.get(rel_key)
        if cached is not None:
            _templates.move_to_end(rel_key)

    if cached is not None:
        if in_production:
            return cached.sha, cached.raw
        # Dev mode: re-verify file still resolves and check mtime/size for hot edits.
        resolved = resolve_rel_key(rel_key)
        if resolved is None:
            _evict_entry(rel_key)
            return None
        try:
            st = resolved.stat()
        except OSError:
            _evict_entry(rel_key)
            return None
        if resolved == cached.abs_path and st.st_mtime_ns == cached.mtime_ns and st.st_size == cached.size:
            return cached.sha, cached.raw
        reloaded = _read_template_from_path(resolved)
        if reloaded is None:
            _evict_entry(rel_key)
            return None
        _store_entry(rel_key, reloaded)
        return reloaded.sha, reloaded.raw

    resolved = resolve_rel_key(rel_key)
    if resolved is None:
        return None
    loaded = _read_template_from_path(resolved)
    if loaded is None:
        return None
    _store_entry(rel_key, loaded)
    return loaded.sha, loaded.raw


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
                    if any(entry.sha == sha for entry in _templates.values()):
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


def _prepare_response_for_entry(
    sha: str,
    raw: bytes,
    accept_encoding: str = "",
    if_none_match: Optional[str] = None,
    *,
    version: Optional[str] = None,
    strict_gzip_q: bool = False,
) -> Tuple[int, Optional[bytes], Dict[str, str], Optional[Tuple[str, bytes, str]]]:
    visibility = "private" if settings.oauth.private else "public"
    version_mismatch = version is not None and version != sha
    if version == sha:
        cache_control = f"{visibility}, max-age=31536000, immutable"
    elif version is None:
        cache_control = f"{visibility}, no-cache"
    else:
        # Rolling-deploy or stale-URL mismatch: serve without allowing any cache to store it.
        cache_control = "no-store"

    headers: Dict[str, str] = {
        "Content-Type": "text/plain; charset=utf-8",
        "Cache-Control": cache_control,
        "X-Content-Type-Options": "nosniff",
    }
    if not version_mismatch:
        headers["ETag"] = f'"{sha}"'

    encoding: Optional[str] = None
    if settings.server.http_gzip and len(raw) >= MIN_COMPRESS_BYTES:
        headers["Vary"] = "Accept-Encoding"
        encoding = compression.choose_encoding(accept_encoding, strict_gzip_q=strict_gzip_q)
        if encoding is not None:
            headers["Content-Encoding"] = encoding
            if not version_mismatch:
                headers["ETag"] = f'W/"{sha}"'

    # Check conditional validators before doing any compression work.
    if not version_mismatch and etag_matches(if_none_match, headers["ETag"]):
        not_modified_headers = {k: v for k, v in headers.items() if k in ("Cache-Control", "ETag", "Vary")}
        return 304, b"", not_modified_headers, None

    if encoding is not None:
        cached = get_cached_compressed(sha, encoding)
        if cached is not None:
            return 200, cached, headers, None
        return 200, None, headers, (sha, raw, encoding)

    return 200, raw, headers, None


def prepare_cached_template_response(
    rel_key: str,
    accept_encoding: str = "",
    if_none_match: Optional[str] = None,
    *,
    version: Optional[str] = None,
    sig: Optional[str] = None,
    strict_gzip_q: bool = False,
    _verified: bool = False,
) -> Optional[Tuple[int, Optional[bytes], Dict[str, str], Optional[Tuple[str, bytes, str]]]]:
    """Production-mode RAM fast path for prepare_template_response (no disk I/O)."""
    if not settings.server.vue_templates_http:
        return None
    if not _verified and not verify_template_signature(rel_key, version, sig):
        return None
    cached = get_cached_entry(rel_key)
    if cached is None:
        return None
    sha, raw = cached
    return _prepare_response_for_entry(
        sha,
        raw,
        accept_encoding,
        if_none_match,
        version=version,
        strict_gzip_q=strict_gzip_q,
    )


def prepare_template_response(
    rel_key: str,
    accept_encoding: str = "",
    if_none_match: Optional[str] = None,
    *,
    version: Optional[str] = None,
    sig: Optional[str] = None,
    strict_gzip_q: bool = False,
    _verified: bool = False,
) -> Optional[Tuple[int, Optional[bytes], Dict[str, str], Optional[Tuple[str, bytes, str]]]]:
    """Resolve lookup, headers, and 304 validation without running cold compression.

    Verifies the HMAC ``sig`` over ``(rel_key, version)`` before touching
    ``sys.meta_path`` or the filesystem. Returns ``None`` on 404, or
    ``(status, body, headers, pending_compression)``. When ``pending_compression``
    is not ``None``, it is ``(sha, raw, encoding)`` so async servers can run
    :func:`compress_and_cache` off the event loop.
    """
    if not settings.server.vue_templates_http:
        return None
    if not _verified and not verify_template_signature(rel_key, version, sig):
        return None
    entry = lookup_template(rel_key)
    if entry is None:
        return None
    sha, raw = entry
    return _prepare_response_for_entry(
        sha,
        raw,
        accept_encoding,
        if_none_match,
        version=version,
        strict_gzip_q=strict_gzip_q,
    )


def get_template_response(
    rel_key: str,
    accept_encoding: str = "",
    *,
    version: Optional[str] = None,
    sig: Optional[str] = None,
    strict_gzip_q: bool = False,
) -> Optional[Tuple[bytes, Dict[str, str]]]:
    """Return ``(body_bytes, headers)`` for an allowlisted signed template path, or ``None``."""
    prepared = prepare_template_response(
        rel_key,
        accept_encoding,
        version=version,
        sig=sig,
        strict_gzip_q=strict_gzip_q,
    )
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
    """Log a warning when HTTP Vue template delivery is unsupported or lacks a shared signing key."""
    if not ipyvue_supports_http_templates():
        logger.warning(
            "SOLARA_SERVER_VUE_TEMPLATES_HTTP is enabled, but the installed ipyvue does not support template_url/component_url; keeping inline templates."
        )
        return False
    _, has_configured_key = _signing_keys()
    if settings.main.mode == "production" and not has_configured_key:
        logger.warning(
            "SOLARA_SERVER_VUE_TEMPLATES_HTTP is enabled without SOLARA_STATE_SECRET_KEYS or SOLARA_SESSION_SECRET_KEY; "
            "using a per-process ephemeral HMAC key (multi-worker deployments must configure a shared secret)."
        )
    return True


def template_kwargs(
    content: str,
    *,
    source_path: Optional[str] = None,
    is_style: bool = False,
    **extra_kwargs: Any,
) -> Dict[str, Any]:
    """Return ipyvue.Template kwargs, using template_url when HTTP delivery is enabled."""
    url = register_template(content, source_path=source_path, is_style=is_style) if is_enabled() else None
    if url is not None:
        return {"template": None, "template_url": url, **extra_kwargs}
    return {"template": content, **extra_kwargs}


def create_template(
    content: str,
    *,
    source_path: Optional[str] = None,
    is_style: bool = False,
    **extra_kwargs: Any,
) -> ipyvue.Template:
    """Create an ipyvue.Template, using template_url when HTTP delivery is enabled."""
    return ipyvue.Template(**template_kwargs(content, source_path=source_path, is_style=is_style, **extra_kwargs))


def update_template(
    widget: ipyvue.Template,
    content: str,
    *,
    source_path: Optional[str] = None,
    is_style: bool = False,
) -> None:
    """Update an existing ipyvue.Template via template_url when enabled, or inline."""
    if getattr(widget, "esm_module", None):
        widget.template = content
        return
    url = register_template(content, source_path=source_path, is_style=is_style) if is_enabled() else None
    if url is not None:
        with widget.hold_sync():
            widget.template = None
            widget.template_url = url
        return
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
        return ipyvue.VueComponent(name=name, component=None, component_url=url, **extra_kwargs)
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
        with widget.hold_sync():
            if has_source_url and source_url is not None:
                widget.source_url = source_url
            widget.component = None
            widget.component_url = url
        return
    with widget.hold_sync():
        if has_source_url and source_url is not None:
            widget.source_url = source_url
        if "component_url" in widget.traits():
            widget.component_url = None
        widget.component = content
