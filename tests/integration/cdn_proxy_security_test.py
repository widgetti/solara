import http.server
import pathlib
import threading
import urllib.error
import urllib.request
from pathlib import Path

import playwright.sync_api
import pytest

import solara
import solara.server.settings
import solara.settings

# Minimal 1x1 PNG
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

HERE = pathlib.Path(__file__).parent


def _real_woff2_bytes(upstream_cdn: str) -> bytes:
    """Read a real woff2 font from preinstalled assets, else from the upstream CDN.

    Runs in the test thread: a pytest.skip in the stand-in server's handler thread would only
    drop the connection.
    """
    pre = solara.server.settings.assets.preinstalled_dir
    if pre.exists():
        for p in sorted(pre.rglob("*.woff2")):
            return p.read_bytes()
    try:
        with urllib.request.urlopen(f"{upstream_cdn}/font-awesome@4.5.0/fonts/fontawesome-webfont.woff2", timeout=10) as resp:
            return resp.read()
    except OSError:
        pytest.skip("no woff2 font available in preinstalled_dir or from the upstream CDN")
    return b""


@solara.component
def MinimalApp():
    solara.Text("cdn security test app")


@pytest.fixture
def standin_cdn_server(tmp_path: Path, monkeypatch):
    # Without preinstalled assets (as on CI), the app's own assets come through the proxy too,
    # so the stand-in forwards every path it does not know to the real CDN.
    upstream_cdn = solara.settings.assets.cdn.rstrip("/")
    html_payload = (
        b"<!doctype html><title>third-party</title><p id='m'>NOT-RUN</p>"
        b"<script>window.__HTML_RAN = location.origin; document.getElementById('m').textContent='SCRIPT-RAN:' + location.origin;</script>"
    )
    svg_payload = (
        b"<svg xmlns='http://www.w3.org/2000/svg'><script>window.__SVG_RAN = true; document.documentElement.setAttribute('data-ran', '1');</script></svg>"
    )
    worker_js = (
        b"self.onmessage = async () => {\n"
        b"  let importOk = false;\n"
        b"  try { importScripts('/_solara/cdn/sub@1.0.0/dep.js'); importOk = self.DEP_OK === true; } catch (e) { importOk = String(e); }\n"
        b"  let fetchOk = false;\n"
        b"  try { const r = await fetch('/_solara/cdn/sub@1.0.0/data.json'); fetchOk = r.ok && (await r.json()).ok === true; } catch (e) { fetchOk = String(e); }\n"
        b"  self.postMessage({ origin: self.origin, importOk, fetchOk });\n"
        b"};\n"
    )
    module_worker_mjs = (
        b"self.onmessage = async () => {\n"
        b"  let fetchOk = false;\n"
        b"  try { const r = await fetch('/_solara/cdn/sub@1.0.0/data.json'); fetchOk = r.ok && (await r.json()).ok === true; } catch (e) { fetchOk = String(e); }\n"
        b"  self.postMessage({ origin: self.origin, fetchOk });\n"
        b"};\n"
    )
    files = {
        "/npm/evil@1.0.0/page.html": html_payload,
        "/npm/evil@1.0.0/image.svg": svg_payload,
        "/npm/sub@1.0.0/lib.js": b"window.__SUB_SCRIPT_OK = true;",
        "/npm/sub@1.0.0/mod.mjs": b"window.__SUB_MODULE_OK = true;",
        "/npm/sub-bare@1.0.0": b"window.__SUB_BARE_OK = true;",
        "/npm/@scope/sub-bare@1.0.0": b"window.__SUB_SCOPED_BARE_OK = true;",
        "/npm/sub@1.0.0/dep.js": b"self.DEP_OK = true;",
        "/npm/sub@1.0.0/style.css": b"#probe-css { color: rgb(12, 34, 56); }",
        "/npm/sub@1.0.0/data.json": b'{"ok": true}',
        "/npm/sub@1.0.0/add.wasm": WASM_ADD,
        "/npm/sub@1.0.0/pixel.png": PNG_1X1,
        "/npm/sub@1.0.0/worker.js": worker_js,
        "/npm/sub@1.0.0/mworker.mjs": module_worker_mjs,
    }

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path in files:
                body = files[self.path]
            elif self.path.startswith("/npm/"):
                try:
                    with urllib.request.urlopen(upstream_cdn + self.path[len("/npm") :], timeout=20) as resp:
                        body = resp.read()
                except urllib.error.HTTPError as e:
                    self.send_response(e.code)
                    self.end_headers()
                    return
                except OSError:
                    self.send_response(502)
                    self.end_headers()
                    return
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()

    cache_dir = tmp_path / "cdn-cache"
    cache_dir.mkdir()
    monkeypatch.setattr(solara.settings.assets, "cdn", f"http://127.0.0.1:{port}/npm/")
    monkeypatch.setattr(solara.server.settings.assets, "proxy_cache_dir", cache_dir)
    try:
        # Tests add files (such as a font that may need the upstream CDN) to `files` themselves.
        yield f"http://127.0.0.1:{port}/npm/", cache_dir, files, upstream_cdn
    finally:
        srv.shutdown()
        srv.server_close()


def test_cdn_proxy_blocks_script_in_html_and_svg(solara_server, solara_app, extra_include_path, page_session: playwright.sync_api.Page, standin_cdn_server):
    with extra_include_path(HERE), solara_app("cdn_proxy_security_test:MinimalApp"):
        # HTML file served through /_solara/cdn/ must NOT execute script in the app origin
        resp = page_session.goto(f"{solara_server.base_url}/_solara/cdn/evil@1.0.0/page.html")
        assert resp is not None
        assert resp.status == 200
        ct = resp.headers.get("content-type", "").lower()
        ran_origin = page_session.evaluate("window.__HTML_RAN ?? null")
        assert ran_origin is None, f"script ran in app origin {ran_origin!r} (content-type was {ct!r})"
        assert ct.startswith("text/plain"), f"unexpected content-type: {ct!r}"
        assert resp.headers.get("x-content-type-options") == "nosniff"
        assert resp.headers.get("content-security-policy") == "sandbox"
        assert page_session.locator("#m").count() == 0

        # SVG file served through /_solara/cdn/ must also NOT execute script
        resp_svg = page_session.goto(f"{solara_server.base_url}/_solara/cdn/evil@1.0.0/image.svg")
        assert resp_svg is not None
        assert resp_svg.status == 200
        ct_svg = resp_svg.headers.get("content-type", "").lower()
        svg_ran = page_session.evaluate("window.__SVG_RAN ?? null")
        assert svg_ran is None, f"SVG script ran (content-type was {ct_svg!r})"
        assert ct_svg.startswith("text/plain"), f"unexpected content-type: {ct_svg!r}"
        assert resp_svg.headers.get("x-content-type-options") == "nosniff"
        assert resp_svg.headers.get("content-security-policy") == "sandbox"


def test_cdn_proxy_subresources_and_web_worker(solara_server, solara_app, extra_include_path, page_session: playwright.sync_api.Page, standin_cdn_server):
    _, _, files, upstream_cdn = standin_cdn_server
    files["/npm/sub@1.0.0/font.woff2"] = _real_woff2_bytes(upstream_cdn)
    with extra_include_path(HERE), solara_app("cdn_proxy_security_test:MinimalApp"):
        page_session.goto(solara_server.base_url)
        page_session.wait_for_selector("text=cdn security test app")

        results = page_session.evaluate(
            """async () => {
                const loadScript = (src, isModule = false) => new Promise((resolve, reject) => {
                    const s = document.createElement('script');
                    if (isModule) s.type = 'module';
                    s.src = src;
                    s.onload = () => resolve(true);
                    s.onerror = () => reject(new Error('script failed: ' + src));
                    document.head.appendChild(s);
                });

                await loadScript('/_solara/cdn/sub@1.0.0/lib.js');
                await loadScript('/_solara/cdn/sub@1.0.0/mod.mjs', true);
                await loadScript('/_solara/cdn/sub-bare@1.0.0');
                await loadScript('/_solara/cdn/@scope/sub-bare@1.0.0');

                // Stylesheet
                const div = document.createElement('div');
                div.id = 'probe-css';
                document.body.appendChild(div);
                await new Promise((resolve, reject) => {
                    const l = document.createElement('link');
                    l.rel = 'stylesheet';
                    l.href = '/_solara/cdn/sub@1.0.0/style.css';
                    l.onload = resolve;
                    l.onerror = () => reject(new Error('css failed'));
                    document.head.appendChild(l);
                });
                const cssColor = getComputedStyle(div).color;

                // Font
                const face = new FontFace('ProbeFont', 'url(/_solara/cdn/sub@1.0.0/font.woff2)');
                await face.load();
                const fontStatus = face.status;

                // Image
                const imgOk = await new Promise((resolve, reject) => {
                    const img = new Image();
                    img.onload = () => resolve(img.complete && img.naturalWidth === 1);
                    img.onerror = () => reject(new Error('img failed'));
                    img.src = '/_solara/cdn/sub@1.0.0/pixel.png';
                });

                // Wasm
                const { instance } = await WebAssembly.instantiateStreaming(fetch('/_solara/cdn/sub@1.0.0/add.wasm'));
                const wasmResult = instance.exports.add(2, 3);

                // Classic Web Worker
                const classicWorker = await new Promise((resolve) => {
                    const w = new Worker('/_solara/cdn/sub@1.0.0/worker.js');
                    const t = setTimeout(() => resolve({ error: 'timeout' }), 5000);
                    w.onmessage = (e) => { clearTimeout(t); w.terminate(); resolve(e.data); };
                    w.onerror = (e) => { clearTimeout(t); w.terminate(); resolve({ error: e.message || e.type }); };
                    w.postMessage('go');
                });

                // Module Web Worker
                const moduleWorker = await new Promise((resolve) => {
                    const w = new Worker('/_solara/cdn/sub@1.0.0/mworker.mjs', { type: 'module' });
                    const t = setTimeout(() => resolve({ error: 'timeout' }), 5000);
                    w.onmessage = (e) => { clearTimeout(t); w.terminate(); resolve(e.data); };
                    w.onerror = (e) => { clearTimeout(t); w.terminate(); resolve({ error: e.message || e.type }); };
                    w.postMessage('go');
                });

                return {
                    script: window.__SUB_SCRIPT_OK === true,
                    moduleScript: window.__SUB_MODULE_OK === true,
                    bareScript: window.__SUB_BARE_OK === true,
                    scopedBareScript: window.__SUB_SCOPED_BARE_OK === true,
                    cssColor,
                    fontStatus,
                    imgOk,
                    wasmResult,
                    classicWorker,
                    moduleWorker,
                    pageOrigin: location.origin,
                };
            }"""
        )

        assert results["script"] is True
        assert results["moduleScript"] is True
        assert results["bareScript"] is True
        assert results["scopedBareScript"] is True
        assert results["cssColor"] == "rgb(12, 34, 56)"
        assert results["fontStatus"] == "loaded"
        assert results["imgOk"] is True
        assert results["wasmResult"] == 5
        assert results["classicWorker"] == {
            "origin": results["pageOrigin"],
            "importOk": True,
            "fetchOk": True,
        }
        assert results["moduleWorker"] == {
            "origin": results["pageOrigin"],
            "fetchOk": True,
        }
