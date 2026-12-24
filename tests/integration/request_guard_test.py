import contextlib
from pathlib import Path

import jinja2
import playwright.sync_api
import pytest
from starlette.responses import HTMLResponse, JSONResponse

import solara
import solara.server
import solara.server.kernel_context
import solara.server.server
import solara.server.settings
from solara.server import request_guard

HERE = Path(__file__).parent


@solara.component
def Page():
    value, set_value = solara.use_state(0)
    solara.Button(f"Value {value}", on_click=lambda: set_value(value + 1))


GUARD_HTML = """{% raw %}<script>
solara.guardComponent = {
    props: ['data'],
    methods: { start() { solara.start(); } },
    template: '<div><h1>{{ data.title }}</h1><v-btn @click="start">Log in</v-btn></div>',
};
</script>{% endraw %}"""


class Login:
    logged_in = False
    down = False
    # how often the browser got a 503 when it asked why its websocket was refused
    seen_down = 0

    def guard(self, conn):
        if self.down:
            if conn.scope["type"] == "http":
                self.seen_down += 1
            raise ConnectionError("no database")
        return True if self.logged_in else HTMLResponse("<html><body>Please log in</body></html>")


@pytest.fixture(params=["default", "lite"])
def login(request, monkeypatch, solara_server, solara_app, extra_include_path):
    if solara_server.name != "starlette":
        pytest.skip("the guard is only supported with starlette")
    if request.param == "lite" and solara.server.server.ipywidgets_major != 8:
        pytest.skip("the lite client needs ipywidgets 8")
    monkeypatch.setattr(solara.server.settings.server, "frontend_runtime", request.param)
    # production mode turns off the dev-mode auto reload of the refresh dialog
    monkeypatch.setattr(solara.server.settings.main, "mode", "production")
    monkeypatch.setattr(solara.server.settings.theme, "force_refresh", True)
    with extra_include_path(HERE), solara_app("request_guard_test:Page"):
        monkeypatch.setattr(request_guard, "current", None)
        login = Login()
        solara.server.guard(login.guard)
        yield login


@pytest.fixture
def guard_html():
    return GUARD_HTML


@pytest.fixture
def json_login(login, monkeypatch, guard_html):
    builtin = jinja2.FileSystemLoader(str(solara.server.server.directory / "templates"))
    env = jinja2.Environment(loader=jinja2.ChoiceLoader([jinja2.DictLoader({"guard.html": guard_html}), builtin]), autoescape=True)
    monkeypatch.setattr(solara.server.server, "get_jinja_env", lambda app_name: env)

    def guard(conn):
        return True if login.logged_in else JSONResponse({"title": "Please log in"}, status_code=401)

    monkeypatch.setattr(request_guard, "current", guard)
    yield login


@contextlib.contextmanager
def events(page: playwright.sync_api.Page):
    websockets, navigations = [], []

    def on_websocket(ws):
        websockets.append(ws.url)

    def on_navigated(frame):
        if frame == page.main_frame:
            navigations.append(frame.url)

    page.on("websocket", on_websocket)
    page.on("framenavigated", on_navigated)
    try:
        yield websockets, navigations
    finally:
        page.remove_listener("websocket", on_websocket)
        page.remove_listener("framenavigated", on_navigated)
        page.goto("about:blank")


def outage(page: playwright.sync_api.Page, login: Login):
    login.down = True
    assert page.evaluate("solara.debug.dropConnection()")
    for _ in range(200):
        if login.seen_down:
            break
        page.wait_for_timeout(100)
    assert login.seen_down
    # the time to react on the 503
    page.wait_for_timeout(500)


def test_guard_login_and_lost_session(page_session: playwright.sync_api.Page, solara_server, login):
    page = page_session
    url = solara_server.base_url + "/?code=abc#fragment"
    with events(page) as (websockets, navigations):
        page.goto(url)
        page.locator("text=Please log in").wait_for()
        page.wait_for_timeout(500)
        assert websockets == []
        assert not solara.server.kernel_context.contexts

        login.logged_in = True
        page.reload()
        page.locator("text=Value 0").click()
        page.locator("text=Value 1").wait_for()
        assert page.url == url
        assert len(solara.server.kernel_context.contexts) == 1

        # an outage does not reload the page, and keeps the state
        navigations.clear()
        outage(page, login)
        assert navigations == []

        # after the outage the session is gone: this shows the login page
        login.logged_in = False
        login.down = False
        # the default client waits 10 to 30 seconds after a 503
        page.locator("text=Please log in").wait_for(timeout=40_000)
        page.wait_for_timeout(1000)
        assert len(navigations) == 1


def test_guard_reconnect_after_outage_keeps_state(page_session: playwright.sync_api.Page, solara_server, login):
    page = page_session
    login.logged_in = True
    with events(page) as (_, navigations):
        page.goto(solara_server.base_url)
        page.locator("text=Value 0").click()
        page.locator("text=Value 1").wait_for()
        navigations.clear()
        outage(page, login)
        login.down = False
        page.wait_for_function("solara.debug.connectionStatus === 'connected'", timeout=40_000)
        page.locator("text=Value 1").click()
        page.locator("text=Value 2").wait_for()
        assert navigations == []


def test_guard_first_connect_refused_does_not_reload(page_session: playwright.sync_api.Page, solara_server, login, monkeypatch):
    # e.g. a guard that looks at the path
    page = page_session
    monkeypatch.setattr(request_guard, "current", lambda conn: True if "/jupyter/" not in conn.url.path else HTMLResponse("no"))
    with events(page) as (websockets, navigations):
        page.goto(solara_server.base_url)
        page.locator("text=Could not restore session" if solara.server.server.vue3 else "text=Refresh now").wait_for(timeout=20_000)
        attempts = len(websockets)
        # longer than the lite client waits between two attempts
        page.wait_for_timeout(2500)
        assert len(websockets) == attempts
        assert len(navigations) == 1
        assert not solara.server.kernel_context.contexts


def test_guard_json_login_without_reload(page_session: playwright.sync_api.Page, solara_server, json_login):
    page = page_session
    url = solara_server.base_url + "/?code=abc#fragment"
    with events(page) as (websockets, navigations):
        page.goto(url)
        page.locator("h1 >> text=Please log in").wait_for()
        page.wait_for_timeout(500)
        assert websockets == []
        assert not solara.server.kernel_context.contexts

        # start without being logged in: the websocket is refused, and we see the login again
        page.locator("text=Log in").last.click()
        # solara.debug is set when the page is done with its first attempt to connect
        page.wait_for_function("solara.debug && app.$data.refused", timeout=20_000)
        assert websockets
        page.locator("h1 >> text=Please log in").wait_for()
        assert not solara.server.kernel_context.contexts

        page.reload()
        page.locator("h1 >> text=Please log in").wait_for()
        navigations.clear()
        json_login.logged_in = True
        page.locator("text=Log in").last.click()
        page.locator("text=Value 0").click()
        page.locator("text=Value 1").wait_for()
        assert page.locator("text=Please log in").count() == 0
        assert navigations == []
        assert page.url == url


@pytest.mark.parametrize("vuetify_loading", ["eager", "prefetch", "lazy"])
def test_guard_json_can_use_vuetify(page_session: playwright.sync_api.Page, solara_server, json_login, monkeypatch, vuetify_loading):
    monkeypatch.setattr(solara.server.settings.server, "vuetify_loading", vuetify_loading)
    page = page_session
    with events(page) as (websockets, navigations):
        page.goto(solara_server.base_url)
        page.locator("button.v-btn >> text=Log in").wait_for()
        navigations.clear()
        json_login.logged_in = True
        # a second call while the app starts does nothing
        # and there is no promise to wait for: it could stay pending when the websocket is refused
        assert page.evaluate("() => { const first = solara.start(); return first === undefined && solara.start() === undefined; }")
        page.locator("text=Value 0").wait_for()
        assert len(websockets) == 1
        assert len(solara.server.kernel_context.contexts) == 1
        assert navigations == []


VUE_FILES = """<script>
const GuardButton = {{ resources.include_vue("request_guard_button.vue") }};
solara.guardComponent = {
    mixins: [{{ resources.include_vue("request_guard_login.vue") }}],
    components: {GuardButton},
};
</script>"""


@pytest.mark.parametrize("guard_html", [VUE_FILES], ids=["vue"])
def test_guard_json_with_vue_files(page_session: playwright.sync_api.Page, solara_server, json_login, guard_html):
    page = page_session
    with events(page) as (websockets, navigations):
        page.goto(solara_server.base_url)
        title = page.locator("h1 >> text=Please log in")
        title.wait_for()
        assert title.evaluate("el => getComputedStyle(el).color") == "rgb(1, 2, 3)"
        assert websockets == []
        json_login.logged_in = True
        page.locator("button >> text=Log in").click()
        page.locator("text=Value 0").wait_for()


# a login that starts by itself, e.g. single sign-on
START_IN_SCRIPT = GUARD_HTML.replace("</script>", "solara.start();</script>")
START_WHEN_MOUNTED = GUARD_HTML.replace("methods:", "mounted() { window.starts = (window.starts || 0) + 1; solara.start(); }, methods:")


@pytest.mark.parametrize("vuetify_loading", ["eager", "lazy"])
@pytest.mark.parametrize("guard_html", [START_IN_SCRIPT, START_WHEN_MOUNTED], ids=["script", "mounted"])
def test_guard_json_starts_by_itself(page_session: playwright.sync_api.Page, solara_server, json_login, monkeypatch, vuetify_loading):
    monkeypatch.setattr(solara.server.settings.server, "vuetify_loading", vuetify_loading)
    # the page is refused, and its websocket is not
    monkeypatch.setattr(request_guard, "current", lambda conn: True if "/jupyter/" in conn.url.path else JSONResponse({"title": "Please log in"}))
    page = page_session
    with events(page) as (websockets, _):
        page.goto(solara_server.base_url)
        page.locator("text=Value 0").wait_for()
        # vuetify can still be loading
        page.wait_for_timeout(1000)
        assert page.locator("text=Please log in").count() == 0
        page.locator("text=Value 0").click()
        page.locator("text=Value 1").wait_for()
        assert len(websockets) == 1


@pytest.mark.parametrize("page_refused", [False, True])
@pytest.mark.parametrize("guard_html", [START_WHEN_MOUNTED], ids=["mounted"])
def test_guard_json_starts_by_itself_and_is_refused(page_session: playwright.sync_api.Page, solara_server, json_login, monkeypatch, page_refused):
    refusal = JSONResponse({"title": "Please log in"}, status_code=401)
    monkeypatch.setattr(request_guard, "current", lambda conn: refusal if page_refused or "/jupyter/" in conn.url.path else True)
    page = page_session
    with events(page) as (websockets, navigations):
        page.goto(solara_server.base_url)
        page.wait_for_function(f"window.starts === {2 if page_refused else 1}", timeout=20_000)
        page.wait_for_timeout(1500)
        assert len(navigations) == 1
        assert page.evaluate("app.$data.needsRefresh")
        assert not solara.server.kernel_context.contexts
