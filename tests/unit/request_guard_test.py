import asyncio
import json
import subprocess
import sys
import textwrap
import threading
import unittest.mock
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import solara.server
import solara.server.app
import solara.server.kernel
import solara.server.reload
import solara.server.server
import solara.server.settings
import solara.server.starlette
from solara.server import kernel_context, request_guard
from solara.server.starlette import WebsocketDebugInfo

KERNEL_URL = "/jupyter/api/kernels/kernel-1"
WEBSOCKET_URL = f"{KERNEL_URL}/channels?session_id=page-1"
COOKIE = solara.server.server.COOKIE_KEY_SESSION_ID
LOGIN = "<html>login</html>"


@pytest.fixture(autouse=True)
def no_guard(monkeypatch, no_kernel_context):
    monkeypatch.setattr(request_guard, "current", None)


@pytest.fixture
def client(monkeypatch):
    calls = []

    async def app_loop(ws_wrapper, cookies, headers, session_id, kernel_id, page_id, user, root_path=None, base_url=None):
        calls.append(kernel_id)

    monkeypatch.setattr(solara.server.server, "app_loop", app_loop)
    monkeypatch.setattr(solara.server.server, "read_root", lambda path, root_path, refusal=None: f"<html>{refusal or 'app'}</html>")
    monkeypatch.setattr(solara.server.app, "apps", {})
    routes = [
        Route("/jupyter/api/kernels/{id}", solara.server.starlette.kernels),
        WebSocketRoute("/jupyter/api/kernels/{kernel_id}/{name}", solara.server.starlette.kernel_connection),
        Route("/{fullpath:path}", solara.server.starlette.root),
    ]
    client = TestClient(Starlette(routes=routes))
    client.kernels = calls  # type: ignore
    return client


def connects(client) -> bool:
    before = (WebsocketDebugInfo.connecting, WebsocketDebugInfo.open)
    kernels = len(client.kernels)
    try:
        with client.websocket_connect(WEBSOCKET_URL, headers={"origin": "http://testserver"}) as ws:
            with pytest.raises(WebSocketDisconnect):
                ws.receive_text()
        connected = True
    except WebSocketDisconnect:  # refused before accept
        connected = False
    assert len(client.kernels) == kernels + (1 if connected else 0)
    assert (WebsocketDebugInfo.connecting, WebsocketDebugInfo.open) == before
    return connected


def test_no_guard(client):
    response = client.get("/")
    assert "app" in response.text
    assert "cache-control" not in response.headers
    response = client.get(KERNEL_URL)
    assert response.status_code == 200
    assert "cache-control" not in response.headers
    assert connects(client)


@pytest.mark.parametrize("is_async", [False, True])
def test_guard_decides_on_page_and_websocket(client, is_async):
    allowed = False

    def check(conn):
        return True if allowed else HTMLResponse(LOGIN)

    async def check_async(conn):
        return check(conn)

    solara.server.guard(check_async if is_async else check)

    response = client.get("/some/page?a=b")
    assert response.text == LOGIN
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    # the login of the app can use the session cookie of solara
    assert COOKIE in response.cookies
    assert client.head("/").headers["cache-control"] == "no-store"
    assert client.get(KERNEL_URL).status_code == 401
    assert not connects(client)

    allowed = True
    response = client.get("/some/page")
    assert "app" in response.text
    assert response.headers["cache-control"] == "no-store"
    response = client.get(KERNEL_URL)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert connects(client)


@pytest.mark.parametrize("value", [None, False, 1, "yes"])
def test_only_true_allows(client, value):
    solara.server.guard(lambda conn: value)
    assert client.get("/").status_code == 503
    assert client.get(KERNEL_URL).status_code == 503
    assert not connects(client)


@pytest.mark.parametrize("exception", [ConnectionError("no database"), HTTPException(status_code=401)])
def test_guard_that_raises_refuses(client, exception):
    def check(conn):
        raise exception

    solara.server.guard(check)
    assert client.get("/").status_code == 503
    # the client tries again later on a 503, it does not reload the page
    assert client.get(KERNEL_URL).status_code == 503
    assert not connects(client)


def test_other_responses(client):
    solara.server.guard(lambda conn: RedirectResponse("/login"))
    response = client.get("/", follow_redirects=False)
    assert (response.status_code, response.headers["location"]) == (307, "/login")
    assert client.get(KERNEL_URL).status_code == 401
    solara.server.guard(lambda conn: Response("maintenance", status_code=503))
    assert client.get("/").text == "maintenance"
    assert client.get(KERNEL_URL).status_code == 503


def test_json_response_is_shown_by_the_page(client):
    refusal = JSONResponse({"title": "log in"}, status_code=401, headers={"x-custom": "1"})
    refusal.set_cookie("app", "2")
    solara.server.guard(lambda conn: refusal)
    response = client.get("/some/page")
    assert response.text == "<html>{'data': {'title': 'log in'}}</html>"
    assert response.status_code == 401
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["x-custom"] == "1"
    assert response.headers["cache-control"] == "no-store"
    assert response.cookies["app"] == "2"
    assert COOKIE in response.cookies
    assert not connects(client)
    # the page asks here why its websocket is refused, a json response has status 200 by default
    solara.server.guard(lambda conn: JSONResponse({"title": "log in"}))
    response = client.get(KERNEL_URL)
    assert (response.status_code, response.json()) == (401, {"title": "log in"})


def test_json_response_with_private_oauth(client, monkeypatch):
    monkeypatch.setattr(solara.server.settings.oauth, "private", True)
    monkeypatch.setattr(solara.server.starlette, "has_auth_support", True)
    solara.server.guard(lambda conn: JSONResponse({}))
    with pytest.raises(RuntimeError, match="SOLARA_OAUTH_PRIVATE"):
        client.get("/")


def test_json_is_escaped_in_the_page(mounted):
    client, path = mounted
    script = path / "guarded_app.py"
    script.write_text(
        script.read_text()
        .replace("import HTMLResponse", "import JSONResponse")
        .replace('HTMLResponse("<html>login</html>")', 'JSONResponse({"title": "</script><script>alert(1)"})')
    )
    # also for a page that the app does not have: do not tell the visitor which pages exist
    for url in ["/", "/not/a/page"]:
        response = client.get(url)
        assert response.status_code == 200
        assert "solara.guardComponent" in response.text
        assert "alert(1)" in response.text
        assert "<script>alert(1)" not in response.text


LOGIN_VUE = """<!-- the login -->
<template>
  <form @submit.prevent="login">
    <grotto-input><template #label>Password</template></grotto-input>
    {{ message }}
  </form>
</template>

<script>
// not a tag: <template> or <style>
%s {
  data() { return {message: "<b>"}; },
};
</script>

<style id="login-form">
form { color: red; }
</style>
"""


@pytest.mark.parametrize("export", ["module.exports =", "export default"])
def test_vue_file_to_js(export):
    js = solara.server.server._vue_file_to_js(LOGIN_VUE % export)
    assert "module.exports = {" in js
    assert "export default" not in js
    assert 'style.id = "ipyvue-login-form"' in js
    assert "form { color: red; }" in js
    template = json.loads(js.split("module.exports.template = ")[1].split(";\n")[0])
    assert template.strip().startswith("<form")
    assert template.strip().endswith("</form>")
    assert "<template #label>Password</template>" in template
    # nothing in it ends the <script> tag of the page
    assert "</" not in js


def test_vue_file_to_js_does_not_end_the_script_of_the_page():
    js = solara.server.server._vue_file_to_js("""<script>module.exports = {data: () => ({html: "</ScRiPt><b>"})}</script>""")
    assert "</script" not in js.lower()
    assert '"<\\/ScRiPt><b>"' in js


def test_vue_file_to_js_without_template():
    with pytest.raises(ValueError, match="needs a <template>"):
        solara.server.server._vue_file_to_js("<style>a {}</style>")


def test_renew_session(client):
    def login(request):
        response = Response()
        solara.server.starlette.renew_session(request, response)
        return response

    client.app.router.routes.insert(0, Route("/login", login))
    client.get("/")
    before = client.cookies[COOKIE]
    client.get("/login")
    after = client.cookies[COOKIE]
    assert after != before
    # a page that was requested before the login, and arrives after it, does not put the old session back
    solara.server.guard(lambda conn: True)
    assert "set-cookie" not in client.get("/", cookies={COOKIE: before}).headers


def test_sync_callable_that_returns_an_awaitable(client):
    class Check:
        async def __call__(self, conn):
            await asyncio.sleep(0)
            return True

    solara.server.guard(Check())
    assert client.get(KERNEL_URL).status_code == 200


def test_shared_response_does_not_leak_cookies(client):
    login = HTMLResponse(LOGIN)
    login.headers["x-custom"] = "1"  # creates the cached headers object
    headers = list(login.raw_headers)
    solara.server.guard(lambda conn: login)
    ids = []
    for _ in range(2):
        client.cookies.clear()
        response = client.get("/")
        assert response.headers["x-custom"] == "1"
        assert len([k for k, v in response.headers.multi_items() if k == "set-cookie" and v.startswith(COOKIE + "=")]) == 1
        ids.append(response.cookies[COOKIE])
    assert ids[0] != ids[1]
    assert login.raw_headers == headers


def test_origin_is_checked_before_the_guard(client):
    calls = []

    @solara.server.guard
    def check(conn):
        calls.append(conn)
        return True

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(WEBSOCKET_URL, headers={"origin": "https://other.example"}):
            pass
    assert calls == []


def test_websocket_counters_without_session_id(client):
    before = (WebsocketDebugInfo.connecting, WebsocketDebugInfo.open)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"{KERNEL_URL}/channels", headers={"origin": "http://testserver"}):
            pass
    assert (WebsocketDebugInfo.connecting, WebsocketDebugInfo.open) == before


# the browser can choose the kernel id, also the one that the context of the app start uses
@pytest.mark.parametrize("kernel_id", ["1", "dummy"])
def test_running_page_does_not_replace_the_guard(kernel_id):
    def first(conn):
        return True

    context = kernel_context.VirtualKernelContext(id=kernel_id, kernel=solara.server.kernel.Kernel(), session_id="session-1")
    kernel_context.contexts[kernel_id] = context
    try:
        with context:
            solara.server.guard(first)  # never ignore the first one, that would leave the app open
            solara.server.guard(lambda conn: True)
    finally:
        context.close()
    assert request_guard.current is first


@pytest.fixture
def mounted(tmp_path, monkeypatch):
    # like FastAPI().mount("/", solara.server.starlette.app): a mounted app gets no lifespan events
    if "__default__" in solara.server.app.apps:
        solara.server.app.apps["__default__"].close()
    script = tmp_path / "guarded_app.py"
    script.write_text(
        textwrap.dedent(
            """
            import pathlib
            import solara
            import solara.server
            from starlette.responses import HTMLResponse

            log = pathlib.Path(__file__).with_name("log.txt")
            log.write_text((log.read_text() if log.exists() else "") + "run ")
            if pathlib.Path(__file__).with_name("broken").exists():
                raise ValueError("cannot start")

            @solara.server.guard
            def check(conn):
                return HTMLResponse("<html>login</html>")

            @solara.component
            def Page():
                solara.Text("secret")
            """
        )
    )
    app = solara.server.app.AppScript(str(script))
    # no reloads by the file watcher: one that ends after the test would leave its guard behind for other tests
    solara.server.reload.reloader.on_change = None
    monkeypatch.setitem(solara.server.app.apps, "__default__", app)
    client = TestClient(Starlette(routes=[Mount("/", app=solara.server.starlette.app)]), raise_server_exceptions=False)
    try:
        yield client, tmp_path
    finally:
        app.close()


def test_mounted_app_first_request_is_guarded(mounted):
    client, path = mounted
    assert client.get("/").text == LOGIN
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(WEBSOCKET_URL):
            pass
    assert (path / "log.txt").read_text() == "run "


def test_failed_start_stays_closed(mounted):
    client, path = mounted
    (path / "broken").touch()
    for _ in range(2):
        with pytest.raises(ValueError, match="cannot start"):
            with client.websocket_connect(WEBSOCKET_URL):
                pass
        assert client.get(KERNEL_URL).status_code == 503
        assert client.get("/").status_code == 500
    assert not kernel_context.contexts
    (path / "broken").unlink()
    assert client.get("/").text == LOGIN


@pytest.mark.parametrize("threaded", [True, False])
def test_hot_reload_replaces_the_guard(mounted, monkeypatch, threaded):
    client, path = mounted
    monkeypatch.setattr(solara.server.settings.kernel, "threaded", threaded)
    assert client.get("/").text == LOGIN
    script = path / "guarded_app.py"
    script.write_text(script.read_text().replace("login", "new login"))
    # the file watcher reloads from its own thread
    thread = threading.Thread(target=solara.server.app.apps["__default__"].reload)
    thread.start()
    thread.join(20)
    assert client.get("/").text == LOGIN.replace("login", "new login")


def test_app_that_initializes_apps_does_not_deadlock(mounted):
    # importing solara.server.flask does this
    client, path = mounted
    script = path / "guarded_app.py"
    script.write_text("import solara.server.app\nsolara.server.app.ensure_apps_initialized()\n" + script.read_text())
    assert client.get("/").text == LOGIN


def test_docs_page_has_valid_metadata():
    # the website splits a page on ---, which a markdown table can contain as well
    page = Path(solara.__file__).parent / "website/pages/documentation/advanced/content/10-howto/45-login.md"
    assert len(page.read_text(encoding="utf8").split("---")) == 3


def test_flask_refuses_a_guard(monkeypatch):
    flask = pytest.importorskip("flask")
    import solara.server.flask

    solara.server.guard(lambda conn: True)
    app = flask.Flask(__name__)
    app.register_blueprint(solara.server.flask.blueprint)
    solara.server.flask.websocket_extension.init_app(app)
    app.testing = True
    client = app.test_client()
    for url in ["/", "/page", KERNEL_URL]:
        with pytest.raises(RuntimeError, match="not supported with Flask"):
            client.get(url)
    # without the upgrade headers, this url is a page
    accept = unittest.mock.Mock()
    monkeypatch.setattr("simple_websocket.Server.accept", accept)
    with pytest.raises(RuntimeError, match="not supported with Flask"):
        client.get(WEBSOCKET_URL, headers={"Connection": "Upgrade", "Upgrade": "websocket"})
    accept.assert_not_called()


def test_import_without_starlette():
    # a Flask-only install has no starlette
    code = "import sys; sys.modules['starlette'] = None; import solara.server; solara.server.guard(lambda conn: True)"
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)
