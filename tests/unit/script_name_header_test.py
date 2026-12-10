import collections
import contextvars
import json
import logging
import re
import subprocess
import sys
from typing import Any, Optional
from unittest.mock import Mock

import pytest
from starlette.applications import Starlette
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import solara.routing
import solara.server.app
import solara.server.kernel as kernel_mod
import solara.server.kernel_context as kc
import solara.server.server
import solara.server.settings
import solara.server.starlette


@pytest.fixture
def dummy_app(no_kernel_context, monkeypatch, tmp_path):
    app_file = tmp_path / "app.py"
    app_file.write_text("import solara\n@solara.component\ndef Page():\n    solara.Text('hello')\n")
    app_script = solara.server.app.AppScript(str(app_file))
    monkeypatch.setitem(solara.server.app.apps, "__default__", app_script)
    monkeypatch.setattr(solara.server.settings.main, "root_path", None)
    monkeypatch.setattr(solara.server.settings.main, "base_url", "")
    monkeypatch.setattr(solara.server.server, "_session_request_urls", collections.OrderedDict())
    try:
        yield app_script
    finally:
        app_script.close()


@pytest.fixture
def starlette_root_client(dummy_app):
    app = Starlette(
        routes=[
            Route("/", solara.server.starlette.root),
            Route("/{fullpath:path}", solara.server.starlette.root),
        ]
    )
    return TestClient(app)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        pytest.param("/solara", "/solara", id="simple"),
        pytest.param("/solara/", "/solara", id="trailing-slash"),
        pytest.param("/", "", id="root-slash"),
        pytest.param("/a/b-c_1.0/~user/proxy/8765", "/a/b-c_1.0/~user/proxy/8765", id="nested"),
        pytest.param("/user/demo@example.test/proxy/8765", "/user/demo@example.test/proxy/8765", id="literal-at"),
        pytest.param("/user/alice%40example.com/app", "/user/alice%40example.com/app", id="percent-encoded"),
        pytest.param("", None, id="empty"),
        pytest.param("solara", None, id="no-leading-slash"),
        pytest.param("//attacker.example", None, id="protocol-relative"),
        pytest.param("///attacker.example", None, id="triple-slash"),
        pytest.param("/\\attacker.example", None, id="backslash"),
        pytest.param("https://attacker.example", None, id="scheme-https"),
        pytest.param("http://attacker.example/app", None, id="scheme-http"),
        pytest.param("javascript:alert(1)", None, id="javascript-scheme"),
        pytest.param("/foo:bar", None, id="colon"),
        pytest.param('/foo"onclick=alert(1)', None, id="double-quote"),
        pytest.param("/foo'alert(1)", None, id="single-quote"),
        pytest.param("/foo<script>alert(1)</script>", None, id="angle-brackets"),
        pytest.param("/foo\r\nX-Test: 1", None, id="crlf"),
        pytest.param("/foo\x00bar", None, id="nul"),
        pytest.param("/foo bar", None, id="space"),
        pytest.param("/foo?a=1", None, id="query"),
        pytest.param("/foo#frag", None, id="fragment"),
        pytest.param("/foo//bar", None, id="double-slash-middle"),
        pytest.param("/../evil", None, id="dotdot-leading"),
        pytest.param("/app/../evil", None, id="dotdot-middle"),
        pytest.param("/app/./evil", None, id="dot-segment"),
        pytest.param("/%2e%2e/x", None, id="encoded-dotdot"),
        pytest.param("/%2E/x", None, id="encoded-dot-upper"),
        pytest.param("/app/.%2e/x", None, id="mixed-encoded-dotdot"),
        pytest.param("/app/%2e%2e%2fx", None, id="encoded-dotdot-slash"),
        pytest.param("/foo\u2028bar", None, id="unicode-line-sep"),
    ],
)
def test_validate_root_path(raw: str, expected: Optional[str]):
    assert solara.server.server.validate_root_path(raw) == expected


def test_script_name_header_does_not_poison_later_requests(starlette_root_client, caplog):
    with caplog.at_level(logging.WARNING, logger="solara.server.fastapi"):
        r1 = starlette_root_client.get("/", headers={"x-script-name": "//attacker.example"})
    assert r1.status_code == 200
    assert "//attacker.example" not in r1.text
    assert 'solara.rootPath = "";' in r1.text
    assert any("ignoring invalid x-script-name header" in r.getMessage() for r in caplog.records)
    vary = r1.headers.get("vary", "")
    assert "Script-Name" in vary and "X-Script-Name" in vary

    # A second visitor without the header must never see any value from the first request.
    r2 = starlette_root_client.get("/")
    assert r2.status_code == 200
    assert "//attacker.example" not in r2.text
    assert 'solara.rootPath = "";' in r2.text
    assert solara.server.settings.main.root_path is None

    # Same check for the unprefixed script-name header, and long invalid values are truncated in logs.
    long_bad = "//" + ("a" * 300)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="solara.server.fastapi"):
        r3 = starlette_root_client.get("/", headers={"script-name": long_bad})
    assert r3.status_code == 200
    assert long_bad not in r3.text
    assert solara.server.settings.main.root_path is None
    assert any("...(truncated)" in r.getMessage() for r in caplog.records)


def test_valid_script_name_header_is_per_request_only(starlette_root_client):
    r1 = starlette_root_client.get("/", headers={"x-script-name": "/solara"})
    assert r1.status_code == 200
    assert 'solara.rootPath = "/solara";' in r1.text
    assert 'solara.cdn = "/solara/_solara/cdn";' in r1.text
    assert solara.server.settings.main.root_path is None

    # JupyterHub path with literal '@' is accepted.
    r_at = starlette_root_client.get("/", headers={"x-script-name": "/user/demo@example.test/proxy/8765"})
    assert r_at.status_code == 200
    assert 'solara.rootPath = "/user/demo@example.test/proxy/8765";' in r_at.text

    # Next request without the header gets the default root path, not /solara.
    r2 = starlette_root_client.get("/")
    assert r2.status_code == 200
    assert 'solara.rootPath = "";' in r2.text
    assert 'solara.cdn = "/_solara/cdn";' in r2.text

    # Trailing slash is normalized.
    r3 = starlette_root_client.get("/", headers={"script-name": "/other/"})
    assert r3.status_code == 200
    assert 'solara.rootPath = "/other";' in r3.text

    # An invalid x-script-name does not fall back to script-name.
    r4 = starlette_root_client.get("/", headers={"x-script-name": "//evil.example", "script-name": "/legit"})
    assert r4.status_code == 200
    assert 'solara.rootPath = "";' in r4.text
    assert "//evil.example" not in r4.text


def test_explicit_root_path_and_asgi_root_path_override_headers(dummy_app, monkeypatch):
    app = Starlette(
        routes=[
            Route("/", solara.server.starlette.root),
            Route("/{fullpath:path}", solara.server.starlette.root),
        ]
    )
    client = TestClient(app)

    # Configured SOLARA_ROOT_PATH="/configured" cannot be overridden by headers.
    monkeypatch.setattr(solara.server.settings.main, "root_path", "/configured")
    r = client.get("/", headers={"x-script-name": "/other", "script-name": "/other2"})
    assert r.status_code == 200
    assert 'solara.rootPath = "/configured";' in r.text

    # Configured SOLARA_ROOT_PATH="" (domain root) cannot be overridden by headers.
    monkeypatch.setattr(solara.server.settings.main, "root_path", "")
    r = client.get("/", headers={"x-script-name": "/other", "script-name": "/other2"})
    assert r.status_code == 200
    assert 'solara.rootPath = "";' in r.text

    # Mounted Starlette app (ASGI root_path="/mounted") cannot be overridden by headers
    # and never writes process-wide state (two mounts in one process stay isolated).
    monkeypatch.setattr(solara.server.settings.main, "root_path", None)
    mounted_app = Starlette(
        routes=[
            Mount(
                "/mounted",
                routes=[
                    Route("/", solara.server.starlette.root),
                    Route("/{fullpath:path}", solara.server.starlette.root),
                ],
            ),
            Mount(
                "/other-mount",
                routes=[
                    Route("/", solara.server.starlette.root),
                    Route("/{fullpath:path}", solara.server.starlette.root),
                ],
            ),
        ]
    )
    mounted_client = TestClient(mounted_app)
    r = mounted_client.get("/mounted/", headers={"x-script-name": "/other", "script-name": "/other2"})
    assert r.status_code == 200
    assert 'solara.rootPath = "/mounted";' in r.text
    r_other = mounted_client.get("/other-mount/", headers={"x-script-name": "/other"})
    assert r_other.status_code == 200
    assert 'solara.rootPath = "/other-mount";' in r_other.text
    assert solara.server.settings.main.root_path is None
    assert solara.server.server.get_root_path() == ""


def test_template_escapes_root_path_in_html_and_js(dummy_app):
    payload = "/app\"'><script>alert(1)</script>"
    html = solara.server.server.read_root("/", root_path=payload)
    assert html is not None
    # Unescaped payload must never break out of HTML attributes or <script> tags.
    assert "<script>alert(1)</script>" not in html
    assert payload not in html

    # The JSON config block must parse back to the exact value.
    match = re.search(r'<script id="jupyter-config-data" type="application/json">(.*?)</script>', html, re.DOTALL)
    assert match is not None
    config = json.loads(match.group(1))
    assert config["baseUrl"] == f"{payload}/jupyter/"

    # JS requirejs config must use JSON escaping, not raw string interpolation.
    assert f"baseUrl: {json.dumps(f'{payload}/jupyter')}" not in html  # < and > are escaped as \u003c/\u003e
    assert "\\u003cscript\\u003ealert(1)\\u003c/script\\u003e" in html


def test_import_solara_from_cli_does_not_import_server_app():
    # The solara CLI sets SOLARA_APP after "import solara"; solara.server.app reads it at import.
    # The module-level Router in solara.routing must not import solara.server.app early.
    code = "import sys; sys.argv[0] = 'solara'; import solara, solara.routing; print('solara.server.app' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=True)
    assert out.stdout.strip() == "False"


def test_root_path_and_base_url_outside_kernel_context_in_non_threaded_mode(monkeypatch):
    # With SOLARA_KERNEL_THREADED=False, a request runs in a fresh contextvars.Context with no
    # kernel context set; has_current_context() raises there, the resolvers must not.
    monkeypatch.setattr(solara.server.settings.kernel, "threaded", False)
    monkeypatch.setattr(solara.server.settings.main, "root_path", None)
    monkeypatch.setattr(solara.server.settings.main, "base_url", "")

    def resolve():
        return solara.server.server.get_root_path(), solara.server.server.get_base_url()

    assert contextvars.Context().run(resolve) == ("", "")

    monkeypatch.setattr(solara.server.settings.main, "root_path", "/configured")
    monkeypatch.setattr(solara.server.settings.main, "base_url", "https://example.test/configured/")
    assert contextvars.Context().run(resolve) == ("/configured", "https://example.test/configured/")


def test_flask_read_root_does_not_set_global_root_path(dummy_app):
    flask = pytest.importorskip("flask")
    pytest.importorskip("flask_sock")
    import solara.server.flask as solara_flask

    host_app = flask.Flask(__name__)
    host_app.register_blueprint(solara_flask.blueprint, url_prefix="/mounted")
    with host_app.test_client() as client:
        r = client.get("/mounted/")
        assert r.status_code == 200
        assert 'solara.rootPath = "/mounted";' in r.text
    with solara_flask.app.test_client() as client:
        r = client.get("/", environ_overrides={"SCRIPT_NAME": "/solara"})
        assert r.status_code == 200
    # a request must never write its root path into the process-wide setting
    assert solara.server.settings.main.root_path is None


def test_flask_read_root_validates_script_name_and_respects_configured_root_path(dummy_app, monkeypatch, caplog):
    flask = pytest.importorskip("flask")
    pytest.importorskip("flask_sock")
    import solara.server.flask as solara_flask

    # Raw X-Script-Name header is ignored by Flask.
    with solara_flask.app.test_client() as client:
        r = client.get("/", headers={"X-Script-Name": "//attacker.example"})
        assert r.status_code == 200
        assert "//attacker.example" not in r.text
        assert 'solara.rootPath = "";' in r.text

    # Malicious WSGI SCRIPT_NAME is rejected and truncated in logs.
    long_bad = "//" + ("x" * 300)
    with caplog.at_level(logging.WARNING, logger="solara.server.flask"):
        with solara_flask.app.test_client() as client:
            r = client.get("/", environ_overrides={"SCRIPT_NAME": long_bad})
            assert r.status_code == 200
            assert long_bad not in r.text
            assert 'solara.rootPath = "";' in r.text
    assert any("ignoring invalid flask root_path" in rec.getMessage() and "...(truncated)" in rec.getMessage() for rec in caplog.records)
    assert solara.server.settings.main.root_path is None

    # Legitimate WSGI SCRIPT_NAME works per-request without mutating global settings.
    with solara_flask.app.test_client() as client:
        r = client.get("/", environ_overrides={"SCRIPT_NAME": "/solara"})
        assert r.status_code == 200
        assert 'solara.rootPath = "/solara";' in r.text
        r2 = client.get("/")
        assert r2.status_code == 200
        assert 'solara.rootPath = "";' in r2.text
    assert solara.server.settings.main.root_path is None

    # Blueprint mounted at url_prefix="/solara/" keeps working.
    host_app = flask.Flask(__name__)
    host_app.register_blueprint(solara_flask.blueprint, url_prefix="/solara/")
    with host_app.test_client() as client:
        r = client.get("/solara/")
        assert r.status_code == 200
        assert 'solara.rootPath = "/solara";' in r.text

    # Explicit SOLARA_ROOT_PATH overrides WSGI SCRIPT_NAME.
    monkeypatch.setattr(solara.server.settings.main, "root_path", "/configured")
    with solara_flask.app.test_client() as client:
        r = client.get("/", environ_overrides={"SCRIPT_NAME": "/other"})
        assert r.status_code == 200
        assert 'solara.rootPath = "/configured";' in r.text


def test_unknown_x_forwarded_proto_does_not_crash_starlette_root(starlette_root_client):
    r = starlette_root_client.get(
        "/",
        headers={"host": "example.com:8765", "x-forwarded-host": "example.com", "x-forwarded-proto": "invalid"},
    )
    assert r.status_code == 200


def test_kernel_session_carries_root_path_and_isolates_sessions(dummy_app, monkeypatch, tmp_path):
    public = tmp_path / "public"
    public.mkdir()
    (public / "m.mjs").write_text("export default 1")
    monkeypatch.setattr(solara.server.server, "public_directories", lambda: [public])
    monkeypatch.setattr(solara.server.server, "_content_hash_cache", {})
    monkeypatch.setattr(solara.routing, "_using_solara_server", lambda: True)

    auth_utils: Optional[Any] = None
    try:
        from solara_enterprise.auth import utils as auth_utils
    except ImportError:
        auth_utils = None

    ctx_a = kc.VirtualKernelContext(id="kern-a", kernel=kernel_mod.Kernel(), session_id="sess-a", root_path="/appA", base_url="https://a.example/appA/")
    ctx_b = kc.VirtualKernelContext(id="kern-b", kernel=kernel_mod.Kernel(), session_id="sess-b", root_path="/appB", base_url="https://b.example/appB/")
    try:
        preload_a = solara.server.server.versioned_url("/static/public/m.mjs", root_path="/appA")
        preload_b = solara.server.server.versioned_url("/static/public/m.mjs", root_path="/appB")

        with ctx_a:
            # Widget URL inside kernel context matches page preload URL
            assert solara.server.server.versioned_url("/static/public/m.mjs") == preload_a
            assert preload_a.startswith("/appA/static/public/m.mjs?v=")
            # Router picks up the session root_path
            assert solara.routing.Router("/", []).root_path == "/appA"
            # Auth login/logout links pick up session root_path and base_url
            if auth_utils is not None:
                login_a = auth_utils.get_login_url("/dash")
                assert login_a.startswith("/appA/_solara/auth/login?redirect_uri=https%3A//a.example/appA/dash")
                logout_a = auth_utils.get_logout_url("/dash")
                assert "https%3A//a.example/appA/" in logout_a

        with ctx_b:
            # Second session sees only its own prefix and base_url
            assert solara.server.server.versioned_url("/static/public/m.mjs") == preload_b
            assert preload_b.startswith("/appB/static/public/m.mjs?v=")
            assert solara.routing.Router("/", []).root_path == "/appB"
            if auth_utils is not None:
                login_b = auth_utils.get_login_url("/dash")
                assert login_b.startswith("/appB/_solara/auth/login?redirect_uri=https%3A//b.example/appB/dash")
                assert "a.example" not in login_b and "/appA" not in login_b

        # Process-global settings stayed untouched
        assert solara.server.settings.main.root_path is None
        assert solara.server.settings.main.base_url == ""
    finally:
        ctx_a.close()
        ctx_b.close()


def test_starlette_websocket_receives_per_session_root_path_and_base_url(dummy_app, monkeypatch):
    seen = []

    async def fake_app_loop(ws_wrapper, cookies, headers, session_id, kernel_id, page_id, user, root_path=None, base_url=None):
        seen.append((kernel_id, root_path, base_url))

    monkeypatch.setattr(solara.server.server, "app_loop", fake_app_loop)
    monkeypatch.setattr(solara.server.settings.kernel, "threaded", True)

    app = Starlette(
        routes=[
            Route("/", solara.server.starlette.root),
            WebSocketRoute("/jupyter/api/kernels/{kernel_id}/{name}", solara.server.starlette.kernel_connection),
        ]
    )
    client = TestClient(app)

    # Session 1 visits / with X-Script-Name: /solara; WS connects WITHOUT X-Script-Name but with session cookie
    r1 = client.get("/", headers={"host": "app1.example", "x-script-name": "/solara"})
    assert r1.status_code == 200
    cookie1 = r1.cookies.get(solara.server.server.COOKIE_KEY_SESSION_ID)
    assert cookie1

    with client.websocket_connect(
        "/jupyter/api/kernels/k1/channels?session_id=p1",
        headers={"host": "app1.example", "cookie": f"{solara.server.server.COOKIE_KEY_SESSION_ID}={cookie1}"},
    ) as ws:
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()

    # Session 2 visits / with NO X-Script-Name and a different Host (no reset of base_url or root_path!)
    r2 = client.get("/", headers={"host": "app2.example"})
    assert r2.status_code == 200
    cookie2 = r2.cookies.get(solara.server.server.COOKIE_KEY_SESSION_ID)
    assert cookie2

    with client.websocket_connect(
        "/jupyter/api/kernels/k2/channels?session_id=p2",
        headers={"host": "app2.example", "cookie": f"{solara.server.server.COOKIE_KEY_SESSION_ID}={cookie2}"},
    ) as ws:
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()

    assert seen == [
        ("k1", "/solara", "http://app1.example/solara/"),
        ("k2", "", "http://app2.example/"),
    ]
    assert solara.server.settings.main.root_path is None
    assert solara.server.settings.main.base_url == ""


def test_base_url_does_not_leak_between_hosts_in_starlette_and_flask(dummy_app, monkeypatch):
    # Starlette: two requests with different Host headers, WITHOUT resetting settings.main.base_url
    starlette_auth = pytest.importorskip("solara_enterprise.auth.starlette")
    flask_auth = pytest.importorskip("solara_enterprise.auth.flask")
    pytest.importorskip("flask")
    pytest.importorskip("flask_sock")
    import solara.server.flask as solara_flask

    starlette_callbacks = []

    class _FakeOAuthClient:
        client_id = "test-client"

        async def authorize_redirect(self, request, callback_url):
            starlette_callbacks.append(callback_url)
            from starlette.responses import PlainTextResponse

            return PlainTextResponse(callback_url)

    fake_oauth = Mock(oauth1=_FakeOAuthClient())
    monkeypatch.setattr(starlette_auth, "oauth", fake_oauth)
    monkeypatch.setattr(starlette_auth, "check_oauth", lambda: None)
    monkeypatch.setattr(solara.server.settings.oauth, "client_id", "test-client")
    monkeypatch.setattr("solara_enterprise.license.check", lambda *a, **kw: None)

    from starlette.middleware import Middleware
    from starlette.middleware.sessions import SessionMiddleware

    auth_app = Starlette(
        routes=[
            Route("/", solara.server.starlette.root),
            Route("/_solara/auth/login", starlette_auth.login),
        ],
        middleware=[Middleware(SessionMiddleware, secret_key="test-secret")],
    )
    client = TestClient(auth_app)

    # First request comes from attacker Host
    assert client.get("/", headers={"host": "evil.example"}).status_code == 200
    assert solara.server.settings.main.base_url == ""

    # Second request (no reset!) comes from legitimate Host and starts OAuth login
    r_login = client.get("/_solara/auth/login", headers={"host": "good.example", "x-script-name": "/app"})
    assert r_login.status_code == 200
    assert starlette_callbacks == ["http://good.example/app/_solara/auth/authorize"]
    assert solara.server.settings.main.base_url == ""

    # Flask: two requests with different Host headers, WITHOUT resetting settings.main.base_url
    flask_callbacks = []

    class _FakeFlaskOAuthClient:
        client_id = "test-client"

        def authorize_redirect(self, callback_url):
            flask_callbacks.append(callback_url)
            return callback_url

    monkeypatch.setattr(flask_auth, "oauth", Mock(oauth1=_FakeFlaskOAuthClient()))
    monkeypatch.setattr(flask_auth, "check_oauth", lambda: None)
    solara_flask.app.secret_key = "test-secret"

    with solara_flask.app.test_client() as fclient:
        assert fclient.get("/", headers={"Host": "evil.example"}).status_code == 200
        assert solara.server.settings.main.base_url == ""
        r_flogin = fclient.get("/_solara/auth/login", headers={"Host": "good.example"}, environ_overrides={"SCRIPT_NAME": "/app"})
        assert r_flogin.status_code == 200
        assert flask_callbacks == ["http://good.example/app/_solara/auth/authorize"]
        assert solara.server.settings.main.base_url == ""


def test_on_kernel_start_sees_session_root_path_and_base_url(dummy_app):
    import solara.lifecycle

    observed = []

    def on_start():
        observed.append(
            (
                solara.server.server.get_root_path(),
                solara.server.server.get_base_url(),
                solara.routing.Router("/", []).root_path,
            )
        )

    unregister = solara.lifecycle.on_kernel_start(on_start)
    ctx = None
    try:
        ctx = kc.initialize_virtual_kernel(
            "sess-start",
            "kern-start",
            Mock(),
            root_path="/appA",
            base_url="https://a.example/appA/",
        )
        assert observed == [("/appA", "https://a.example/appA/", "/appA")]
        assert ctx.root_path == "/appA"
        assert ctx.base_url == "https://a.example/appA/"
    finally:
        unregister()
        if ctx is not None:
            ctx.close()


def test_base_url_built_from_origin_and_root_path_starlette_and_flask(dummy_app, monkeypatch):
    # Starlette mounted case: ASGI root /outer + Mount /inner must produce /outer/inner/, not /outer/outer/inner/.
    mounted_app = Starlette(
        routes=[
            Mount(
                "/inner",
                routes=[
                    Route("/", solara.server.starlette.root),
                    Route("/{fullpath:path}", solara.server.starlette.root),
                ],
            )
        ]
    )
    mounted_client = TestClient(mounted_app, root_path="/outer", base_url="https://example.test")
    r_mounted = mounted_client.get("/outer/inner/")
    assert r_mounted.status_code == 200
    cookie_mounted = r_mounted.cookies.get(solara.server.server.COOKIE_KEY_SESSION_ID)
    assert cookie_mounted
    assert solara.server.server.get_session_request_urls(cookie_mounted) == ("/outer/inner", "https://example.test/outer/inner/")

    # Starlette host-name matching prefix: Host: good.example + X-Script-Name: /good.example must keep /good.example/.
    root_app = Starlette(
        routes=[
            Route("/", solara.server.starlette.root),
            WebSocketRoute("/jupyter/api/kernels/{kernel_id}/{name}", solara.server.starlette.kernel_connection),
        ]
    )
    seen = []

    async def fake_app_loop(ws_wrapper, cookies, headers, session_id, kernel_id, page_id, user, root_path=None, base_url=None):
        seen.append((kernel_id, root_path, base_url))

    monkeypatch.setattr(solara.server.server, "app_loop", fake_app_loop)
    monkeypatch.setattr(solara.server.settings.kernel, "threaded", True)

    root_client = TestClient(root_app)
    r_host = root_client.get("/", headers={"host": "good.example", "x-script-name": "/good.example"})
    assert r_host.status_code == 200
    cookie_host = r_host.cookies.get(solara.server.server.COOKIE_KEY_SESSION_ID)
    assert cookie_host
    assert solara.server.server.get_session_request_urls(cookie_host) == ("/good.example", "http://good.example/good.example/")

    # Websocket fallback when sess_base_url is empty still builds origin + root_path without suffix compare.
    solara.server.server.set_session_request_urls(cookie_host, root_path="/good.example", base_url="")
    with root_client.websocket_connect(
        "/jupyter/api/kernels/k-host/channels?session_id=p1",
        headers={"host": "good.example", "cookie": f"{solara.server.server.COOKIE_KEY_SESSION_ID}={cookie_host}"},
    ) as ws:
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()

    # Websocket at domain root (new session without cookie_host) passes "" (str), never None.
    root_client.cookies.clear()
    with root_client.websocket_connect(
        "/jupyter/api/kernels/k-root/channels?session_id=p2",
        headers={"host": "good.example"},
    ) as ws:
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()

    assert seen == [
        ("k-host", "/good.example", "http://good.example/good.example/"),
        ("k-root", "", "http://good.example/"),
    ]

    # Flask twin: SCRIPT_NAME="/outer" + Blueprint url_prefix="/inner", and Host matching prefix "/good.example".
    flask = pytest.importorskip("flask")
    pytest.importorskip("flask_sock")
    import solara.server.flask as solara_flask

    mounted_flask = flask.Flask(__name__)
    mounted_flask.register_blueprint(solara_flask.blueprint, url_prefix="/inner")
    with mounted_flask.test_client() as fclient:
        r_fmounted = fclient.get(
            "/inner/",
            headers={"Host": "example.test", "X-Forwarded-Proto": "https"},
            environ_overrides={"SCRIPT_NAME": "/outer"},
        )
        assert r_fmounted.status_code == 200
        cookie_fmounted = r_fmounted.headers.get("Set-Cookie", "").split(f"{solara.server.server.COOKIE_KEY_SESSION_ID}=")[1].split(";")[0]
        assert solara.server.server.get_session_request_urls(cookie_fmounted) == ("/outer/inner", "https://example.test/outer/inner/")

    with solara_flask.app.test_client() as fclient2:
        r_fhost = fclient2.get("/", headers={"Host": "good.example"}, environ_overrides={"SCRIPT_NAME": "/good.example"})
        assert r_fhost.status_code == 200
        cookie_fhost = r_fhost.headers.get("Set-Cookie", "").split(f"{solara.server.server.COOKIE_KEY_SESSION_ID}=")[1].split(";")[0]
        assert solara.server.server.get_session_request_urls(cookie_fhost) == ("/good.example", "http://good.example/good.example/")
