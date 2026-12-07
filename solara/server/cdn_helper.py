import logging
import os
import pathlib
import secrets
import threading
import time
from contextlib import nullcontext
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests
import solara.settings
import solara.util
from solara.server import settings
from solara.server.utils import path_is_child_of

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore

try:
    from filelock import FileLock, Timeout as FileLockTimeout
except ModuleNotFoundError:
    FileLock = None  # type: ignore
    FileLockTimeout = OSError  # type: ignore

logger = logging.getLogger("Solara.cdn")

cdn_url_path = "_solara/cdn"

_CHUNK_SIZE = 64 * 1024
# Re-check total disk usage (including live temp files) while streaming a download
# so concurrent downloads cannot overshoot proxy_cache_max_size.
_STREAM_EVICT_STEP_BYTES = 1024 * 1024
# Hard wall-clock deadline for one upstream attempt, bounding slow-drip responses.
_MAX_DOWNLOAD_SECONDS = 60.0
# Minimum disk charge per cached file and per cached subdirectory, so empty/tiny
# files cannot bypass the total cache size limit or exhaust inodes.
_MIN_ENTRY_BYTES = 4096
# Fallback age threshold on platforms without fcntl (Windows), where open temp files
# also resist unlink via PermissionError.
_STALE_TMP_AGE_SECONDS = 120.0
# A browser sends more parallel requests on a page load than the cap on concurrent downloads
# allows, so a request waits this long for a free download slot before it fails.
_MAX_SLOT_WAIT_SECONDS = 30.0
_SLOT_POLL_SECONDS = 0.05
_TMP_DIR_NAME = ".solara-tmp"
_LOCK_FILE_NAME = ".cdn-cache.lock"
_RESERVED_ROOT_NAMES = {_TMP_DIR_NAME, _LOCK_FILE_NAME, ".solara-assets2"}

_fetch_locks_guard = threading.Lock()
_fetch_locks: Dict[str, threading.Lock] = {}

SAFE_CONTENT_TYPES: Dict[str, str] = {
    # JavaScript
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".cjs": "text/javascript; charset=utf-8",
    # Stylesheets
    ".css": "text/css; charset=utf-8",
    # JSON and source maps
    ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    # WebAssembly
    ".wasm": "application/wasm",
    # Fonts
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".eot": "application/vnd.ms-fontobject",
    # Raster images (SVG is excluded because it can run scripts)
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".ico": "image/x-icon",
    ".bmp": "image/bmp",
}
FALLBACK_CONTENT_TYPE = "text/plain; charset=utf-8"


class CdnError(Exception):
    pass


class CdnNotFoundError(CdnError, FileNotFoundError):
    pass


class CdnFileTooLargeError(CdnError):
    pass


def _normalize_request_path(path) -> str:
    return str(path).replace("\\", "/").lstrip("/")


def _is_package_entrypoint(path) -> bool:
    norm = _normalize_request_path(path)
    if norm.endswith("/"):
        return False
    parts = [p for p in norm.split("/") if p]
    if len(parts) == 1:
        return True
    if len(parts) == 2 and parts[0].startswith("@"):
        return True
    return False


def get_store_path(path) -> pathlib.Path:
    raw = str(path).replace("\\", "/")
    if raw.endswith("/"):
        raise CdnNotFoundError("Trailing slash paths are not supported")
    norm = raw.lstrip("/")
    parts = [p for p in norm.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts) or parts[0] in _RESERVED_ROOT_NAMES:
        raise PermissionError("Trying to access a reserved or invalid path in cache directory")
    if _is_package_entrypoint(norm):
        return pathlib.Path(norm) / "__main.js"
    return pathlib.Path(norm)


def get_content_type(path: str) -> str:
    if _is_package_entrypoint(path):
        return SAFE_CONTENT_TYPES[".js"]
    ext = os.path.splitext(_normalize_request_path(path))[1].lower()
    return SAFE_CONTENT_TYPES.get(ext, FALLBACK_CONTENT_TYPE)


def is_javascript_content_type(content_type: Optional[str]) -> bool:
    if not content_type:
        return False
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type in ("text/javascript", "application/javascript")


def get_security_headers(content_type: Optional[str] = None) -> Dict[str, str]:
    # JavaScript files may be loaded as Web Workers. In Chromium, plain
    # `Content-Security-Policy: sandbox` gives a worker an opaque ("null") origin,
    # which breaks same-origin fetch() calls inside the worker (e.g. for .wasm/.json).
    # `sandbox allow-same-origin` leaves out `allow-scripts`, so direct navigation
    # still cannot execute scripts, while workers keep the app origin.
    csp = "sandbox allow-same-origin" if is_javascript_content_type(content_type) else "sandbox"
    return {
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": csp,
    }


def get_max_file_size() -> int:
    size = solara.util.parse_size(str(settings.assets.proxy_cache_max_file_size))
    if size < 0:
        raise ValueError("proxy_cache_max_file_size must be non-negative")
    return size


def get_max_cache_size() -> int:
    size = solara.util.parse_size(str(settings.assets.proxy_cache_max_size))
    if size < 0:
        raise ValueError("proxy_cache_max_size must be non-negative")
    return size


def _effective_max_file_size() -> int:
    return min(get_max_file_size(), get_max_cache_size())


def _touch_atime(path: pathlib.Path) -> None:
    """Advance atime for LRU ordering without changing mtime (used by ETag and compress.py).

    A Python build that sets file times with microsecond resolution rounds mtime down by less
    than a microsecond on the first call.
    """
    try:
        st = os.stat(path)
        os.utime(path, ns=(time.time_ns(), st.st_mtime_ns))
    except OSError:
        pass


def _stream_fetch(url: str, write_chunk: Callable[[bytes], Any], reset: Callable[[], Any], max_bytes: int) -> int:
    # retry: a single failed attempt (the CDN rate-limiting CI runners, a network blip) used to
    # become a 500 for the browser, permanently breaking the widget for that page load, since
    # only a success is cached
    last_status = None
    for attempt in range(4):
        if attempt:
            time.sleep(2 ** (attempt - 1))  # 1, 2, 4 seconds
        reset()
        total = 0
        deadline = time.monotonic() + _MAX_DOWNLOAD_SECONDS
        try:
            with requests.get(url, timeout=10, stream=True) as response:
                if not response.ok:
                    last_status = response.status_code
                    logger.warning("Could not load URL: %r (status %s)", url, last_status)
                    if 400 <= last_status < 500 and last_status != 429:
                        break  # a permanent client error will not get better by retrying
                    continue
                # Do not trust Content-Length: enforce max_bytes while streaming actual bytes.
                for chunk in response.iter_content(chunk_size=_CHUNK_SIZE):
                    if not chunk:
                        continue
                    if time.monotonic() > deadline:
                        raise CdnError(f"URL {url!r} exceeded max download duration of {_MAX_DOWNLOAD_SECONDS}s")
                    total += len(chunk)
                    if total > max_bytes:
                        logger.warning("URL %r exceeded max file size of %d bytes", url, max_bytes)
                        raise CdnFileTooLargeError(f"URL {url!r} exceeded max file size of {max_bytes} bytes")
                    write_chunk(chunk)
                return total
        except CdnError:
            raise
        except requests.RequestException as e:
            logger.warning("Could not load URL: %r (%s)", url, e)
            continue
    if last_status == 404:
        raise CdnNotFoundError(f"Could not load URL: {url} (status 404)")
    raise CdnError(f"Could not load URL: {url} (last status: {last_status})")


def fetch_from_cdn(url) -> bytes:
    buf = bytearray()
    _stream_fetch(url, buf.extend, buf.clear, max_bytes=get_max_file_size())
    return bytes(buf)


_default_fetch_from_cdn = fetch_from_cdn


def _prune_empty_parents(path: pathlib.Path, stop_at: pathlib.Path) -> int:
    removed_dirs = 0
    try:
        stop_resolved = stop_at.resolve()
        parent = path.parent
        while parent != stop_at and parent.resolve() != stop_resolved:
            try:
                parent.rmdir()
                removed_dirs += 1
            except OSError:
                break
            parent = parent.parent
    except OSError:
        pass
    return removed_dirs


def _is_tmp_file_abandoned(file_path: str, st: os.stat_result) -> bool:
    """Verify whether a temp file has no live owner before reclaiming it.

    On POSIX, active downloads hold a non-blocking exclusive flock on their open file
    descriptor, which the kernel releases automatically on close or process crash.
    A file is reclaimed only when the flock can be acquired (no live writer).
    On platforms without fcntl (Windows), an active writer holds an open handle that
    prevents unlink, and we also require the mtime age threshold.
    """
    if fcntl is not None:
        try:
            fd = os.open(file_path, os.O_RDONLY)
        except OSError:
            return False
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            except OSError:
                return False
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            return True
        finally:
            os.close(fd)
    return (time.time() - st.st_mtime) >= _STALE_TMP_AGE_SECONDS


def _scan_and_clean_tmp_dir(base_cache_dir: pathlib.Path) -> Tuple[int, int]:
    """Reclaim abandoned temp files and return (live_tmp_count, live_tmp_bytes)."""
    tmp_dir = base_cache_dir / _TMP_DIR_NAME
    if not tmp_dir.is_dir():
        return 0, 0
    live_count = 0
    live_bytes = 0
    try:
        entries = list(os.scandir(tmp_dir))
    except OSError:
        return 0, 0
    for entry in entries:
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        if not entry.is_file(follow_symlinks=False):
            continue
        if _is_tmp_file_abandoned(entry.path, st):
            try:
                os.unlink(entry.path)
            except OSError:
                # Could not unlink (e.g. Windows open file): still count as live.
                live_count += 1
                live_bytes += max(st.st_size, _MIN_ENTRY_BYTES)
            continue
        live_count += 1
        live_bytes += max(st.st_size, _MIN_ENTRY_BYTES)
    return live_count, live_bytes


def _cache_lock(base_cache_dir: pathlib.Path) -> Any:
    if FileLock is not None:
        return FileLock(str(base_cache_dir / _LOCK_FILE_NAME), timeout=5)
    return nullcontext()


def evict_cache(base_cache_dir: pathlib.Path, keep_path: Optional[pathlib.Path] = None) -> int:
    max_size = get_max_cache_size()
    if not base_cache_dir.exists():
        return 0

    try:
        with _cache_lock(base_cache_dir):
            return _evict_cache_unlocked(base_cache_dir, max_size, keep_path=keep_path)
    except (FileLockTimeout, OSError):
        # Another process holds the lock or the directory is not lockable:
        # fall back to an unlocked pass, which tolerates concurrent unlinks.
        return _evict_cache_unlocked(base_cache_dir, max_size, keep_path=keep_path)


def _evict_cache_unlocked(base_cache_dir: pathlib.Path, max_size: int, keep_path: Optional[pathlib.Path] = None) -> int:
    try:
        preinstalled_resolved = settings.assets.preinstalled_dir.resolve()
    except OSError:
        preinstalled_resolved = None
    keep_resolved = None
    if keep_path is not None:
        try:
            keep_resolved = keep_path.resolve()
        except OSError:
            keep_resolved = None

    _live_tmp_count, live_tmp_bytes = _scan_and_clean_tmp_dir(base_cache_dir)

    entries: List[Tuple[int, int, int, pathlib.Path]] = []
    total_bytes = live_tmp_bytes
    dir_count = 0

    for root, dirs, files in os.walk(base_cache_dir, followlinks=False):
        root_path = pathlib.Path(root)
        if root_path == base_cache_dir:
            dirs[:] = [d for d in dirs if d not in _RESERVED_ROOT_NAMES]
        else:
            dir_count += 1
        for filename in files:
            if root_path == base_cache_dir and filename in _RESERVED_ROOT_NAMES:
                continue
            file_path = root_path / filename
            try:
                st = os.lstat(file_path)
            except OSError:
                continue
            if not os.path.isfile(file_path) or os.path.islink(file_path):
                continue
            if preinstalled_resolved is not None and path_is_child_of(file_path, preinstalled_resolved):
                continue
            charged = max(st.st_size, _MIN_ENTRY_BYTES)
            total_bytes += charged
            entries.append((st.st_atime_ns, st.st_mtime_ns, charged, file_path))

    total_bytes += dir_count * _MIN_ENTRY_BYTES

    if total_bytes <= max_size:
        return total_bytes

    # Evict least recently used first (oldest atime, tie-breaking on mtime)
    entries.sort(key=lambda item: (item[0], item[1]))
    for _atime_ns, _mtime_ns, charged, file_path in entries:
        if total_bytes <= max_size:
            break
        if keep_resolved is not None:
            try:
                if file_path.resolve() == keep_resolved:
                    continue
            except OSError:
                pass
        try:
            os.unlink(file_path)
        except FileNotFoundError:
            total_bytes -= charged
            continue
        except OSError:
            # On Windows, a file currently being sent by another request cannot be unlinked:
            # skip it and evict the next oldest entry instead.
            continue
        total_bytes -= charged
        removed_dirs = _prune_empty_parents(file_path, base_cache_dir)
        total_bytes -= removed_dirs * _MIN_ENTRY_BYTES

    return total_bytes


def _clear_legacy_file_ancestors(base_cache_dir: pathlib.Path, cache_path: pathlib.Path) -> None:
    """If an old cache layout stored a file where a parent directory now belongs, remove it."""
    try:
        base_resolved = base_cache_dir.resolve()
        parent = cache_path.parent
        while parent != base_cache_dir and parent.resolve() != base_resolved:
            if parent.is_file():
                try:
                    os.unlink(parent)
                except OSError:
                    pass
                break
            parent = parent.parent
    except OSError:
        pass


def _atomic_place_in_cache(base_cache_dir: pathlib.Path, cache_path: pathlib.Path, tmp: pathlib.Path) -> None:
    _clear_legacy_file_ancestors(base_cache_dir, cache_path)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(tmp, cache_path)
    except PermissionError:
        # Windows cannot replace a file that is open, e.g. by a request sending it;
        # that file was written the same way, so it is complete
        if not cache_path.exists():
            raise
    evict_cache(base_cache_dir, keep_path=cache_path)


def _create_tmp_path(base_cache_dir: pathlib.Path) -> pathlib.Path:
    tmp_dir = base_cache_dir / _TMP_DIR_NAME
    tmp_dir.mkdir(parents=True, exist_ok=True)
    return tmp_dir / f".{secrets.token_hex(8)}.tmp"


def _open_reserved_download_tmp(base_cache_dir: pathlib.Path, max_bytes: int) -> Tuple[pathlib.Path, Any]:
    """Open and lock a temp file only if concurrent in-flight downloads stay within the cache budget."""
    max_cache = get_max_cache_size()
    # Cap concurrent in-flight downloads so active temp files cannot blow past max_cache_size.
    max_concurrent = max(1, min(8, max_cache // max(max_bytes, 1)))
    tmp_dir = base_cache_dir / _TMP_DIR_NAME
    tmp_dir.mkdir(parents=True, exist_ok=True)

    deadline = time.monotonic() + _MAX_SLOT_WAIT_SECONDS
    while True:
        with _cache_lock(base_cache_dir):
            live_count, live_bytes = _scan_and_clean_tmp_dir(base_cache_dir)
            if live_count < max_concurrent and live_bytes + _MIN_ENTRY_BYTES <= max_cache:
                return _reserve_download_tmp_locked(base_cache_dir, max_cache)
        # no free slot: wait outside the cache lock until another download finishes
        if time.monotonic() >= deadline:
            raise CdnError(f"Too many concurrent CDN downloads in flight ({live_count}); cache budget {max_cache} bytes")
        time.sleep(_SLOT_POLL_SECONDS)


def _reserve_download_tmp_locked(base_cache_dir: pathlib.Path, max_cache: int) -> Tuple[pathlib.Path, Any]:
    """Create and lock the temp file of a download. The caller holds the cache lock."""
    tmp_dir = base_cache_dir / _TMP_DIR_NAME
    tmp = tmp_dir / f".{secrets.token_hex(8)}.tmp"
    fp = open(tmp, "xb")
    if fcntl is not None:
        try:
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fp.close()
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    # Ensure cached + active temp bytes fit within max_cache before streaming starts.
    remaining = _evict_cache_unlocked(base_cache_dir, max_cache)
    if remaining > max_cache:
        fp.close()
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise CdnError(f"Cache budget {max_cache} bytes exhausted ({remaining} bytes in use)")
    return tmp, fp


def put_in_cache(base_cache_dir: pathlib.Path, path, data: bytes):
    cache_path = base_cache_dir / path
    if not path_is_child_of(cache_path, base_cache_dir):
        raise PermissionError("Trying to write outside of cache directory")

    try:
        logger.info("Writing cache file: %s", cache_path)
        # The server sends the cached file as soon as it exists, while concurrent requests
        # for an uncached file each fetch and write it. Writing in place let a request send
        # a half-written file, or one that another write truncated, which broke the page
        # (e.g. "requirejs is not defined"). Write a temporary file and rename it, so the
        # file is complete whenever it exists. The "x" mode creates the temporary file and
        # fails if anything (e.g. a symlink) has its random name; unlike tempfile.mkstemp
        # (mode 0600), it gives the file the usual permissions, which other users (a shared
        # environment, a static build served by another user) need to read it.
        tmp = _create_tmp_path(base_cache_dir)
        try:
            with open(tmp, "xb") as f:
                if fcntl is not None:
                    try:
                        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except OSError:
                        pass
                f.write(data)
                if fcntl is not None:
                    # Keep flock held across atomic rename on POSIX so cleanup cannot
                    # mistake the freshly completed temp file for an abandoned download.
                    f.flush()
                    _atomic_place_in_cache(base_cache_dir, cache_path, tmp)
            if fcntl is None:
                _atomic_place_in_cache(base_cache_dir, cache_path, tmp)
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    except FileNotFoundError:
        logger.info("Failed writing cache file: %s", cache_path)


def _legacy_entrypoint_cache_path(base_cache_dir: pathlib.Path, path: str, store_path: pathlib.Path) -> Optional[pathlib.Path]:
    """Handle caches created before scoped entrypoints (@scope/pkg@ver) moved to __main.js."""
    if not _is_package_entrypoint(path) or store_path.name != "__main.js":
        return None
    legacy_path = base_cache_dir / store_path.parent
    try:
        if path_is_child_of(legacy_path, base_cache_dir) and legacy_path.is_file():
            return legacy_path
    except OSError:
        return None
    return None


def _fetch_and_cache(base_cache_dir: pathlib.Path, path: str, store_path: pathlib.Path) -> pathlib.Path:
    if settings.assets.proxy_local_only:
        raise CdnNotFoundError(f"Asset not found locally: {path}")

    cache_path = base_cache_dir / store_path
    if not path_is_child_of(cache_path, base_cache_dir):
        raise PermissionError("Trying to write outside of cache directory")

    key = str(cache_path)
    with _fetch_locks_guard:
        key_lock = _fetch_locks.setdefault(key, threading.Lock())

    try:
        with key_lock:
            # Another thread may have finished caching this path while we waited on key_lock.
            try:
                if cache_path.is_file():
                    _touch_atime(cache_path)
                    return cache_path
            except OSError:
                pass

            max_bytes = _effective_max_file_size()
            max_cache = get_max_cache_size()
            evict_step = min(_STREAM_EVICT_STEP_BYTES, max(max_cache // 4, _MIN_ENTRY_BYTES))
            url = get_cdn_url(path)

            if fetch_from_cdn is _default_fetch_from_cdn:
                tmp, fp = _open_reserved_download_tmp(base_cache_dir, max_bytes)
                try:
                    with fp as f:
                        written_since_evict = 0

                        def write_and_enforce(chunk: bytes) -> None:
                            nonlocal written_since_evict
                            if written_since_evict + len(chunk) >= evict_step:
                                f.flush()
                                remaining = evict_cache(base_cache_dir)
                                if remaining + len(chunk) > max_cache:
                                    raise CdnError(f"Cache budget {max_cache} bytes exceeded during download ({remaining + len(chunk)} bytes needed)")
                                written_since_evict = 0
                            f.write(chunk)
                            written_since_evict += len(chunk)

                        def reset():
                            nonlocal written_since_evict
                            f.seek(0)
                            f.truncate(0)
                            written_since_evict = 0

                        _stream_fetch(url, write_and_enforce, reset, max_bytes=max_bytes)
                        if fcntl is not None:
                            # Keep flock held across atomic rename on POSIX so cleanup cannot
                            # reclaim the completed temp file before publication.
                            f.flush()
                            _atomic_place_in_cache(base_cache_dir, cache_path, tmp)
                    if fcntl is None:
                        _atomic_place_in_cache(base_cache_dir, cache_path, tmp)
                finally:
                    if os.path.exists(tmp):
                        try:
                            os.unlink(tmp)
                        except OSError:
                            pass
            else:
                data = fetch_from_cdn(url)
                if len(data) > max_bytes:
                    raise CdnFileTooLargeError(f"URL {url!r} exceeded max file size of {max_bytes} bytes")
                put_in_cache(base_cache_dir, store_path, data)
    finally:
        with _fetch_locks_guard:
            if _fetch_locks.get(key) is key_lock:
                del _fetch_locks[key]

    return cache_path


def get_from_cache(base_cache_dir: pathlib.Path, path):
    cache_path = pathlib.Path(base_cache_dir / path)
    # Make sure cache_path is a subdirectory of base_cache_dir
    # so we don't accidentally read files from the parent directory
    # which is a security risk.
    if not path_is_child_of(cache_path, base_cache_dir):
        logger.warning("Trying to read from outside of cache directory: %s is not a subdir of %s", cache_path, base_cache_dir)
        raise PermissionError("Trying to read from outside of cache directory")

    try:
        logger.info("Opening cache file: %s", cache_path)
        data = cache_path.read_bytes()
        _touch_atime(cache_path)
        return data
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        pass


def get_preinstalled_path(path) -> Optional[pathlib.Path]:
    base_dir = settings.assets.preinstalled_dir
    preinstalled_path = base_dir / path
    try:
        if path_is_child_of(preinstalled_path, base_dir) and preinstalled_path.is_file():
            return preinstalled_path
    except OSError:
        return None
    return None


def get_cdn_url(path):
    base = str(solara.settings.assets.cdn).rstrip("/")
    rel = str(path).replace("\\", "/").lstrip("/")
    return f"{base}/{rel}"


def get_data(base_cache_dir: pathlib.Path, path):
    store_path = get_store_path(path)

    content = get_from_cache(base_cache_dir, store_path)
    if content is not None:
        return content

    legacy_path = _legacy_entrypoint_cache_path(base_cache_dir, path, store_path)
    if legacy_path is not None:
        try:
            data = legacy_path.read_bytes()
            _touch_atime(legacy_path)
            return data
        except FileNotFoundError:
            pass

    preinstalled_path = get_preinstalled_path(store_path)
    if preinstalled_path is not None:
        return preinstalled_path.read_bytes()

    cache_path = _fetch_and_cache(base_cache_dir, path, store_path)
    return cache_path.read_bytes()


def get_path(base_cache_dir: pathlib.Path, path) -> pathlib.Path:
    store_path = get_store_path(path)
    cache_path = base_cache_dir / store_path

    if not path_is_child_of(cache_path, base_cache_dir):
        raise PermissionError("Trying to read from outside of cache directory")

    try:
        if cache_path.exists():
            if cache_path.is_dir():
                raise CdnNotFoundError(f"Path is a directory: {path}")
            _touch_atime(cache_path)
            return cache_path
    except NotADirectoryError:
        # Legacy cache layout stored @scope/pkg@ver as a file where a directory is now expected.
        pass

    legacy_path = _legacy_entrypoint_cache_path(base_cache_dir, path, store_path)
    if legacy_path is not None:
        _touch_atime(legacy_path)
        return legacy_path

    preinstalled_path = get_preinstalled_path(store_path)
    if preinstalled_path is not None:
        return preinstalled_path

    _fetch_and_cache(base_cache_dir, path, store_path)
    assert cache_path.exists(), f"Could not write to {cache_path}"
    return cache_path
