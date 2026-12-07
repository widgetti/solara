import gzip
import http.server
import os
import threading
import time
import unittest.mock
from pathlib import Path
from typing import Any, Dict

import pytest
import tornado.testing
import tornado.web
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient

from solara.server import cdn_helper
import solara.server.flask as solara_flask
import solara.server.settings
import solara.settings
from solara.server.starlette import StaticCdn

# Minimal 1x1 transparent PNG
PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)

# Minimal valid wasm module exporting add(a, b) = a + b
WASM_ADD = bytes(
    [
        0x00,
        0x61,
        0x73,
        0x6D,
        0x01,
        0x00,
        0x00,
        0x00,
        0x01,
        0x07,
        0x01,
        0x60,
        0x02,
        0x7F,
        0x7F,
        0x01,
        0x7F,
        0x03,
        0x02,
        0x01,
        0x00,
        0x07,
        0x07,
        0x01,
        0x03,
        0x61,
        0x64,
        0x64,
        0x00,
        0x00,
        0x0A,
        0x09,
        0x01,
        0x07,
        0x00,
        0x20,
        0x00,
        0x20,
        0x01,
        0x6A,
        0x0B,
    ]
)


@pytest.fixture
def standin_cdn():
    """Local HTTP server standing in for jsDelivr (no external network)."""
    files = {
        "/npm/pkg@1.0.0/page.html": b"<!doctype html><script>alert(1)</script>",
        "/npm/pkg@1.0.0/icon.svg": b"<svg xmlns='http://www.w3.org/2000/svg' onload='alert(1)'/>",
        "/npm/pkg@1.0.0/doc.xml": b"<root/>",
        "/npm/pkg@1.0.0/lib.js": b"window.LIB = 1;",
        "/npm/pkg@1.0.0/mod.mjs": b"export const x = 1;",
        "/npm/pkg@1.0.0/mod.cjs": b"module.exports = 1;",
        "/npm/bare-pkg@1.0.0": b"window.BARE = 1;",
        "/npm/@scope/bare@1.0.0": b"window.SCOPED_BARE = 1;",
        "/npm/pkg@1.0.0/style.css": b"body { color: red; }",
        "/npm/pkg@1.0.0/data.json": b'{"ok": true}',
        "/npm/pkg@1.0.0/lib.js.map": b'{"version": 3}',
        "/npm/pkg@1.0.0/add.wasm": WASM_ADD,
        "/npm/pkg@1.0.0/font.woff2": b"wOF2dummy",
        "/npm/pkg@1.0.0/pixel.png": PNG_1X1,
        "/npm/pkg@1.0.0/README": b"hello readme",
    }
    state: Dict[str, Any] = {"requests": [], "oversized_bytes_sent": 0}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            state["requests"].append(self.path)
            if self.path == "/npm/big@1.0.0/chunked.js":
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                chunk = b"a" * 32768
                try:
                    for _ in range(1000):  # 32 MB total if never aborted
                        self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                        self.wfile.flush()
                        state["oversized_bytes_sent"] += len(chunk)
                    self.wfile.write(b"0\r\n\r\n")
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                return
            if self.path == "/npm/big@1.0.0/gzip-bomb.js":
                # Small compressed Content-Length (< 1 KB), but 256 KB decompressed
                compressed = gzip.compress(b"b" * (256 * 1024))
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript")
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(compressed)))
                self.end_headers()
                try:
                    self.wfile.write(compressed)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                return
            if self.path in files:
                body = files[self.path]
                self.send_response(200)
                # Upstream jsDelivr sends text/plain for html
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}/npm/", files, state
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.fixture
def isolated_cdn(tmp_path: Path, monkeypatch, standin_cdn):
    cdn_url, files, state = standin_cdn
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    preinstalled_dir = tmp_path / "preinstalled"
    (preinstalled_dir / "pre@1.0.0").mkdir(parents=True)
    (preinstalled_dir / "pre@1.0.0" / "pre.js").write_bytes(b"window.PRE = 1;")
    (preinstalled_dir / "pre@1.0.0" / "pre.html").write_bytes(b"<script>alert(1)</script>")

    monkeypatch.setattr(solara.settings.assets, "cdn", cdn_url)
    monkeypatch.setattr(solara.server.settings.assets, "proxy_cache_dir", cache_dir)
    monkeypatch.setattr(solara.server.settings.assets, "preinstalled_dir", preinstalled_dir)
    if hasattr(solara.server.settings.assets, "proxy_local_only"):
        monkeypatch.setattr(solara.server.settings.assets, "proxy_local_only", False)
    if hasattr(solara.server.settings.assets, "proxy_cache_max_file_size"):
        monkeypatch.setattr(solara.server.settings.assets, "proxy_cache_max_file_size", "50MB")
    if hasattr(solara.server.settings.assets, "proxy_cache_max_size"):
        monkeypatch.setattr(solara.server.settings.assets, "proxy_cache_max_size", "256MB")
    return cache_dir, preinstalled_dir, files, state


def _assert_safe_response(resp, expected_ct_prefix: str, is_js: bool = False):
    ct = resp.headers.get("content-type", "").lower()
    assert ct.startswith(expected_ct_prefix), f"unexpected content-type: {ct!r}"
    assert resp.headers.get("x-content-type-options") == "nosniff"
    expected_csp = "sandbox allow-same-origin" if is_js else "sandbox"
    assert resp.headers.get("content-security-policy") == expected_csp


def test_starlette_cdn_safe_content_types_and_headers(isolated_cdn):
    cache_dir, _, _, _ = isolated_cdn
    app = Starlette(routes=[Mount("/_solara/cdn", app=StaticCdn(directory=cache_dir))])
    client = TestClient(app)

    # Active content must be neutralized to text/plain + nosniff + sandbox
    for active in ("pkg@1.0.0/page.html", "pkg@1.0.0/icon.svg", "pkg@1.0.0/doc.xml", "pkg@1.0.0/README"):
        resp = client.get(f"/_solara/cdn/{active}")
        assert resp.status_code == 200
        _assert_safe_response(resp, "text/plain", is_js=False)
        # Repeat request (cache hit) must carry identical headers
        resp2 = client.get(f"/_solara/cdn/{active}")
        assert resp2.status_code == 200
        _assert_safe_response(resp2, "text/plain", is_js=False)

    # Known safe asset types
    for path, expected_ct, is_js in [
        ("pkg@1.0.0/lib.js", "text/javascript", True),
        ("pkg@1.0.0/mod.mjs", "text/javascript", True),
        ("pkg@1.0.0/mod.cjs", "text/javascript", True),
        ("bare-pkg@1.0.0", "text/javascript", True),
        ("@scope/bare@1.0.0", "text/javascript", True),
        ("pkg@1.0.0/style.css", "text/css", False),
        ("pkg@1.0.0/data.json", "application/json", False),
        ("pkg@1.0.0/lib.js.map", "application/json", False),
        ("pkg@1.0.0/add.wasm", "application/wasm", False),
        ("pkg@1.0.0/font.woff2", "font/woff2", False),
        ("pkg@1.0.0/pixel.png", "image/png", False),
    ]:
        resp = client.get(f"/_solara/cdn/{path}")
        assert resp.status_code == 200, f"failed for {path}"
        _assert_safe_response(resp, expected_ct, is_js=is_js)

    # Preinstalled files also get headers and safe content types
    resp = client.get("/_solara/cdn/pre@1.0.0/pre.html")
    assert resp.status_code == 200
    _assert_safe_response(resp, "text/plain", is_js=False)

    resp = client.get("/_solara/cdn/pre@1.0.0/pre.js")
    assert resp.status_code == 200
    _assert_safe_response(resp, "text/javascript", is_js=True)

    # Error response (404) and empty path must also carry nosniff + CSP sandbox
    for bad_path in ("/_solara/cdn/pkg@1.0.0/does-not-exist.html", "/_solara/cdn/"):
        resp = client.get(bad_path)
        assert resp.status_code == 404
        assert resp.headers.get("x-content-type-options") == "nosniff"
        assert resp.headers.get("content-security-policy") == "sandbox"

    # 304 Not Modified must also carry security headers
    resp_ok = client.get("/_solara/cdn/pkg@1.0.0/page.html")
    etag = resp_ok.headers["etag"]
    resp_304 = client.get("/_solara/cdn/pkg@1.0.0/page.html", headers={"if-none-match": etag})
    assert resp_304.status_code == 304
    assert resp_304.headers.get("x-content-type-options") == "nosniff"
    assert resp_304.headers.get("content-security-policy") == "sandbox"


def test_flask_cdn_safe_content_types_and_headers(isolated_cdn):
    client = solara_flask.app.test_client()

    for active in ("pkg@1.0.0/page.html", "pkg@1.0.0/icon.svg", "pkg@1.0.0/doc.xml"):
        resp = client.get(f"/_solara/cdn/{active}")
        assert resp.status_code == 200
        _assert_safe_response(resp, "text/plain", is_js=False)

    for path, expected_ct, is_js in [
        ("pkg@1.0.0/lib.js", "text/javascript", True),
        ("bare-pkg@1.0.0", "text/javascript", True),
        ("@scope/bare@1.0.0", "text/javascript", True),
        ("pkg@1.0.0/style.css", "text/css", False),
        ("pkg@1.0.0/add.wasm", "application/wasm", False),
        ("pkg@1.0.0/font.woff2", "font/woff2", False),
        ("pkg@1.0.0/pixel.png", "image/png", False),
        ("pre@1.0.0/pre.js", "text/javascript", True),
    ]:
        resp = client.get(f"/_solara/cdn/{path}")
        assert resp.status_code == 200, f"failed for {path}"
        _assert_safe_response(resp, expected_ct, is_js=is_js)

    # Preinstalled HTML must be text/plain
    resp = client.get("/_solara/cdn/pre@1.0.0/pre.html")
    assert resp.status_code == 200
    _assert_safe_response(resp, "text/plain", is_js=False)

    # Missing file returns 404 with security headers
    resp = client.get("/_solara/cdn/pkg@1.0.0/missing.html")
    assert resp.status_code == 404
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert resp.headers.get("content-security-policy") == "sandbox"


def test_streaming_file_size_limit_rejects_oversized(isolated_cdn, monkeypatch):
    cache_dir, _, _, state = isolated_cdn
    monkeypatch.setattr(solara.server.settings.assets, "proxy_cache_max_file_size", "64KB")

    # Chunked stream (no Content-Length) must be aborted without writing to cache
    with pytest.raises(cdn_helper.CdnFileTooLargeError):
        cdn_helper.get_path(cache_dir, "big@1.0.0/chunked.js")
    assert not (cache_dir / "big@1.0.0" / "chunked.js").exists()
    # Must abort mid-stream well before the full 32 MB stream (accounting for loopback TCP buffers)
    assert state["oversized_bytes_sent"] < 8 * 1024 * 1024

    # Small compressed Content-Length whose decompressed body exceeds 64 KB must still be rejected
    with pytest.raises(cdn_helper.CdnFileTooLargeError):
        cdn_helper.get_path(cache_dir, "big@1.0.0/gzip-bomb.js")
    assert not (cache_dir / "big@1.0.0" / "gzip-bomb.js").exists()


def test_cache_lru_eviction_and_preinstalled_preserved(isolated_cdn, monkeypatch):
    cache_dir, preinstalled_dir, files, _ = isolated_cdn
    files["/npm/evict@1.0.0/a.js"] = b"a" * 600
    files["/npm/evict@1.0.0/b.js"] = b"b" * 600
    files["/npm/evict@1.0.0/c.js"] = b"c" * 600

    # Allow 2 files (1200 bytes) but not 3 (1800 bytes)
    monkeypatch.setattr(solara.server.settings.assets, "proxy_cache_max_size", "13KB")

    p_a = cdn_helper.get_path(cache_dir, "evict@1.0.0/a.js")
    mtime_a_before = os.stat(p_a).st_mtime_ns
    time.sleep(0.02)
    p_b = cdn_helper.get_path(cache_dir, "evict@1.0.0/b.js")
    assert p_a.exists() and p_b.exists()

    # Touch a.js via a cache hit so b.js becomes the least recently used
    time.sleep(0.02)
    p_a_hit = cdn_helper.get_path(cache_dir, "evict@1.0.0/a.js")
    assert p_a_hit == p_a
    # Touching for LRU must not disturb mtime (used by ETag and compress.py cache).
    # Some Python builds set file times with microsecond resolution, so allow less than 1 microsecond
    assert abs(os.stat(p_a).st_mtime_ns - mtime_a_before) < 1000

    # Adding c.js pushes cache over 1300B -> b.js must be evicted, a.js and c.js kept
    time.sleep(0.02)
    p_c = cdn_helper.get_path(cache_dir, "evict@1.0.0/c.js")
    assert p_c.exists()
    assert p_a.exists()
    assert not p_b.exists()

    # Preinstalled files are never removed
    assert (preinstalled_dir / "pre@1.0.0" / "pre.js").exists()


def test_local_only_serves_local_and_404s_on_miss(isolated_cdn, monkeypatch):
    cache_dir, _, _, state = isolated_cdn
    # Put one file in cache before enabling local_only
    cdn_helper.put_in_cache(cache_dir, "cached@1.0.0/app.js", b"window.CACHED = 1;")
    monkeypatch.setattr(solara.server.settings.assets, "proxy_local_only", True)

    app = Starlette(routes=[Mount("/_solara/cdn", app=StaticCdn(directory=cache_dir))])
    st_client = TestClient(app)
    fl_client = solara_flask.app.test_client()

    for client in (st_client, fl_client):
        # Preinstalled file served without CDN fetch
        r1 = client.get("/_solara/cdn/pre@1.0.0/pre.js")
        assert r1.status_code == 200
        body1: bytes = r1.content if hasattr(r1, "content") else r1.data  # type: ignore[union-attr]
        assert b"window.PRE = 1;" in body1

        # Already-cached file served without CDN fetch
        r2 = client.get("/_solara/cdn/cached@1.0.0/app.js")
        assert r2.status_code == 200
        body2: bytes = r2.content if hasattr(r2, "content") else r2.data  # type: ignore[union-attr]
        assert b"window.CACHED = 1;" in body2

        # Uncached file returns 404 with security headers and zero CDN requests
        r3 = client.get("/_solara/cdn/pkg@1.0.0/lib.js")
        assert r3.status_code == 404
        assert r3.headers.get("x-content-type-options") == "nosniff"
        assert r3.headers.get("content-security-policy") == "sandbox"

    assert state["requests"] == []


def test_local_only_works_when_cache_dir_missing(isolated_cdn, tmp_path: Path, monkeypatch):
    missing_cache = tmp_path / "does-not-exist"
    monkeypatch.setattr(solara.server.settings.assets, "proxy_cache_dir", missing_cache)
    monkeypatch.setattr(solara.server.settings.assets, "proxy_local_only", True)

    app = Starlette(routes=[Mount("/_solara/cdn", app=StaticCdn(directory=missing_cache))])
    client = TestClient(app)

    r_hit = client.get("/_solara/cdn/pre@1.0.0/pre.js")
    assert r_hit.status_code == 200
    assert b"window.PRE = 1;" in r_hit.content

    r_miss = client.get("/_solara/cdn/pkg@1.0.0/lib.js")
    assert r_miss.status_code == 404
    assert r_miss.headers.get("x-content-type-options") == "nosniff"
    assert r_miss.headers.get("content-security-policy") == "sandbox"
    assert not missing_cache.exists()


@pytest.mark.asyncio
async def test_jupyter_cdn_handler_safe_content_types_and_headers(isolated_cdn):
    # the unit test environment in CI has no jupyter_server
    pytest.importorskip("jupyter_server")
    from jupyter_server.auth.identity import IdentityProvider

    from solara.server.jupyter.cdn_handler import CdnHandler

    cache_dir, _, _, _ = isolated_cdn
    tornado_app = tornado.web.Application(
        [(r"/_solara/cdn/(.*)", CdnHandler, {"cache_directory": cache_dir})],
        cookie_secret="test-secret",
        login_url="/login",
        identity_provider=IdentityProvider(token="test-token"),
    )
    server = tornado.httpserver.HTTPServer(tornado_app)
    sock, port = tornado.testing.bind_unused_port()
    server.add_sockets([sock])
    http_client = tornado.httpclient.AsyncHTTPClient()
    auth_headers = {"Authorization": "token test-token"}
    try:
        r_html = await http_client.fetch(f"http://127.0.0.1:{port}/_solara/cdn/pkg@1.0.0/page.html", headers=auth_headers)
        assert r_html.code == 200
        assert r_html.headers["Content-Type"].lower().startswith("text/plain")
        assert r_html.headers["X-Content-Type-Options"] == "nosniff"
        assert r_html.headers["Content-Security-Policy"] == "sandbox"

        r_js = await http_client.fetch(f"http://127.0.0.1:{port}/_solara/cdn/pkg@1.0.0/lib.js", headers=auth_headers)
        assert r_js.code == 200
        assert r_js.headers["Content-Type"].lower().startswith("text/javascript")
        assert r_js.headers["X-Content-Type-Options"] == "nosniff"
        assert r_js.headers["Content-Security-Policy"] == "sandbox allow-same-origin"

        r_missing = await http_client.fetch(f"http://127.0.0.1:{port}/_solara/cdn/pkg@1.0.0/missing.html", headers=auth_headers, raise_error=False)
        assert r_missing.code == 404
        assert r_missing.headers["X-Content-Type-Options"] == "nosniff"
        assert r_missing.headers["Content-Security-Policy"] == "sandbox"
    finally:
        http_client.close()
        server.stop()


def test_eviction_skips_locked_file_and_evicts_next(isolated_cdn, monkeypatch):
    cache_dir, _, files, _ = isolated_cdn
    files["/npm/ev@1.0.0/a.js"] = b"a" * 600
    files["/npm/ev@1.0.0/b.js"] = b"b" * 600
    files["/npm/ev@1.0.0/c.js"] = b"c" * 600
    monkeypatch.setattr(solara.server.settings.assets, "proxy_cache_max_size", "13KB")

    p_a = cdn_helper.get_path(cache_dir, "ev@1.0.0/a.js")
    time.sleep(0.02)
    p_b = cdn_helper.get_path(cache_dir, "ev@1.0.0/b.js")
    time.sleep(0.02)

    # Simulate Windows PermissionError on unlinking a.js (currently being sent by another request)
    real_unlink = os.unlink

    def fake_unlink(target):
        if Path(target).resolve() == p_a.resolve():
            raise PermissionError("file in use")
        return real_unlink(target)

    with unittest.mock.patch("solara.server.cdn_helper.os.unlink", side_effect=fake_unlink):
        p_c = cdn_helper.get_path(cache_dir, "ev@1.0.0/c.js")

    assert p_c.exists()
    assert p_a.exists()  # skipped because in use
    assert not p_b.exists()  # next oldest evicted instead


def test_empty_files_trigger_eviction(isolated_cdn, monkeypatch):
    cache_dir, _, files, _ = isolated_cdn
    # Empty (0-byte) files still consume filesystem blocks/inodes and must be evicted.
    for i in range(4):
        files[f"/npm/empty@1.0.{i}/empty.js"] = b""
    # 16KB budget holds at most 2 package dirs + 2 empty files (each file=4KB, dir=4KB -> 8KB each)
    monkeypatch.setattr(solara.server.settings.assets, "proxy_cache_max_size", "16KB")

    paths = []
    for i in range(4):
        paths.append(cdn_helper.get_path(cache_dir, f"empty@1.0.{i}/empty.js"))
        time.sleep(0.01)

    remaining = [p for p in paths if p.exists()]
    assert len(remaining) <= 2
    assert paths[-1].exists()


def test_tmp_dir_reclaims_stale_and_enforces_concurrent_budget(isolated_cdn, monkeypatch):
    cache_dir, _, _, _ = isolated_cdn
    tmp_dir = cache_dir / cdn_helper._TMP_DIR_NAME
    tmp_dir.mkdir(parents=True, exist_ok=True)

    # Unlocked abandoned temp file must be reclaimed automatically (even after a crash).
    stale = tmp_dir / ".stale.tmp"
    stale.write_bytes(b"abandoned")
    old_ts = time.time() - 300
    os.utime(stale, (old_ts, old_ts))

    cdn_helper.evict_cache(cache_dir)
    assert not stale.exists()

    # Live locked temp file (even with an old mtime) must NEVER be unlinked and counts against slots.
    monkeypatch.setattr(solara.server.settings.assets, "proxy_cache_max_file_size", "64KB")
    monkeypatch.setattr(solara.server.settings.assets, "proxy_cache_max_size", "64KB")
    active = tmp_dir / ".active.tmp"
    with open(active, "wb") as active_fp:
        active_fp.write(b"x" * 1024)
        active_fp.flush()
        if cdn_helper.fcntl is not None:
            cdn_helper.fcntl.flock(active_fp.fileno(), cdn_helper.fcntl.LOCK_EX | cdn_helper.fcntl.LOCK_NB)
        os.utime(active, (old_ts, old_ts))
        cdn_helper.evict_cache(cache_dir)
        assert active.exists()
        # the slot stays in use, so the request fails after its (here short) wait for a free slot
        monkeypatch.setattr(cdn_helper, "_MAX_SLOT_WAIT_SECONDS", 0.2)
        with pytest.raises(cdn_helper.CdnError):
            cdn_helper.get_path(cache_dir, "pkg@1.0.0/lib.js")

    # Running cleanup right before os.replace (during publication) must not unlink the temp file.
    orig_replace = cdn_helper.os.replace
    cleaned_before_replace = False

    def racing_replace(src, dst):
        nonlocal cleaned_before_replace
        if not cleaned_before_replace and cdn_helper._TMP_DIR_NAME in str(src):
            cleaned_before_replace = True
            cdn_helper._scan_and_clean_tmp_dir(cache_dir)
            assert os.path.exists(src)
        return orig_replace(src, dst)

    monkeypatch.setattr(solara.server.settings.assets, "proxy_cache_max_size", "256MB")
    monkeypatch.setattr(cdn_helper.os, "replace", racing_replace)
    pub_path = cdn_helper.get_path(cache_dir, "pkg@1.0.0/lib.js")
    assert pub_path.exists()
    assert cleaned_before_replace is True


def test_parallel_cold_requests_wait_for_a_download_slot(isolated_cdn, monkeypatch):
    # A browser sends 6 parallel requests per host, which is more than the cap on concurrent
    # downloads (5 with the default sizes). Each request must wait for a slot, not fail.
    cache_dir, _, files, _ = isolated_cdn
    names = [f"par{i}@1.0.0/lib.js" for i in range(12)]
    for name in names:
        files[f"/npm/{name}"] = b"window.PAR = 1;"
    max_live = 0
    orig_stream_fetch = cdn_helper._stream_fetch

    def slow_stream_fetch(*args, **kwargs):
        nonlocal max_live
        tmp_dir = cache_dir / cdn_helper._TMP_DIR_NAME
        max_live = max(max_live, len(list(tmp_dir.iterdir())))
        time.sleep(0.2)
        return orig_stream_fetch(*args, **kwargs)

    monkeypatch.setattr(cdn_helper, "_stream_fetch", slow_stream_fetch)
    errors = []

    def fetch(name: str):
        try:
            assert cdn_helper.get_data(cache_dir, name) == b"window.PAR = 1;"
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=fetch, args=(name,)) for name in names]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert errors == []
    # the cap still holds while requests wait
    assert 1 <= max_live <= 5


def test_directory_request_does_not_delete_cached_files_and_trailing_slash_404s(isolated_cdn, monkeypatch):
    cache_dir, _, files, _ = isolated_cdn
    files["/npm/pkg@1.0.0/"] = b"<html>directory listing</html>"
    cached = cdn_helper.get_path(cache_dir, "pkg@1.0.0/lib.js")
    assert cached.exists()

    # Requesting a directory path in local-only mode must return 404 and keep cached files intact.
    monkeypatch.setattr(solara.server.settings.assets, "proxy_local_only", True)
    app = Starlette(routes=[Mount("/_solara/cdn", app=StaticCdn(directory=cache_dir))])
    st_client = TestClient(app)
    fl_client = solara_flask.app.test_client()

    assert st_client.get("/_solara/cdn/pkg@1.0.0").status_code == 404
    assert cached.exists()

    # Trailing slash on Flask must 404 and not poison pkg@1.0.0/__main.js.
    monkeypatch.setattr(solara.server.settings.assets, "proxy_local_only", False)
    r_slash = fl_client.get("/_solara/cdn/pkg@1.0.0/")
    assert r_slash.status_code == 404
    assert r_slash.headers.get("x-content-type-options") == "nosniff"
    assert r_slash.headers.get("content-security-policy") == "sandbox"
    assert not (cache_dir / "pkg@1.0.0" / "__main.js").exists()


def test_legacy_scoped_entrypoint_cache_file_still_served(isolated_cdn, monkeypatch):
    cache_dir, _, _, _ = isolated_cdn
    # Simulate pre-upgrade cache where @scope/legacy@1.0.0 was stored as a regular file.
    legacy = cache_dir / "@scope" / "legacy@1.0.0"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_bytes(b"window.LEGACY = 1;")
    monkeypatch.setattr(solara.server.settings.assets, "proxy_local_only", True)

    app = Starlette(routes=[Mount("/_solara/cdn", app=StaticCdn(directory=cache_dir))])
    st_client = TestClient(app)
    fl_client = solara_flask.app.test_client()

    for client in (st_client, fl_client):
        resp = client.get("/_solara/cdn/@scope/legacy@1.0.0")
        assert resp.status_code == 200
        _assert_safe_response(resp, "text/javascript", is_js=True)
        body: bytes = resp.content if hasattr(resp, "content") else resp.data  # type: ignore[union-attr]
        assert body == b"window.LEGACY = 1;"

    # Appending /__main.js to a normal cached file must NOT serve it as JavaScript.
    notes = cache_dir / "pkg@1.0.0" / "notes.txt"
    notes.parent.mkdir(parents=True, exist_ok=True)
    notes.write_bytes(b"alert(1)")
    for client in (st_client, fl_client):
        resp = client.get("/_solara/cdn/pkg@1.0.0/notes.txt/__main.js")
        assert resp.status_code == 404
        assert resp.headers.get("x-content-type-options") == "nosniff"
        assert resp.headers.get("content-security-policy") == "sandbox"


def test_framework_generated_responses_carry_security_headers(isolated_cdn):
    cache_dir, _, _, _ = isolated_cdn
    app = Starlette(routes=[Mount("/_solara/cdn", app=StaticCdn(directory=cache_dir))])
    st_client = TestClient(app)
    fl_client = solara_flask.app.test_client()

    # Seed an asset in cache
    assert st_client.get("/_solara/cdn/pkg@1.0.0/lib.js").status_code == 200

    # Starlette 416 Range Not Satisfiable and 400 Malformed Range
    r416 = st_client.get("/_solara/cdn/pkg@1.0.0/lib.js", headers={"Range": "bytes=99999999-"})
    assert r416.status_code == 416
    assert r416.headers.get("x-content-type-options") == "nosniff"
    assert r416.headers.get("content-security-policy") == "sandbox"

    r400 = st_client.get("/_solara/cdn/pkg@1.0.0/lib.js", headers={"Range": "bytes=invalid"})
    assert r400.status_code == 400
    assert r400.headers.get("x-content-type-options") == "nosniff"
    assert r400.headers.get("content-security-policy") == "sandbox"

    # Starlette valid 206 Range request on JS still works with JS CSP
    r206 = st_client.get("/_solara/cdn/pkg@1.0.0/lib.js", headers={"Range": "bytes=0-5"})
    assert r206.status_code == 206
    assert r206.content == b"window"
    assert r206.headers.get("x-content-type-options") == "nosniff"
    assert r206.headers.get("content-security-policy") == "sandbox allow-same-origin"

    # Starlette multipart 206 GET and HEAD (streamed, matching content-length)
    r_multi = st_client.get("/_solara/cdn/pkg@1.0.0/lib.js", headers={"Range": "bytes=0-5,7-9"})
    assert r_multi.status_code == 206
    assert b"window" in r_multi.content and b"LIB" in r_multi.content
    assert int(r_multi.headers["content-length"]) == len(r_multi.content)
    assert r_multi.headers.get("x-content-type-options") == "nosniff"
    assert r_multi.headers.get("content-security-policy") == "sandbox allow-same-origin"

    r_multi_head = st_client.head("/_solara/cdn/pkg@1.0.0/lib.js", headers={"Range": "bytes=0-5,7-9"})
    assert r_multi_head.status_code == 206
    assert r_multi_head.content == b""
    assert int(r_multi_head.headers["content-length"]) == len(r_multi.content)
    assert r_multi_head.headers.get("x-content-type-options") == "nosniff"

    # Flask 405 Method Not Allowed and automatic OPTIONS on /_solara/cdn/
    r405 = fl_client.post("/_solara/cdn/pkg@1.0.0/lib.js")
    assert r405.status_code == 405
    assert r405.headers.get("x-content-type-options") == "nosniff"
    assert r405.headers.get("content-security-policy") == "sandbox"

    r_opt = fl_client.options("/_solara/cdn/pkg@1.0.0/lib.js")
    assert r_opt.status_code == 200
    assert r_opt.headers.get("x-content-type-options") == "nosniff"
    assert r_opt.headers.get("content-security-policy") == "sandbox"

    # Flask blueprint mounted with url_prefix AND WSGI SCRIPT_NAME
    from flask import Flask

    mounted_app = Flask(__name__)
    mounted_app.register_blueprint(solara_flask.blueprint, url_prefix="/solara")
    mounted_client = mounted_app.test_client()
    r405_mounted = mounted_client.post("/solara/_solara/cdn/pkg@1.0.0/lib.js", environ_base={"SCRIPT_NAME": "/mounted"})
    assert r405_mounted.status_code == 405
    assert r405_mounted.headers.get("x-content-type-options") == "nosniff"
    assert r405_mounted.headers.get("content-security-policy") == "sandbox"


def test_starlette_retries_cleanly_when_evicted_between_lookup_and_open(isolated_cdn, monkeypatch):
    cache_dir, _, _, _ = isolated_cdn
    cdn_helper.get_path(cache_dir, "pkg@1.0.0/pixel.png")

    app = Starlette(routes=[Mount("/_solara/cdn", app=StaticCdn(directory=cache_dir))])
    client = TestClient(app)

    # Simulate another worker unlinking the cached file right after lookup_path returns,
    # before _PinnedFileResponse opens it.
    unlinked_once = False
    orig_lookup = StaticCdn.lookup_path

    def racing_lookup(self, path):
        nonlocal unlinked_once
        full_path, st = orig_lookup(self, path)
        if not unlinked_once and full_path:
            unlinked_once = True
            os.unlink(full_path)
        return full_path, st

    monkeypatch.setattr(StaticCdn, "lookup_path", racing_lookup)
    resp = client.get("/_solara/cdn/pkg@1.0.0/pixel.png")
    assert resp.status_code == 200
    assert resp.content == PNG_1X1
    assert unlinked_once is True
