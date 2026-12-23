import asyncio
import logging
import socket
import urllib.request
import warnings
from typing import FrozenSet, Optional
from unittest.mock import patch

import pytest
import websockets
from starlette.applications import Starlette
from starlette.routing import Route, WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import solara.server.server
import solara.server.settings
import solara.server.starlette
from solara.server import websocket_origin
from solara.server.starlette import WebsocketDebugInfo
from solara.server.websocket_origin import is_origin_allowed, normalize_origin

HOST = "app.example.com"
OWN_ORIGIN = "https://app.example.com"
OTHER_ORIGIN = "https://other.example"
KERNEL_PATH = "/jupyter/api/kernels/kernel-1/channels?session_id=page-1"
LOGGER_NAME = "solara.server.websocket_origin"


@pytest.fixture(autouse=True)
def reset_origin_settings(monkeypatch):
    monkeypatch.setattr(solara.server.settings.main, "allowed_origins", [])
    monkeypatch.setattr(solara.server.settings.main, "base_url", "")
    monkeypatch.setattr(websocket_origin, "_cache_key", None)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        pytest.param("https://app.example.com", OWN_ORIGIN, id="plain"),
        pytest.param("HTTPS://App.Example.COM/some/path?q=1", OWN_ORIGIN, id="case-and-path"),
        pytest.param("https://app.example.com:443", OWN_ORIGIN, id="default-port-https"),
        pytest.param("http://app.example.com:80", "http://app.example.com", id="default-port-http"),
        pytest.param("http://localhost:8765", "http://localhost:8765", id="other-port"),
        pytest.param("http://[::1]:8765", "http://[::1]:8765", id="ipv6"),
        pytest.param("http://[0:0:0:0:0:0:0:1]:8765", "http://[::1]:8765", id="ipv6-expanded"),
        pytest.param("https://[2001:0db8:0000:0000:0000:0000:0000:0001]", "https://[2001:db8::1]", id="ipv6-canonical"),
        pytest.param("http://[not-ipv6]:8765", None, id="ipv6-invalid"),
        pytest.param("https://prefix[app.example.com]", None, id="bracket-after-prefix"),
        pytest.param("http://x[app.example.com]:8765", None, id="bracket-after-prefix-port"),
        pytest.param("https://[::1]x:8765", None, id="text-after-bracket"),
        pytest.param("http://[fe80::1%25eth0]:8765", None, id="ipv6-zone-id"),
        pytest.param("null", None, id="null"),
        pytest.param("https://[x", None, id="malformed"),
        pytest.param("app.example.com", None, id="no-scheme"),
        pytest.param("http://app.example.com:99999", None, id="bad-port"),
    ],
)
def test_normalize_origin(url: str, expected: Optional[str]):
    assert normalize_origin(url) == expected


@pytest.mark.parametrize(
    ("origin", "host", "base_url_origin", "allowed_origins", "allow_all", "expected"),
    [
        pytest.param(None, HOST, None, frozenset(), False, True, id="no-origin"),
        pytest.param(OWN_ORIGIN, HOST, None, frozenset(), False, True, id="same-host"),
        pytest.param("https://App.Example.COM", "APP.example.com", None, frozenset(), False, True, id="same-host-case"),
        pytest.param("http://localhost:8765", "localhost:8765", None, frozenset(), False, True, id="same-host-port"),
        pytest.param("http://localhost:8000", "localhost:8765", None, frozenset(), False, False, id="other-port"),
        pytest.param(OTHER_ORIGIN, HOST, None, frozenset(), False, False, id="other-origin"),
        pytest.param("null", HOST, OWN_ORIGIN, frozenset(), False, False, id="null-origin"),
        pytest.param("https://[x", HOST, OWN_ORIGIN, frozenset(), False, False, id="malformed-origin"),
        pytest.param("https://app.example.com:443", HOST, None, frozenset(), False, True, id="default-port"),
        pytest.param(OWN_ORIGIN, "internal:8080", OWN_ORIGIN, frozenset(), False, True, id="base-url-origin-behind-proxy"),
        pytest.param(OTHER_ORIGIN, "internal:8080", OWN_ORIGIN, frozenset(), False, False, id="base-url-origin-other"),
        pytest.param("https://other.example/", HOST, None, frozenset({OTHER_ORIGIN}), False, True, id="allow-list"),
        pytest.param(OTHER_ORIGIN, HOST, None, frozenset(), True, True, id="allow-all"),
        pytest.param("null", HOST, None, frozenset(), True, True, id="allow-all-null"),
    ],
)
def test_is_origin_allowed(
    origin: Optional[str],
    host: Optional[str],
    base_url_origin: Optional[str],
    allowed_origins: FrozenSet[str],
    allow_all: bool,
    expected: bool,
):
    assert is_origin_allowed(origin, host, base_url_origin, allowed_origins, allow_all=allow_all) is expected


def test_check_origin_uses_settings(monkeypatch, caplog):
    monkeypatch.setenv("SOLARA_ALLOWED_ORIGINS", "https://a.example, https://B.example:443")
    assert solara.server.settings.MainSettings().allowed_origins == ["https://a.example", " https://B.example:443"]
    monkeypatch.setattr(solara.server.settings.main, "allowed_origins", ["https://a.example", " https://B.example:443", "", "not-an-origin"])
    with caplog.at_level(logging.WARNING, logger=LOGGER_NAME):
        assert websocket_origin.check_origin("https://b.example", HOST)
        assert websocket_origin.check_origin("https://a.example", HOST)
        assert not websocket_origin.check_origin(OTHER_ORIGIN, HOST)
    # the allow-list is parsed once, so the bad entry gives one warning
    warnings = [r.getMessage() for r in caplog.records if r.name == LOGGER_NAME]
    assert len(warnings) == 1
    assert "not-an-origin" in warnings[0]

    # a configured base_url covers a proxy that rewrites the Host header
    monkeypatch.setattr(solara.server.settings.main, "base_url", "https://public.example/app/")
    assert websocket_origin.check_origin("https://public.example", "internal:8080")


def test_allow_all_warns_once(monkeypatch, caplog):
    monkeypatch.setattr(solara.server.settings.main, "allowed_origins", ["*"])
    with caplog.at_level(logging.WARNING, logger=LOGGER_NAME):
        assert websocket_origin.check_origin(OTHER_ORIGIN, HOST)
        assert websocket_origin.check_origin("null", HOST)
    warnings = [r.getMessage() for r in caplog.records if r.name == LOGGER_NAME]
    assert len(warnings) == 1
    assert "any website" in warnings[0]


@pytest.fixture
def starlette_client(monkeypatch):
    calls = []

    async def app_loop(ws_wrapper, cookies, headers, session_id, kernel_id, page_id, user, root_path=None, base_url=None):
        calls.append(kernel_id)

    monkeypatch.setattr(solara.server.server, "app_loop", app_loop)
    monkeypatch.setattr(solara.server.settings.kernel, "threaded", True)
    app = Starlette(routes=[WebSocketRoute("/jupyter/api/kernels/{kernel_id}/{name}", solara.server.starlette.kernel_connection)])
    # the test client always sends "Host: testserver" on a websocket handshake
    client = TestClient(app)
    client.app_loop_calls = calls  # type: ignore
    return client


def test_starlette_kernel_websocket_refuses_other_origin(starlette_client, caplog):
    before = (WebsocketDebugInfo.connecting, WebsocketDebugInfo.open)
    with caplog.at_level(logging.WARNING, logger="solara.server.fastapi"):
        with pytest.raises(WebSocketDisconnect) as excinfo:
            with starlette_client.websocket_connect(KERNEL_PATH, headers={"origin": OTHER_ORIGIN}):
                pass
    assert excinfo.value.code == 1008
    assert starlette_client.app_loop_calls == []
    assert (WebsocketDebugInfo.connecting, WebsocketDebugInfo.open) == before
    assert any("refused kernel websocket" in r.getMessage() for r in caplog.records)
    assert any("SOLARA_BASE_URL" in r.getMessage() and "SOLARA_ALLOWED_ORIGINS" in r.getMessage() for r in caplog.records)


def test_starlette_kernel_websocket_accepts_own_origin(starlette_client):
    with starlette_client.websocket_connect(KERNEL_PATH, headers={"origin": "http://testserver"}) as ws:
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
    assert starlette_client.app_loop_calls == ["kernel-1"]


def test_starlette_root_derived_base_url_is_not_trusted_for_origin(monkeypatch):
    calls = []

    async def app_loop(ws_wrapper, cookies, headers, session_id, kernel_id, page_id, user, root_path=None, base_url=None):
        calls.append(kernel_id)

    monkeypatch.setattr(solara.server.server, "app_loop", app_loop)
    monkeypatch.setattr(solara.server.server, "read_root", lambda path, root_path: "<html>ok</html>")
    monkeypatch.setattr(solara.server.settings.kernel, "threaded", True)
    monkeypatch.setattr(solara.server.settings.main, "root_path", None)

    app = Starlette(
        routes=[
            Route("/", solara.server.starlette.root),
            WebSocketRoute("/jupyter/api/kernels/{kernel_id}/{name}", solara.server.starlette.kernel_connection),
        ]
    )
    client = TestClient(app)

    response = client.get("/", headers={"host": "other.example"})
    assert response.status_code == 200
    # a request never writes its Host into the process-wide base_url
    assert solara.server.settings.main.base_url == ""

    with pytest.raises(WebSocketDisconnect) as excinfo:
        with client.websocket_connect(KERNEL_PATH, headers={"origin": "http://other.example"}):
            pass
    assert excinfo.value.code == 1008
    assert calls == []

    with client.websocket_connect(KERNEL_PATH, headers={"origin": "http://testserver"}) as ws:
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
    assert calls == ["kernel-1"]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def flask_server(monkeypatch):
    pytest.importorskip("flask")
    pytest.importorskip("flask_sock")
    import solara.server.flask as solara_flask

    calls = []

    async def app_loop(ws_wrapper, cookies, headers, session_id, kernel_id, page_id, user, root_path=None, base_url=None):
        calls.append(kernel_id)
        ws_wrapper.close()
        try:
            ws_wrapper.ws.sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    monkeypatch.setattr(solara.server.server, "app_loop", app_loop)
    monkeypatch.setattr(solara.server.server, "read_root", lambda path, root_path: "<html>ok</html>")

    port = _free_port()
    server = solara_flask.ServerFlask(port=port, host="127.0.0.1")
    server.serve_threaded()
    server.wait_until_serving()
    try:
        yield port, calls
    finally:
        server.stop_serving()


def test_flask_kernel_websocket_refuses_other_origin(flask_server, caplog):
    port, calls = flask_server
    url = f"ws://127.0.0.1:{port}{KERNEL_PATH}"

    async def connect():
        async with websockets.connect(url, origin=websockets.Origin(OTHER_ORIGIN), close_timeout=2) as ws:
            with pytest.raises(websockets.exceptions.ConnectionClosed) as excinfo:
                await ws.recv()
            return excinfo.value

    with caplog.at_level(logging.WARNING, logger="solara.server.flask"):
        closed = asyncio.run(connect())

    assert closed.rcvd is not None
    assert closed.rcvd.code == 1008
    assert calls == []
    assert solara.server.settings.main.base_url == ""
    assert any("refused kernel websocket" in r.getMessage() for r in caplog.records)
    assert any("SOLARA_BASE_URL" in r.getMessage() and "SOLARA_ALLOWED_ORIGINS" in r.getMessage() for r in caplog.records)


def test_flask_kernel_websocket_accepts_own_origin_and_keeps_root_base_url_untrusted(flask_server):
    port, calls = flask_server
    # An earlier HTTP request through Flask read_root with a spoofed Host must not set settings.main.base_url
    req = urllib.request.Request(f"http://127.0.0.1:{port}/", headers={"Host": "other.example"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200
    assert solara.server.settings.main.base_url == ""

    url = f"ws://127.0.0.1:{port}{KERNEL_PATH}"

    async def connect(origin: str):
        async with websockets.connect(url, origin=websockets.Origin(origin), close_timeout=2) as ws:
            with pytest.raises(websockets.exceptions.ConnectionClosed) as excinfo:
                await ws.recv()
            return excinfo.value

    # Request-derived base_url must not allow an origin mismatch on the kernel websocket
    refused = asyncio.run(connect("http://other.example"))
    assert refused.rcvd is not None
    assert refused.rcvd.code == 1008
    assert calls == []

    # Matching Origin and Host is accepted
    accepted = asyncio.run(connect(f"http://127.0.0.1:{port}"))
    assert accepted.rcvd is not None
    assert accepted.rcvd.code == 1000
    assert calls == ["kernel-1"]


def test_scheme_downgrade_and_forwarded_host_unit(monkeypatch):
    # Plain http origin passes when nothing says HTTPS
    assert is_origin_allowed("http://app.example.com", HOST, None, frozenset())
    # https origin passes on plain ws (TLS terminated at proxy)
    assert is_origin_allowed("https://app.example.com", HOST, None, frozenset(), scheme="ws")
    # http origin refused when request scheme is wss/https
    assert not is_origin_allowed("http://app.example.com", HOST, None, frozenset(), scheme="wss")
    assert not is_origin_allowed("http://app.example.com", HOST, None, frozenset(), scheme="https")
    # http origin refused when X-Forwarded-Proto is https
    assert not is_origin_allowed("http://app.example.com", HOST, None, frozenset(), scheme="ws", forwarded_proto="https")
    assert not is_origin_allowed("http://app.example.com", HOST, None, frozenset(), scheme="ws", forwarded_proto="https, http")
    # http origin refused when configured SOLARA_BASE_URL is https
    assert not is_origin_allowed("http://app.example.com", HOST, "https://app.example.com", frozenset(), scheme="ws")
    # https origin accepted against X-Forwarded-Host when Host is rewritten by proxy
    assert is_origin_allowed("https://app.example.com", "127.0.0.1:8765", None, frozenset(), forwarded_host="app.example.com")
    assert is_origin_allowed("https://app.example.com", "127.0.0.1:8765", None, frozenset(), forwarded_host="app.example.com, proxy.internal")
    # X-Forwarded-Host + X-Forwarded-Port and Host + X-Forwarded-Port
    assert is_origin_allowed("https://app.example.com:8443", "127.0.0.1:8765", None, frozenset(), forwarded_host="app.example.com", forwarded_port="8443")
    assert is_origin_allowed("https://app.example.com:8443", "app.example.com", None, frozenset(), forwarded_port="8443")
    assert not is_origin_allowed("https://app.example.com:9000", "app.example.com", None, frozenset(), forwarded_port="8443")
    # Non-default X-Forwarded-Port replaces bare X-Forwarded-Host and Host instead of keeping both
    assert not is_origin_allowed(
        "https://app.example.com",
        "internal:8080",
        None,
        frozenset(),
        forwarded_host="app.example.com",
        forwarded_port="8443",
        forwarded_proto="https",
    )
    assert is_origin_allowed(
        "https://app.example.com:8443",
        "internal:8080",
        None,
        frozenset(),
        forwarded_host="app.example.com",
        forwarded_port="8443",
        forwarded_proto="https",
    )
    assert not is_origin_allowed("https://app.example.com", "app.example.com", None, frozenset(), forwarded_port="8443")
    assert not is_origin_allowed("http://app.example.com", "app.example.com", None, frozenset(), forwarded_port="8443")
    # Default port 80/443 in X-Forwarded-Port keeps only the host without a port (e.g. TLS ended at LB, nginx on port 80)
    assert is_origin_allowed("https://app.example.com", "app.example.com", None, frozenset(), forwarded_port="80", forwarded_proto="https")
    assert is_origin_allowed("https://app.example.com", "app.example.com", None, frozenset(), forwarded_port="443", forwarded_proto="https")
    assert not is_origin_allowed("https://app.example.com:80", "app.example.com", None, frozenset(), forwarded_port="80", forwarded_proto="https")
    # Explicit port in Host wins over X-Forwarded-Port
    assert is_origin_allowed("https://app.example.com:8443", "app.example.com:8443", None, frozenset(), forwarded_port="9999")
    assert not is_origin_allowed("https://app.example.com:9999", "app.example.com:8443", None, frozenset(), forwarded_port="9999")
    assert not is_origin_allowed("https://app.example.com", "app.example.com:8443", None, frozenset(), forwarded_port="9999")
    # http origin still refused via X-Forwarded-Host when X-Forwarded-Proto is https
    assert not is_origin_allowed("http://app.example.com", "127.0.0.1:8765", None, frozenset(), forwarded_host="app.example.com", forwarded_proto="https")
    # Expanded IPv6 in SOLARA_BASE_URL / SOLARA_ALLOWED_ORIGINS matches browser's compressed [::1]
    monkeypatch.setattr(solara.server.settings.main, "base_url", "http://[0:0:0:0:0:0:0:1]:8765/")
    assert websocket_origin.check_origin("http://[::1]:8765", "internal:8080")
    monkeypatch.setattr(solara.server.settings.main, "base_url", "")
    monkeypatch.setattr(solara.server.settings.main, "allowed_origins", ["http://[0:0:0:0:0:0:0:1]:8765"])
    assert websocket_origin.check_origin("http://[::1]:8765", "internal:8080")


def test_refusal_warning_truncates_long_headers():
    long_origin = "https://" + ("a" * 300) + ".example"
    msg = websocket_origin.refusal_warning(long_origin, "b" * 300, "c" * 300)
    assert "...(truncated)" in msg
    assert "SOLARA_BASE_URL" in msg
    assert "SOLARA_ALLOWED_ORIGINS" in msg
    assert len(msg) < 900


def test_log_refusal_logs_a_line_and_warns_with_a_fixed_text(caplog):
    # `solara run` hides logger warnings by default, so the operator also gets a Python warning.
    log = logging.getLogger("solara.server.test")
    with caplog.at_level(logging.WARNING, logger="solara.server.test"):
        with pytest.warns(UserWarning, match="SOLARA_BASE_URL or SOLARA_ALLOWED_ORIGINS") as record:
            websocket_origin.log_refusal(log, "https://evil.example", HOST)
            websocket_origin.log_refusal(log, "https://other.example", HOST)
    assert [r.getMessage() for r in caplog.records if "refused kernel websocket" in r.getMessage()] != []
    # no request data in the warning text: Python then shows it once, and its registry does not grow
    assert {str(w.message) for w in record} == {websocket_origin._REFUSAL_HINT}
    assert "evil.example" not in websocket_origin._REFUSAL_HINT


def test_log_refusal_does_not_raise_with_warnings_as_errors(caplog):
    # the callers close the websocket after this call, so it must return with `-W error` too
    log = logging.getLogger("solara.server.test")
    with caplog.at_level(logging.WARNING, logger="solara.server.test"), warnings.catch_warnings():
        warnings.simplefilter("error")
        websocket_origin.log_refusal(log, "https://evil.example", HOST)
    assert any("refused kernel websocket" in r.getMessage() for r in caplog.records)


def test_starlette_scheme_downgrade_and_forwarded_host(starlette_client, monkeypatch):
    # 1. X-Forwarded-Proto: https refuses plain http:// origin on same host
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with starlette_client.websocket_connect(KERNEL_PATH, headers={"origin": "http://testserver", "x-forwarded-proto": "https"}):
            pass
    assert excinfo.value.code == 1008
    assert starlette_client.app_loop_calls == []

    # 2. Configured https SOLARA_BASE_URL refuses plain http:// origin on same host
    monkeypatch.setattr(solara.server.settings.main, "base_url", "https://testserver/")
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with starlette_client.websocket_connect(KERNEL_PATH, headers={"origin": "http://testserver"}):
            pass
    assert excinfo.value.code == 1008
    assert starlette_client.app_loop_calls == []
    monkeypatch.setattr(solara.server.settings.main, "base_url", "")

    # 3. https:// origin passes on plain ws (TLS ended at proxy)
    with starlette_client.websocket_connect(KERNEL_PATH, headers={"origin": "https://testserver"}) as ws:
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
    assert starlette_client.app_loop_calls == ["kernel-1"]

    # 4. X-Forwarded-Host (+ X-Forwarded-Port) allows proxy-rewritten Host
    with starlette_client.websocket_connect(
        KERNEL_PATH,
        headers={"origin": "https://public.example:8443", "x-forwarded-host": "public.example", "x-forwarded-port": "8443"},
    ) as ws:
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
    assert starlette_client.app_loop_calls == ["kernel-1", "kernel-1"]

    # 5. wss scheme refuses http:// origin
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with starlette_client.websocket_connect(f"wss://testserver{KERNEL_PATH}", headers={"origin": "http://testserver"}):
            pass
    assert excinfo.value.code == 1008
    assert starlette_client.app_loop_calls == ["kernel-1", "kernel-1"]


@pytest.mark.asyncio
async def test_flask_allowed_origin_reaches_app(flask_server):
    port, _ = flask_server
    seen = []

    async def app_loop(ws_wrapper, cookies, headers, *args, **kwargs):
        seen.append({key.lower(): value for key, value in headers.items()}.get("origin"))
        ws_wrapper.close()

    url = f"ws://127.0.0.1:{port}{KERNEL_PATH}"
    with patch.object(solara.server.server, "app_loop", app_loop), patch.object(solara.server.settings.main, "allowed_origins", [OTHER_ORIGIN]):
        async with websockets.connect(url, origin=websockets.Origin(OTHER_ORIGIN), close_timeout=2) as ws:
            with pytest.raises(websockets.exceptions.ConnectionClosed):
                await ws.recv()
    assert seen == [[OTHER_ORIGIN]]


@pytest.mark.asyncio
async def test_flask_checks_origin_when_it_was_not_hidden(flask_server):
    # Flask 2.0.1 skips the before_request function when an app registers our blueprint a second time
    import solara.server.flask as solara_flask

    port, calls = flask_server
    url = f"ws://127.0.0.1:{port}{KERNEL_PATH}"
    with patch.dict(solara_flask.app.before_request_funcs, clear=True):
        try:
            async with websockets.connect(url, origin=websockets.Origin(OTHER_ORIGIN), close_timeout=2) as ws:
                with pytest.raises(websockets.exceptions.ConnectionClosed) as excinfo:
                    await ws.recv()
            assert excinfo.value.rcvd is not None and excinfo.value.rcvd.code == 1008
        except websockets.exceptions.InvalidHandshake:
            pass  # flask-sock 1.0 refuses it before our own check
    assert calls == []


def test_flask_leaves_origin_of_other_websockets_alone():
    # solara can be embedded in a flask app that has its own flask-sock websockets, and its own origin check
    flask = pytest.importorskip("flask")
    flask_sock = pytest.importorskip("flask_sock")
    import solara.server.flask as solara_flask

    app = flask.Flask(__name__)
    sock = flask_sock.Sock()
    seen = []

    @sock.route("/other")
    def other(ws):
        pass

    @sock.bp.before_request
    def record():
        seen.append(flask.request.headers.get("Origin"))
        flask.abort(418)

    app.register_blueprint(solara_flask.blueprint, url_prefix="/solara")
    sock.init_app(app)
    headers = {"Origin": OTHER_ORIGIN, "Connection": "Upgrade", "Upgrade": "websocket"}
    assert app.test_client().get("/other", headers=headers).status_code == 418
    assert seen == [OTHER_ORIGIN]
    assert "SOCK_SERVER_OPTIONS" not in app.config


def test_flask_scheme_downgrade_and_forwarded_host(flask_server, monkeypatch):
    # The asyncio client (websockets>=13) takes additional_headers; before websockets 14,
    # websockets.connect is the legacy client, which does not.
    websockets_asyncio_client = pytest.importorskip("websockets.asyncio.client", reason="needs websockets>=13 to send extra headers")
    port, calls = flask_server
    url = f"ws://127.0.0.1:{port}{KERNEL_PATH}"

    async def connect(origin: str, extra_headers=None):
        async with websockets_asyncio_client.connect(
            url,
            origin=websockets.Origin(origin),
            additional_headers=extra_headers,
            close_timeout=2,
        ) as ws:
            with pytest.raises(websockets.exceptions.ConnectionClosed) as excinfo:
                await ws.recv()
            return excinfo.value

    # 1. X-Forwarded-Proto: https refuses plain http:// origin on same host
    refused = asyncio.run(connect(f"http://127.0.0.1:{port}", {"X-Forwarded-Proto": "https"}))
    assert refused.rcvd is not None and refused.rcvd.code == 1008
    assert calls == []

    # 2. Configured https SOLARA_BASE_URL refuses plain http:// origin on same host
    monkeypatch.setattr(solara.server.settings.main, "base_url", f"https://127.0.0.1:{port}/")
    refused2 = asyncio.run(connect(f"http://127.0.0.1:{port}"))
    assert refused2.rcvd is not None and refused2.rcvd.code == 1008
    assert calls == []
    monkeypatch.setattr(solara.server.settings.main, "base_url", "")

    # 3. https:// origin passes on plain ws (TLS ended at proxy)
    accepted_https = asyncio.run(connect(f"https://127.0.0.1:{port}"))
    assert accepted_https.rcvd is not None and accepted_https.rcvd.code == 1000
    assert calls == ["kernel-1"]

    # 4. X-Forwarded-Host + X-Forwarded-Port passes when Host is rewritten by proxy
    accepted_xfh = asyncio.run(
        connect(
            "https://public.example:8443",
            {"X-Forwarded-Host": "public.example", "X-Forwarded-Port": "8443", "X-Forwarded-Proto": "https"},
        )
    )
    assert accepted_xfh.rcvd is not None and accepted_xfh.rcvd.code == 1000
    assert calls == ["kernel-1", "kernel-1"]
