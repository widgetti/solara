import gzip
import hashlib
import hmac
import logging
import os
import subprocess
import sys
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import flask
import ipyvue
import pytest
from starlette.testclient import TestClient

import solara.server.app as appmod
import solara.server.flask as flask_mod
from solara.components.style import _hash_and_build_style_template
from solara.server import compress, settings, vue_templates
from solara.server.flask import app as flask_app
from solara.server.starlette import app as starlette_app


@pytest.fixture(autouse=True)
def reset_vue_templates(monkeypatch):
    vue_templates.clear()
    monkeypatch.setattr(settings.server, "vue_templates_http", True)
    monkeypatch.setattr(settings.main, "root_path", None)
    monkeypatch.setattr(settings.main, "mode", "development")
    monkeypatch.setattr(settings.oauth, "private", False)
    monkeypatch.setattr(settings.server, "http_gzip", True)
    monkeypatch.setattr(settings.state, "secret_keys", "")
    monkeypatch.setattr(settings.session, "secret_key", settings.SESSION_SECRET_KEY_DEFAULT)
    yield
    vue_templates.clear()


@pytest.fixture
def app_root(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "app_root"
    root.mkdir()
    monkeypatch.setitem(appmod.apps, "__default__", SimpleNamespace(directory=root))
    return root


def _make_template(tag: str, min_bytes: int = 1200) -> str:
    pad = "<!-- " + ("a" * min_bytes) + " -->"
    return f"<template><div class='{tag}'>{pad}</div></template>"


def _write_vue(directory: Path, name: str, tag: str, min_bytes: int = 1200) -> tuple:
    source = _make_template(tag, min_bytes=min_bytes)
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path, source


def _split_url(url: str) -> tuple:
    parsed = urllib.parse.urlsplit(url)
    prefix = "/_solara/vue-template/"
    assert prefix in parsed.path
    rel_key = urllib.parse.unquote(parsed.path.split(prefix, 1)[1])
    qs = urllib.parse.parse_qs(parsed.query)
    version = qs["v"][0] if "v" in qs else None
    sig = qs["sig"][0] if "sig" in qs else None
    return rel_key, version, sig


def _signed_url(rel_key: str, version: str) -> str:
    sig = vue_templates.sign_template_url(rel_key, version)
    return f"/_solara/vue-template/{rel_key}?v={version}&sig={sig}"


def test_register_requires_source_path_allowlisted_root_threshold_and_root_path(app_root: Path, tmp_path: Path, monkeypatch):
    big_path, big = _write_vue(app_root, "big.vue", "big", min_bytes=300)
    tiny_path = app_root / "tiny.vue"
    tiny_path.write_text("<div>tiny</div>", encoding="utf-8")
    outside_path, _ = _write_vue(tmp_path, "outside.vue", "outside", min_bytes=300)
    wrong_ext = app_root / "notes.txt"
    wrong_ext.write_text(big, encoding="utf-8")

    # Dynamic strings, small files, files outside allowlisted roots, and disallowed extensions stay inline.
    assert vue_templates.register_template(big) is None
    assert vue_templates.register_template("<div>tiny</div>", source_path=str(tiny_path)) is None
    assert vue_templates.register_template(big, source_path=str(outside_path)) is None
    assert vue_templates.register_template(big, source_path=str(wrong_ext)) is None
    # Mismatched style/vue extension stays inline.
    assert vue_templates.register_template(big, source_path=str(big_path), is_style=True) is None

    url = vue_templates.register_template(big, source_path=str(big_path))
    assert url is not None
    assert url.startswith("/_solara/vue-template/app/big.vue?v=")
    assert "&sig=" in url

    # Deterministic URL
    assert vue_templates.register_template(big, source_path=str(big_path)) == url

    monkeypatch.setattr(settings.main, "root_path", "/sub/app/")
    url_with_root = vue_templates.register_template(big, source_path=str(big_path))
    assert url_with_root == f"/sub/app{url}"


def test_template_url_uses_session_root_path_and_configured_root_path_wins(no_kernel_context, app_root: Path, monkeypatch):
    import solara.server.kernel as kernel_mod
    import solara.server.kernel_context as kc

    path, source = _write_vue(app_root, "session.vue", "session", min_bytes=300)
    ctx_a = kc.VirtualKernelContext(id="kern-a", kernel=kernel_mod.Kernel(), session_id="sess-a", root_path="/appA", base_url="")
    ctx_b = kc.VirtualKernelContext(id="kern-b", kernel=kernel_mod.Kernel(), session_id="sess-b", root_path="/appB", base_url="")
    try:
        with ctx_a:
            url_a = vue_templates.register_template(source, source_path=str(path))
        with ctx_b:
            url_b = vue_templates.register_template(source, source_path=str(path))
        assert url_a is not None and url_a.startswith("/appA/_solara/vue-template/app/session.vue?v=")
        assert url_b is not None and url_b.startswith("/appB/_solara/vue-template/app/session.vue?v=")
        # outside a kernel context there is no session root path
        url_none = vue_templates.register_template(source, source_path=str(path))
        assert url_none is not None and url_none.startswith("/_solara/vue-template/app/session.vue?v=")

        # SOLARA_ROOT_PATH wins over the session root path
        monkeypatch.setattr(settings.main, "root_path", "/configured/")
        with ctx_a:
            url_configured = vue_templates.register_template(source, source_path=str(path))
        assert url_configured is not None and url_configured.startswith("/configured/_solara/vue-template/app/session.vue?v=")
    finally:
        ctx_a.close()
        ctx_b.close()


def test_starlette_endpoint_headers_compression_etag_304_skips_compress_and_head(app_root: Path):
    path, source = _write_vue(app_root, "sub/compress.vue", "compress-me", min_bytes=1500)
    url = vue_templates.register_template(source, source_path=str(path))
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


def test_cold_worker_serves_app_style_and_package_templates_without_prior_registration(app_root: Path, monkeypatch):
    """Simulate Worker A registering URLs and a cold Worker B (empty RAM cache, shared key) serving them."""
    monkeypatch.setattr(settings.state, "secret_keys", "shared-worker-hmac-secret")
    vue_path, vue_source = _write_vue(app_root, "nested/card.vue", "cold-card", min_bytes=1500)
    css_text = ".cold-style { color: green; }\n" + ("/* pad */\n" * 60)
    css_path = app_root / "styles/theme.css"
    css_path.parent.mkdir(parents=True, exist_ok=True)
    css_path.write_text(css_text, encoding="utf-8")
    _, style_tpl = _hash_and_build_style_template(css_text)

    import solara.components

    pkg_vue = Path(solara.components.__file__).resolve().parent / "markdown.vue"
    pkg_source = pkg_vue.read_text(encoding="utf-8")

    # Worker A emits the signed URLs
    vue_url = vue_templates.register_template(vue_source, source_path=str(vue_path))
    style_url = vue_templates.register_template(style_tpl, source_path=str(css_path), is_style=True)
    pkg_url = vue_templates.register_template(pkg_source, source_path=str(pkg_vue))
    assert vue_url is not None and vue_url.startswith("/_solara/vue-template/app/nested/card.vue?v=")
    assert style_url is not None and style_url.startswith("/_solara/vue-template/app/styles/theme.css?v=")
    assert pkg_url is not None and pkg_url.startswith("/_solara/vue-template/pkg/solara/components/markdown.vue?v=")

    # Clear process-local RAM cache to simulate cold Worker B
    vue_templates.clear()
    client = TestClient(starlette_app)

    for url, expected in [(vue_url, vue_source), (style_url, style_tpl), (pkg_url, pkg_source)]:
        resp = client.get(url, headers={"Accept-Encoding": "identity"})
        assert resp.status_code == 200
        assert resp.text == expected
        assert resp.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_hmac_rejects_unsigned_or_tampered_requests_before_touching_finders_or_disk(app_root: Path, monkeypatch):
    monkeypatch.setattr(settings.state, "secret_keys", "strict-test-secret")
    path, source = _write_vue(app_root, "signed.vue", "signed", min_bytes=400)
    url = vue_templates.register_template(source, source_path=str(path))
    assert url is not None
    rel_key, version, sig = _split_url(url)
    base_path = url.split("?", 1)[0]

    tampered_urls = [
        base_path,
        f"{base_path}?v={version}",
        f"{base_path}?sig={sig}",
        f"{base_path}?v={version}&sig={'0' * 32}",
        f"{base_path}?v={version}&sig=%C3%A9",
        f"{base_path}?v={version}&sig=" + urllib.parse.quote("é" * 32),
        f"{base_path}?v=00000000000000000000000000000000&sig={sig}",
        f"/_solara/vue-template/pkg/solara/components/markdown.vue?v={version}&sig={sig}",
    ]

    starlette_client = TestClient(starlette_app)
    with patch.object(vue_templates, "lookup_template", side_effect=AssertionError("must verify HMAC before lookup")):
        with patch.object(vue_templates, "resolve_rel_key", side_effect=AssertionError("must verify HMAC before resolve")):
            for bad_url in tampered_urls:
                assert starlette_client.get(bad_url).status_code == 404, f"expected 404 for {bad_url}"
            with flask_app.test_client() as flask_client:
                for bad_url in tampered_urls:
                    assert flask_client.get(bad_url).status_code == 404, f"expected 404 on flask for {bad_url}"

    # Verify default "change me" placeholder is rejected in both session and state keys.
    payload = vue_templates._HMAC_DOMAIN + rel_key.encode("utf-8") + b"\x00" + version.encode("utf-8")
    derived_default_key = vue_templates._derive_signing_key(settings.SESSION_SECRET_KEY_DEFAULT.encode("utf-8"))
    forged_default_sig = hmac.new(derived_default_key, payload, hashlib.sha256).hexdigest()[:32]

    monkeypatch.setattr(settings.state, "secret_keys", "")
    monkeypatch.setattr(settings.session, "secret_key", settings.SESSION_SECRET_KEY_DEFAULT)
    assert starlette_client.get(f"{base_path}?v={version}&sig={forged_default_sig}").status_code == 404

    monkeypatch.setattr(settings.state, "secret_keys", f"real-key,{settings.SESSION_SECRET_KEY_DEFAULT}")
    assert starlette_client.get(f"{base_path}?v={version}&sig={forged_default_sig}").status_code == 404
    monkeypatch.setattr(settings.state, "secret_keys", settings.SESSION_SECRET_KEY_DEFAULT)
    assert starlette_client.get(f"{base_path}?v={version}&sig={forged_default_sig}").status_code == 404


def test_hmac_key_separation_blocks_state_session_hmac_oracle(app_root: Path, monkeypatch):
    """solara.state.envelope.session_hmac must not forge template signatures or recover the derived key."""
    from solara.state import envelope

    monkeypatch.setattr(settings.state, "secret_keys", "shared-secret-key")
    path, source = _write_vue(app_root, "oracle.vue", "oracle", min_bytes=400)
    url = vue_templates.register_template(source, source_path=str(path))
    assert url is not None
    rel_key, version, valid_sig = _split_url(url)

    # Attempt 1: feed the exact template signing payload to session_hmac
    oracle_payload_str = (vue_templates._HMAC_DOMAIN + rel_key.encode("utf-8") + b"\x00" + version.encode("utf-8")).decode("utf-8")
    oracle_sig = envelope.session_hmac(oracle_payload_str).hex()[:32]
    assert oracle_sig != valid_sig
    assert vue_templates.verify_template_signature(rel_key, version, oracle_sig) is False

    # Attempt 2: feed the HKDF salt string to session_hmac; it must not match the derived subkey
    derived_key = vue_templates._derive_signing_key(b"shared-secret-key")
    oracle_key = envelope.session_hmac(vue_templates._HMAC_KEY_SALT.decode("utf-8"))
    assert oracle_key != derived_key
    forged_from_oracle_key = hmac.new(oracle_key, oracle_payload_str.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    assert vue_templates.verify_template_signature(rel_key, version, forged_from_oracle_key) is False


def test_hmac_key_rotation_session_fallback_and_prod_warning(app_root: Path, monkeypatch, caplog):
    path, source = _write_vue(app_root, "rotate.vue", "rotate", min_bytes=400)
    client = TestClient(starlette_app)

    # Sign under old key
    monkeypatch.setattr(settings.state, "secret_keys", "old-key")
    url_old = vue_templates.register_template(source, source_path=str(path))
    assert url_old is not None

    # Rotate: sign-first with new-key, verify-any accepts both new-key and old-key
    monkeypatch.setattr(settings.state, "secret_keys", "new-key, old-key")
    url_new = vue_templates.register_template(source, source_path=str(path))
    assert url_new is not None and url_new != url_old
    assert client.get(url_old, headers={"Accept-Encoding": "identity"}).status_code == 200
    assert client.get(url_new, headers={"Accept-Encoding": "identity"}).status_code == 200

    # Drop old-key: old URL now returns 404 while new URL keeps working
    monkeypatch.setattr(settings.state, "secret_keys", "new-key")
    assert client.get(url_old, headers={"Accept-Encoding": "identity"}).status_code == 404
    assert client.get(url_new, headers={"Accept-Encoding": "identity"}).status_code == 200

    # Fallback to non-default SOLARA_SESSION_SECRET_KEY when state secret_keys is empty
    monkeypatch.setattr(settings.state, "secret_keys", "")
    monkeypatch.setattr(settings.session, "secret_key", "custom-session-secret")
    url_sess = vue_templates.register_template(source, source_path=str(path))
    assert url_sess is not None
    assert client.get(url_sess, headers={"Accept-Encoding": "identity"}).status_code == 200

    # Rolling deploy transition: adding SOLARA_STATE_SECRET_KEYS signs with state key
    # while still verifying in-flight URLs signed with the existing session secret.
    monkeypatch.setattr(settings.state, "secret_keys", "new-state-secret")
    url_state = vue_templates.register_template(source, source_path=str(path))
    assert url_state is not None and url_state != url_sess
    assert client.get(url_sess, headers={"Accept-Encoding": "identity"}).status_code == 200
    assert client.get(url_state, headers={"Accept-Encoding": "identity"}).status_code == 200

    # Production warning when no shared secret is configured (including placeholder-only state key)
    monkeypatch.setattr(settings.state, "secret_keys", settings.SESSION_SECRET_KEY_DEFAULT)
    monkeypatch.setattr(settings.session, "secret_key", settings.SESSION_SECRET_KEY_DEFAULT)
    monkeypatch.setattr(settings.main, "mode", "production")
    with patch.object(vue_templates, "ipyvue_supports_http_templates", return_value=True):
        with caplog.at_level(logging.WARNING, logger="solara.server.vue_templates"):
            assert vue_templates.warn_if_unsupported() is True
    assert any("ephemeral HMAC key" in rec.message for rec in caplog.records)


def test_fastapi_entrypoint_logs_ephemeral_key_warning(monkeypatch, caplog):
    import importlib

    try:
        import fastapi  # noqa: F401
    except ImportError:
        fake_fastapi = SimpleNamespace(FastAPI=lambda **kwargs: SimpleNamespace(**kwargs))
        monkeypatch.setitem(sys.modules, "fastapi", fake_fastapi)  # type: ignore[arg-type]
        monkeypatch.delitem(sys.modules, "solara.server.fastapi", raising=False)

    monkeypatch.setattr(settings.server, "vue_templates_http", True)
    monkeypatch.setattr(settings.state, "secret_keys", "")
    monkeypatch.setattr(settings.session, "secret_key", settings.SESSION_SECRET_KEY_DEFAULT)
    monkeypatch.setattr(settings.main, "mode", "production")
    with patch.object(vue_templates, "ipyvue_supports_http_templates", return_value=True):
        with caplog.at_level(logging.WARNING, logger="solara.server.vue_templates"):
            if "solara.server.fastapi" in sys.modules:
                importlib.reload(sys.modules["solara.server.fastapi"])
            else:
                importlib.import_module("solara.server.fastapi")
    if not hasattr(sys.modules.get("fastapi"), "__file__"):
        sys.modules.pop("solara.server.fastapi", None)
    assert any("ephemeral HMAC key" in rec.message for rec in caplog.records)


def test_signed_version_mismatch_prevents_cache_poisoning(app_root: Path, monkeypatch):
    """During a rolling deploy, a valid signed URL for a newer hash served by an old worker sends no-store."""
    monkeypatch.setattr(settings.state, "secret_keys", "shared-rollout-key")
    path, source = _write_vue(app_root, "versioned.vue", "versioned", min_bytes=1500)
    url = vue_templates.register_template(source, source_path=str(path))
    assert url is not None
    rel_key, _, _ = _split_url(url)

    client = TestClient(starlette_app)
    resp_ok = client.get(url, headers={"Accept-Encoding": "identity"})
    assert resp_ok.status_code == 200
    assert resp_ok.headers["cache-control"] == "public, max-age=31536000, immutable"
    etag = resp_ok.headers["etag"]

    # Valid signature for a different version hash (simulates newer revision sending ?v=new&sig=valid)
    stale_url = _signed_url(rel_key, "00000000000000000000000000000000")
    resp_mismatch = client.get(stale_url, headers={"Accept-Encoding": "identity", "If-None-Match": etag})
    assert resp_mismatch.status_code == 200
    assert resp_mismatch.text == source
    assert resp_mismatch.headers["cache-control"] == "no-store"
    assert "etag" not in resp_mismatch.headers


def test_dev_mode_reloads_disk_edits_while_prod_mode_uses_ram_cache(app_root: Path, monkeypatch):
    path, v1 = _write_vue(app_root, "editable.vue", "v1", min_bytes=400)
    url_v1 = vue_templates.register_template(v1, source_path=str(path))
    assert url_v1 is not None

    client = TestClient(starlette_app)
    assert client.get(url_v1, headers={"Accept-Encoding": "identity"}).text == v1

    v2 = _make_template("v2-edited-longer", min_bytes=420)
    path.write_text(v2, encoding="utf-8")

    # Dev mode notices the disk edit; old signed ?v= gets updated bytes with no-store.
    resp_dev = client.get(url_v1, headers={"Accept-Encoding": "identity"})
    assert resp_dev.status_code == 200
    assert resp_dev.text == v2
    assert resp_dev.headers["cache-control"] == "no-store"

    # Prod mode caches in RAM without stat/re-reading on every request.
    monkeypatch.setattr(settings.main, "mode", "production")
    url_v2 = vue_templates.register_template(v2, source_path=str(path))
    assert url_v2 is not None
    v3 = _make_template("v3-prod-ignored", min_bytes=440)
    path.write_text(v3, encoding="utf-8")
    resp_prod = client.get(url_v2, headers={"Accept-Encoding": "identity"})
    assert resp_prod.status_code == 200
    assert resp_prod.text == v2
    assert resp_prod.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_brotli_response_when_available(app_root: Path):
    if compress.brotli is None:
        pytest.skip("brotli not installed")
    path, source = _write_vue(app_root, "br.vue", "br-me", min_bytes=1500)
    url = vue_templates.register_template(source, source_path=str(path))
    assert url is not None
    rel_key, version, sig = _split_url(url)

    body, headers = vue_templates.get_template_response(rel_key, "gzip, deflate, br", version=version, sig=sig)  # type: ignore
    assert headers["Content-Encoding"] == "br"
    assert headers["Cache-Control"] == "public, max-age=31536000, immutable"
    assert compress.brotli.decompress(body).decode("utf-8") == source


def test_security_rejects_traversal_symlinks_hidden_files_and_non_packages_even_if_signed(app_root: Path, tmp_path: Path, monkeypatch):
    """Defense in depth: even with a valid HMAC signature, path/extension/symlink checks still reject bad paths."""
    secret_py = app_root / "secret.py"
    secret_py.write_text("SECRET = 'nope'\n" * 50, encoding="utf-8")
    hidden_vue = app_root / ".git" / "hidden.vue"
    hidden_vue.parent.mkdir()
    hidden_vue.write_text(_make_template("hidden", min_bytes=400), encoding="utf-8")
    outside_vue, _ = _write_vue(tmp_path, "outside_secret.vue", "outside", min_bytes=400)

    # Non-package directory on sys.path (no __init__.py) must not be servable via pkg/
    non_pkg_dir = tmp_path / "syspath_root" / "plain_dir"
    non_pkg_dir.mkdir(parents=True)
    (non_pkg_dir / "leak.vue").write_text(_make_template("leak", min_bytes=400), encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path / "syspath_root"))

    # Regular package on sys.path (with __init__.py) not yet in sys.modules IS servable via pkg/ when signed
    real_pkg_dir = tmp_path / "syspath_root" / "solara_test_cold_pkg"
    real_pkg_dir.mkdir(parents=True)
    (real_pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    pkg_tpl_source = _make_template("cold-pkg", min_bytes=400)
    (real_pkg_dir / "widget.vue").write_text(pkg_tpl_source, encoding="utf-8")
    assert "solara_test_cold_pkg" not in sys.modules

    if hasattr(os, "symlink"):
        try:
            os.symlink(str(outside_vue), str(app_root / "escape_link.vue"))
            os.symlink(str(secret_py), str(app_root / "ext_swap.vue"))
            os.symlink(str(hidden_vue), str(app_root / "hidden_link.vue"))
            has_symlinks = True
        except OSError:
            has_symlinks = False
    else:
        has_symlinks = False

    client = TestClient(starlette_app)
    dummy_v = "0" * 32
    blocked_keys = [
        "app/missing.vue",
        "app/secret.py",
        "app/.git/hidden.vue",
        "app/..%2Foutside_secret.vue",
        "app/..\\outside_secret.vue",
        "unknown/foo.vue",
        "pkg/plain_dir/leak.vue",
        "pkg/solara/..%2Fsolara/components/markdown.vue",
        "00000000000000000000000000000000.vue",
    ]
    if has_symlinks:
        blocked_keys.extend(
            [
                "app/escape_link.vue",
                "app/ext_swap.vue",
                "app/hidden_link.vue",
            ]
        )

    for bad_key in blocked_keys:
        decoded_key = urllib.parse.unquote(bad_key)
        sig = vue_templates.sign_template_url(decoded_key, dummy_v)
        bad_url = f"/_solara/vue-template/{bad_key}?v={dummy_v}&sig={sig}"
        assert client.get(bad_url).status_code == 404, f"expected 404 for {bad_url}"

    assert vue_templates.resolve_rel_key("pkg/solara/../solara/components/markdown.vue") is None

    # Regular package not yet imported on this worker resolves when validly signed without executing __init__.py
    pkg_sha = hashlib.sha256(pkg_tpl_source.encode("utf-8")).hexdigest()[:32]
    resp_pkg = client.get(_signed_url("pkg/solara_test_cold_pkg/widget.vue", pkg_sha), headers={"Accept-Encoding": "identity"})
    assert resp_pkg.status_code == 200
    assert resp_pkg.text == pkg_tpl_source
    assert "solara_test_cold_pkg" not in sys.modules


def test_flask_endpoint_serves_respects_q0_head_304_version_and_fails_closed_private(app_root: Path, monkeypatch):
    path, source = _write_vue(app_root, "flask.vue", "flask-tpl", min_bytes=1500)
    url = vue_templates.register_template(source, source_path=str(path))
    assert url is not None
    rel_key, _, _ = _split_url(url)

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

        # Stale signed ?v= on Flask sends no-store
        resp_stale = client.get(_signed_url(rel_key, "deadbeef"), headers={"Accept-Encoding": "identity"})
        assert resp_stale.status_code == 200
        assert resp_stale.headers["Cache-Control"] == "no-store"

        assert client.get(_signed_url("app/missing.vue", "0" * 32)).status_code == 404

        # Private mode without solara-enterprise fails closed (401)
        monkeypatch.setattr(settings.oauth, "private", True)
        monkeypatch.setattr(flask_mod, "has_solara_enterprise", False)
        assert client.get(url).status_code == 401


def test_flask_mounted_blueprint_prefix(app_root: Path, monkeypatch):
    mounted_app = flask.Flask(__name__)
    mounted_app.register_blueprint(flask_mod.blueprint, url_prefix="/subpath")
    path, source = _write_vue(app_root, "mounted.vue", "mounted", min_bytes=400)
    monkeypatch.setattr(settings.main, "root_path", "/subpath")

    url = vue_templates.register_template(source, source_path=str(path))
    assert url is not None
    assert url.startswith("/subpath/_solara/vue-template/app/mounted.vue?v=")

    with mounted_app.test_client() as client:
        resp = client.get(url, headers={"Accept-Encoding": "identity"})
        assert resp.status_code == 200
        assert resp.get_data(as_text=True) == source


def test_lru_eviction_drops_raw_and_compressed_and_reloads_from_disk(app_root: Path, monkeypatch):
    monkeypatch.setattr(vue_templates, "MAX_TEMPLATES", 2)
    p1, t1 = _write_vue(app_root, "t1.vue", "t1", min_bytes=1200)
    p2, t2 = _write_vue(app_root, "t2.vue", "t2", min_bytes=1200)
    p3, t3 = _write_vue(app_root, "t3.vue", "t3", min_bytes=1200)

    u1 = vue_templates.register_template(t1, source_path=str(p1))
    u2 = vue_templates.register_template(t2, source_path=str(p2))
    assert u1 is not None and u2 is not None
    k1, v1, s1 = _split_url(u1)
    k2, v2, s2 = _split_url(u2)

    # Compress the eviction victim (t2), then touch t1 so t2 is evicted when t3 arrives.
    assert vue_templates.get_template_response(k2, "gzip", version=v2, sig=s2) is not None
    assert (v2, "gzip") in vue_templates._compressed
    assert vue_templates.get_template_response(k1, "identity", version=v1, sig=s1) is not None

    u3 = vue_templates.register_template(t3, source_path=str(p3))
    assert u3 is not None
    k3, v3, s3 = _split_url(u3)

    assert k2 not in vue_templates._templates
    assert (v2, "gzip") not in vue_templates._compressed
    assert vue_templates._compressed_bytes == 0
    # Even after LRU eviction, disk-backed lookup reloads t2 cleanly on demand.
    reloaded = vue_templates.get_template_response(k2, "identity", version=v2, sig=s2)
    assert reloaded is not None and reloaded[0].decode("utf-8") == t2
    assert vue_templates.get_template_response(k3, "identity", version=v3, sig=s3) is not None


def test_private_oauth_sets_private_cache_control(app_root: Path, monkeypatch):
    monkeypatch.setattr(settings.oauth, "private", True)
    path, source = _write_vue(app_root, "priv.vue", "priv", min_bytes=400)
    url = vue_templates.register_template(source, source_path=str(path))
    assert url is not None
    rel_key, version, sig = _split_url(url)

    res = vue_templates.get_template_response(rel_key, "identity", version=version, sig=sig)
    assert res is not None
    _, headers = res
    assert headers["Cache-Control"] == "private, max-age=31536000, immutable"

    # Starlette returns 401 (not 500) in private mode when auth middleware is absent.
    import solara.server.starlette as starlette_mod

    monkeypatch.setattr(starlette_mod, "has_auth_support", False)
    client = TestClient(starlette_app)
    assert client.get(url).status_code == 401


def test_disabled_setting_returns_404_on_starlette_flask_and_cache(app_root: Path, monkeypatch):
    path, source = _write_vue(app_root, "gated.vue", "gated", min_bytes=400)
    url = vue_templates.register_template(source, source_path=str(path))
    assert url is not None
    rel_key, version, sig = _split_url(url)

    # Disabling vue_templates_http must return 404 for both cached entries and cold package lookups.
    monkeypatch.setattr(settings.main, "mode", "production")
    monkeypatch.setattr(settings.server, "vue_templates_http", False)

    assert vue_templates.get_cached_entry(rel_key) is None
    assert vue_templates.lookup_template(rel_key) is None
    assert vue_templates.prepare_cached_template_response(rel_key, version=version, sig=sig) is None
    assert vue_templates.prepare_template_response(rel_key, version=version, sig=sig) is None
    pkg_url = _signed_url("pkg/solara/components/markdown.vue", "0" * 32)
    assert vue_templates.prepare_template_response("pkg/solara/components/markdown.vue", version="0" * 32, sig=_split_url(pkg_url)[2]) is None

    starlette_client = TestClient(starlette_app)
    assert starlette_client.get(url).status_code == 404
    assert starlette_client.get(pkg_url).status_code == 404

    with flask_app.test_client() as flask_client:
        assert flask_client.get(url).status_code == 404
        assert flask_client.get(pkg_url).status_code == 404


def test_prod_path_mapping_is_memoized(monkeypatch):
    import solara.components

    monkeypatch.setattr(settings.main, "mode", "production")
    pkg_vue = Path(solara.components.__file__).resolve().parent / "markdown.vue"
    source = pkg_vue.read_text(encoding="utf-8")

    calls = 0
    real_compute = vue_templates._compute_path_to_rel_key

    def counted_compute(source_path: str, *, is_style: bool = False):
        nonlocal calls
        calls += 1
        return real_compute(source_path, is_style=is_style)

    monkeypatch.setattr(vue_templates, "_compute_path_to_rel_key", counted_compute)
    u1 = vue_templates.register_template(source, source_path=str(pkg_vue))
    u2 = vue_templates.register_template(source, source_path=str(pkg_vue))
    assert u1 is not None and u1 == u2
    assert calls == 1


def test_runtime_mutated_pkg_path_and_broken_proxy_module(tmp_path: Path, monkeypatch):
    import solara

    extra_dir = tmp_path / "runtime_ext"
    extra_dir.mkdir()
    extra_vue, extra_source = _write_vue(extra_dir, "extra.vue", "runtime-ext", min_bytes=400)

    # Runtime __path__ mutation must not emit a URL a cold worker cannot discover via sys.meta_path.
    orig_path = list(solara.__path__)
    monkeypatch.setattr(solara, "__path__", orig_path + [str(extra_dir)])
    assert vue_templates.register_template(extra_source, source_path=str(extra_vue)) is None
    assert vue_templates.resolve_rel_key("pkg/solara/extra.vue") is None

    # A broken proxy module in sys.modules whose __getattr__ raises must not break registration.
    class _BrokenProxy:
        def __getattr__(self, name: str):
            raise RuntimeError(f"boom accessing {name}")

    monkeypatch.setitem(sys.modules, "solara_broken_proxy_test_mod", _BrokenProxy())
    import solara.components

    pkg_vue = Path(solara.components.__file__).resolve().parent / "markdown.vue"
    pkg_url = vue_templates.register_template(pkg_vue.read_text(encoding="utf-8"), source_path=str(pkg_vue))
    assert pkg_url is not None and pkg_url.startswith("/_solara/vue-template/pkg/solara/components/markdown.vue?v=")


def test_symlink_loop_returns_404(app_root: Path):
    if not hasattr(os, "symlink"):
        pytest.skip("symlinks unavailable")
    loop_a = app_root / "loop_a.vue"
    loop_b = app_root / "loop_b.vue"
    try:
        os.symlink(str(loop_b), str(loop_a))
        os.symlink(str(loop_a), str(loop_b))
    except OSError:
        pytest.skip("symlinks unavailable")

    assert vue_templates.resolve_rel_key("app/loop_a.vue") is None
    assert vue_templates.register_template(_make_template("loop", min_bytes=400), source_path=str(loop_a)) is None
    client = TestClient(starlette_app)
    assert client.get(_signed_url("app/loop_a.vue", "0" * 32)).status_code == 404


def test_concurrent_cold_requests_compress_once(app_root: Path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    path, source = _write_vue(app_root, "concurrent.vue", "concurrent", min_bytes=1500)
    url = vue_templates.register_template(source, source_path=str(path))
    assert url is not None
    _, sha, _ = _split_url(url)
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


def test_create_and_update_template(app_root: Path, monkeypatch):
    from contextlib import nullcontext

    class FakeTemplate:
        def __init__(self, template=None, template_url=None, esm_module=None, **kwargs):
            self.template = template
            self.template_url = template_url
            self.esm_module = esm_module
            self.extra = kwargs

        @classmethod
        def class_traits(cls):
            return {"template": object(), "template_url": object()}

        def traits(self):
            return self.class_traits()

        def hold_sync(self):
            return nullcontext()

    monkeypatch.setattr(ipyvue, "Template", FakeTemplate)
    monkeypatch.setattr(ipyvue.VueComponent, "class_traits", classmethod(lambda cls: {"component": object(), "component_url": object()}))
    monkeypatch.setattr(settings.server, "vue_templates_http", True)

    path, v1 = _write_vue(app_root, "demo.vue", "v1", min_bytes=400)
    v2 = _make_template("v2", min_bytes=400)
    t = vue_templates.create_template(v1, source_path=str(path))
    assert t.template is None
    assert t.template_url is not None and t.template_url.startswith("/_solara/vue-template/app/demo.vue?v=")
    url_v1 = t.template_url

    path.write_text(v2, encoding="utf-8")
    vue_templates.update_template(t, v2, source_path=str(path))
    assert t.template is None
    assert t.template_url != url_v1

    monkeypatch.setattr(settings.server, "vue_templates_http", False)
    vue_templates.update_template(t, v1, source_path=str(path))
    assert t.template == v1
    assert t.template_url is None


def test_create_and_update_component(app_root: Path, monkeypatch):
    from contextlib import nullcontext

    class FakeComponent:
        def __init__(self, name="", component="", component_url=None, source_url=None, **kwargs):
            self.name = name
            self.component = component
            self.component_url = component_url
            self.source_url = source_url

        @classmethod
        def class_traits(cls):
            return {"component": object(), "component_url": object(), "source_url": object()}

        def traits(self):
            return self.class_traits()

        def hold_sync(self):
            return nullcontext()

    monkeypatch.setattr(ipyvue, "VueComponent", FakeComponent)
    monkeypatch.setattr(ipyvue.Template, "class_traits", classmethod(lambda cls: {"template": object(), "template_url": object()}))
    monkeypatch.setattr(settings.server, "vue_templates_http", True)

    path, v1 = _write_vue(app_root, "comp.vue", "comp-v1", min_bytes=400)
    v2 = _make_template("comp-v2", min_bytes=400)
    c = vue_templates.create_component("my-comp", v1, source_path=str(path), source_url="comp.vue")
    assert c.component is None
    assert c.component_url is not None and c.component_url.startswith("/_solara/vue-template/app/comp.vue?v=")
    assert c.source_url == "comp.vue"
    url_v1 = c.component_url

    path.write_text(v2, encoding="utf-8")
    vue_templates.update_component(c, v2, source_path=str(path), source_url="comp2.vue")
    assert c.component is None
    assert c.component_url != url_v1
    assert c.source_url == "comp2.vue"

    monkeypatch.setattr(settings.server, "vue_templates_http", False)
    vue_templates.update_component(c, v1, source_path=str(path), source_url="comp.vue")
    assert c.component == v1
    assert c.component_url is None
