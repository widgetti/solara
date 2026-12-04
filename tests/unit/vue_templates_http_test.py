import gzip
import subprocess
import sys
from unittest.mock import patch

import flask
import ipyvue
import pytest
from starlette.testclient import TestClient

import solara.server.flask as flask_mod
from solara.server import compress, settings, vue_templates
from solara.server.flask import app as flask_app
from solara.server.starlette import app as starlette_app


@pytest.fixture(autouse=True)
def reset_vue_templates(monkeypatch):
    vue_templates.clear()
    monkeypatch.setattr(settings.server, "vue_templates_http", False)
    monkeypatch.setattr(settings.main, "root_path", None)
    monkeypatch.setattr(settings.oauth, "private", False)
    monkeypatch.setattr(settings.server, "http_gzip", True)
    yield
    vue_templates.clear()


def _make_template(tag: str, min_bytes: int = 1200) -> str:
    pad = "<!-- " + ("a" * min_bytes) + " -->"
    return f"<template><div class='{tag}'>{pad}</div></template>"


def test_register_requires_source_path_threshold_and_root_path(monkeypatch):
    big = _make_template("big", min_bytes=300)

    # Dynamic/inline strings without source_path stay on the private comm.
    assert vue_templates.register_template(big) is None
    assert vue_templates.register_template("<div>tiny</div>", source_path="/app/tiny.vue") is None

    url = vue_templates.register_template(big, source_path="/app/big.vue")
    assert url is not None
    assert url.startswith("/_solara/vue-template/")
    assert url.endswith(".vue")

    # Deterministic content addressing
    assert vue_templates.register_template(big, source_path="/app/big.vue") == url

    monkeypatch.setattr(settings.main, "root_path", "/sub/app/")
    url_with_root = vue_templates.register_template(big, source_path="/app/big.vue")
    assert url_with_root == f"/sub/app{url}"


def test_starlette_endpoint_headers_compression_etag_304_skips_compress_and_head():
    source = _make_template("compress-me", min_bytes=1500)
    url = vue_templates.register_template(source, source_path="/app/compress.vue")
    assert url is not None

    client = TestClient(starlette_app)

    # Identity response (explicitly refuse compression)
    resp = client.get(url, headers={"Accept-Encoding": "identity"})
    assert resp.status_code == 200
    assert resp.text == source
    assert resp.headers["content-type"] == "text/plain; charset=utf-8"
    assert resp.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert "vary" in resp.headers and "Accept-Encoding" in resp.headers["vary"]
    assert "content-encoding" not in resp.headers
    etag = resp.headers["etag"]

    # Conditional 304 check runs BEFORE cold compression
    with patch.object(vue_templates, "compress_and_cache", side_effect=AssertionError("should not compress on 304")):
        resp_304 = client.get(url, headers={"Accept-Encoding": "gzip", "If-None-Match": etag})
    assert resp_304.status_code == 304
    assert resp_304.content == b""
    assert resp_304.headers["cache-control"] == "public, max-age=31536000, immutable"

    # Gzip response (cached after first compression)
    resp_gz = client.get(url, headers={"Accept-Encoding": "gzip"})
    assert resp_gz.status_code == 200
    assert resp_gz.headers.get("content-encoding") == "gzip"
    assert resp_gz.text == source
    assert resp_gz.headers["etag"] == f"W/{etag}"

    # HEAD returns headers and content-length without body
    resp_head = client.head(url, headers={"Accept-Encoding": "gzip"})
    assert resp_head.status_code == 200
    assert resp_head.content == b""
    assert int(resp_head.headers["content-length"]) == len(gzip.compress(source.encode("utf-8"), compresslevel=compress.GZIP_LEVEL, mtime=0))


def test_brotli_response_when_available():
    if compress.brotli is None:
        pytest.skip("brotli not installed")
    source = _make_template("br-me", min_bytes=1500)
    url = vue_templates.register_template(source, source_path="/app/br.vue")
    assert url is not None
    filename = url.rsplit("/", 1)[-1]

    body, headers = vue_templates.get_template_response(filename, "gzip, deflate, br")  # type: ignore
    assert headers["Content-Encoding"] == "br"
    assert compress.brotli.decompress(body).decode("utf-8") == source


def test_invalid_or_unknown_filename_returns_404():
    client = TestClient(starlette_app)
    assert client.get("/_solara/vue-template/00000000000000000000000000000000.vue").status_code == 404
    assert client.get("/_solara/vue-template/not-a-hash.vue").status_code == 404
    assert client.get("/_solara/vue-template/..%2Fsecret.vue").status_code == 404


def test_flask_endpoint_serves_respects_q0_head_304_and_fails_closed_private(monkeypatch):
    source = _make_template("flask-tpl", min_bytes=1500)
    url = vue_templates.register_template(source, source_path="/app/flask.vue")
    assert url is not None

    with flask_app.test_client() as client:
        # Explicit refusal gzip;q=0 returns identity on Flask
        resp = client.get(url, headers={"Accept-Encoding": "gzip;q=0, identity;q=1"})
        assert resp.status_code == 200
        assert resp.get_data(as_text=True) == source
        assert "Content-Encoding" not in resp.headers
        assert resp.headers["Cache-Control"] == "public, max-age=31536000, immutable"
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        etag = resp.headers["ETag"]

        resp_304 = client.get(url, headers={"Accept-Encoding": "identity", "If-None-Match": etag})
        assert resp_304.status_code == 304

        resp_head = client.head(url, headers={"Accept-Encoding": "identity"})
        assert resp_head.status_code == 200
        assert resp_head.get_data() == b""
        assert int(resp_head.headers["Content-Length"]) == len(source.encode("utf-8"))

        assert client.get("/_solara/vue-template/00000000000000000000000000000000.vue").status_code == 404

        # Private mode without solara-enterprise fails closed (401)
        monkeypatch.setattr(settings.oauth, "private", True)
        monkeypatch.setattr(flask_mod, "has_solara_enterprise", False)
        assert client.get(url).status_code == 401


def test_flask_mounted_blueprint_prefix(monkeypatch):
    mounted_app = flask.Flask(__name__)
    mounted_app.register_blueprint(flask_mod.blueprint, url_prefix="/subpath")
    source = _make_template("mounted", min_bytes=400)
    monkeypatch.setattr(settings.main, "root_path", "/subpath")

    url = vue_templates.register_template(source, source_path="/app/mounted.vue")
    assert url is not None
    assert url.startswith("/subpath/_solara/vue-template/")

    with mounted_app.test_client() as client:
        resp = client.get(url, headers={"Accept-Encoding": "identity"})
        assert resp.status_code == 200
        assert resp.get_data(as_text=True) == source


def test_lru_eviction_drops_raw_and_compressed(monkeypatch):
    monkeypatch.setattr(vue_templates, "MAX_TEMPLATES", 2)
    t1 = _make_template("t1", min_bytes=1200)
    t2 = _make_template("t2", min_bytes=1200)
    t3 = _make_template("t3", min_bytes=1200)

    u1 = vue_templates.register_template(t1, source_path="/app/t1.vue")
    u2 = vue_templates.register_template(t2, source_path="/app/t2.vue")
    assert u1 is not None and u2 is not None
    f1 = u1.rsplit("/", 1)[-1]
    f2 = u2.rsplit("/", 1)[-1]
    sha2 = f2[:-4]

    # Compress the eviction victim (t2), then touch t1 so t2 is evicted when t3 arrives.
    assert vue_templates.get_template_response(f2, "gzip") is not None
    assert (sha2, "gzip") in vue_templates._compressed
    assert vue_templates.get_template_response(f1, "identity") is not None

    u3 = vue_templates.register_template(t3, source_path="/app/t3.vue")
    assert u3 is not None
    f3 = u3.rsplit("/", 1)[-1]

    assert vue_templates.get_template_response(f2, "identity") is None
    assert (sha2, "gzip") not in vue_templates._compressed
    assert vue_templates._compressed_bytes == 0
    assert vue_templates.get_template_response(f1, "identity") is not None
    assert vue_templates.get_template_response(f3, "identity") is not None


def test_private_oauth_sets_private_cache_control(monkeypatch):
    monkeypatch.setattr(settings.oauth, "private", True)
    source = _make_template("priv", min_bytes=400)
    url = vue_templates.register_template(source, source_path="/app/priv.vue")
    assert url is not None
    filename = url.rsplit("/", 1)[-1]

    res = vue_templates.get_template_response(filename, "identity")
    assert res is not None
    _, headers = res
    assert headers["Cache-Control"] == "private, max-age=31536000, immutable"

    # Starlette returns 401 (not 500) in private mode when auth middleware is absent.
    import solara.server.starlette as starlette_mod

    monkeypatch.setattr(starlette_mod, "has_auth_support", False)
    client = TestClient(starlette_app)
    assert client.get(url).status_code == 401


def test_concurrent_cold_requests_compress_once(monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    source = _make_template("concurrent", min_bytes=1500)
    url = vue_templates.register_template(source, source_path="/app/concurrent.vue")
    assert url is not None
    filename = url.rsplit("/", 1)[-1]
    sha = filename[:-4]
    raw = source.encode("utf-8")

    started = threading.Event()
    release = threading.Event()
    calls = 0
    real_compress = vue_templates.compression.compress_bytes

    def slow_compress(data, encoding, **kwargs):
        nonlocal calls
        calls += 1
        started.set()
        release.wait(timeout=5.0)
        return real_compress(data, encoding, **kwargs)

    monkeypatch.setattr(vue_templates.compression, "compress_bytes", slow_compress)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(vue_templates.compress_and_cache, sha, raw, "gzip")
        assert started.wait(timeout=5.0)
        f2 = pool.submit(vue_templates.compress_and_cache, sha, raw, "gzip")
        release.set()
        b1, b2 = f1.result(timeout=5.0), f2.result(timeout=5.0)

    assert b1 == b2
    assert calls == 1


def test_vue_templates_imports_without_starlette():
    # Flask-only installs do not have starlette; vue_templates and compression must import cleanly.
    code = (
        "import sys; "
        "sys.modules['starlette'] = None; "
        "sys.modules['anyio'] = None; "
        "import solara.server.vue_templates as vt; "
        "assert callable(vt.register_template)"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr


def test_warn_if_unsupported_returns_false_when_ipyvue_lacks_support():
    with patch.object(ipyvue.Template, "class_traits", return_value={"template": object()}):
        assert vue_templates.ipyvue_supports_http_templates() is False
        assert vue_templates.warn_if_unsupported() is False


def test_create_update_template_and_stateless_fallback(monkeypatch):
    from contextlib import nullcontext

    class FakeTemplate:
        def __init__(self, template=None, template_url=None, esm_module=None, **kwargs):
            self.template = template
            self.template_url = template_url
            self.esm_module = esm_module
            self.extra = kwargs
            self.callbacks = []

        @classmethod
        def class_traits(cls):
            return {"template": object(), "template_url": object()}

        def traits(self):
            return self.class_traits()

        def on_msg(self, cb):
            self.callbacks.append(cb)

        def hold_sync(self):
            return nullcontext()

    monkeypatch.setattr(ipyvue, "Template", FakeTemplate)
    monkeypatch.setattr(ipyvue.VueComponent, "class_traits", classmethod(lambda cls: {"component": object(), "component_url": object()}))
    monkeypatch.setattr(settings.server, "vue_templates_http", True)

    v1 = _make_template("v1", min_bytes=400)
    v2 = _make_template("v2", min_bytes=400)
    t = vue_templates.create_template(v1, source_path="/app/demo.vue")
    assert t.template is None
    assert t.template_url is not None
    assert t.callbacks == [vue_templates._handle_template_fallback]

    # Stale URL ignored
    vue_templates._handle_template_fallback(t, {"event": "template_fallback", "url": "/_solara/vue-template/stale.vue"}, [])
    assert t.template is None

    # Matching URL restores inline template
    url_v1 = t.template_url
    vue_templates._handle_template_fallback(t, {"event": "template_fallback", "url": url_v1}, [])
    assert t.template == v1

    # Repeat update with identical content keeps fallback inline text
    vue_templates.update_template(t, v1, source_path="/app/demo.vue")
    assert t.template == v1
    assert t.template_url == url_v1

    # Direct inline override is preserved against delayed fallback, and re-applying v1 restores URL mode
    t.template = "<template><div>override</div></template>"
    vue_templates._handle_template_fallback(t, {"event": "template_fallback", "url": url_v1}, [])
    assert t.template == "<template><div>override</div></template>"
    vue_templates.update_template(t, v1, source_path="/app/demo.vue")
    assert t.template is None
    assert t.template_url == url_v1

    # New content switches to new URL and clears inline text
    vue_templates.update_template(t, v2, source_path="/app/demo.vue")
    assert t.template is None
    assert t.template_url != url_v1
    assert len(t.callbacks) == 1

    # Disabling HTTP templates transitions back to inline and clears URL
    monkeypatch.setattr(settings.server, "vue_templates_http", False)
    vue_templates.update_template(t, v1, source_path="/app/demo.vue")
    assert t.template == v1
    assert t.template_url is None


def test_create_update_component_and_stateless_fallback(monkeypatch):
    from contextlib import nullcontext

    class FakeComponent:
        def __init__(self, name="", component="", component_url=None, source_url=None, **kwargs):
            self.name = name
            self.component = component
            self.component_url = component_url
            self.source_url = source_url
            self.callbacks = []

        @classmethod
        def class_traits(cls):
            return {"component": object(), "component_url": object(), "source_url": object()}

        def traits(self):
            return self.class_traits()

        def on_msg(self, cb):
            self.callbacks.append(cb)

        def hold_sync(self):
            return nullcontext()

    monkeypatch.setattr(ipyvue, "VueComponent", FakeComponent)
    monkeypatch.setattr(ipyvue.Template, "class_traits", classmethod(lambda cls: {"template": object(), "template_url": object()}))
    monkeypatch.setattr(settings.server, "vue_templates_http", True)

    v1 = _make_template("comp-v1", min_bytes=400)
    v2 = _make_template("comp-v2", min_bytes=400)
    c = vue_templates.create_component("my-comp", v1, source_path="/app/comp.vue", source_url="comp.vue")
    assert c.component is None
    assert c.component_url is not None
    assert c.source_url == "comp.vue"
    assert c.callbacks == [vue_templates._handle_component_fallback]

    url_v1 = c.component_url
    vue_templates._handle_component_fallback(c, {"event": "component_fallback", "url": url_v1}, [])
    assert c.component == v1

    # Repeat update preserves fallback inline source
    vue_templates.update_component(c, v1, source_path="/app/comp.vue", source_url="comp.vue")
    assert c.component == v1

    # Inline string override is preserved against delayed fallback, and re-applying v1 restores URL mode
    c.component = "<template><span>override</span></template>"
    vue_templates._handle_component_fallback(c, {"event": "component_fallback", "url": url_v1}, [])
    assert c.component == "<template><span>override</span></template>"
    vue_templates.update_component(c, v1, source_path="/app/comp.vue", source_url="comp.vue")
    assert c.component is None
    assert c.component_url == url_v1

    # Content change switches to v2 URL
    vue_templates.update_component(c, v2, source_path="/app/comp.vue", source_url="comp2.vue")
    assert c.component is None
    assert c.component_url != url_v1
    assert c.source_url == "comp2.vue"
