import threading
from pathlib import Path
from typing import Dict

import playwright
import playwright.sync_api
import pytest
import reacton.ipywidgets as w
import requests

import solara
import solara.server.server
from solara.server import settings

HERE = Path(__file__).parent


def test_large_cookie(browser: playwright.sync_api.Browser, page_session: playwright.sync_api.Page, solara_server, solara_app):
    with solara_app("solara.website.pages"):
        port = solara_server.port
        try:
            # more than 8kb of cookies
            for i in range(9):
                browser.contexts[0].add_cookies([{"name": f"a_{i}", "value": "a" * 1024, "url": f"http://localhost:{port}"}])
            page_session.goto(solara_server.base_url)
            page_session.locator("text=Documentation").first.click()
        finally:
            # the browser context is shared by all tests: if this test fails, the cookies would fail the next ones too
            browser.contexts[0].clear_cookies()


def test_docs_basics(page_session: playwright.sync_api.Page, solara_server, solara_app):
    with solara_app("solara.website.pages"):
        page_session.goto(solara_server.base_url)
        page_session.get_by_role("link", name="Documentation").first.click()

        page_session.locator("text=How to use our documentation").wait_for()
        page_session.locator(".docs-card", has_text="Examples").first.click()
        page_session.locator(".v-card >> text=Calculator").first.click()
        page_session.locator("text=+/-").wait_for()
        page_session.screenshot(path="tmp/screenshot_calculator.png")

        page_session.locator("text=Libraries").first.click()
        page_session.locator("text=Bqplot").first.click()
        page_session.locator("text=Exponent").wait_for()
        page_session.screenshot(path="tmp/screenshot_bqplot.png")

        page_session.locator("text=Visualization").first.click()
        page_session.locator("text=Scatter plot using Plotly").first.click()
        page_session.locator("text=This example shows how to use Plotly").wait_for()
        page_session.screenshot(path="tmp/screenshot_plotly.png")

        page_session.locator("text=Plotly Image Annotator").first.click()
        page_session.locator("text=how to annotate images with").first.wait_for()


def test_docs_routes(page_session: playwright.sync_api.Page, solara_server, solara_app):
    with solara_app("solara.website.pages"):
        page_session.goto(solara_server.base_url + "/documentation/getting_started/tutorials/streamlit")
        page_session.locator("text=Streamlit example").first.wait_for()

        page_session.goto(solara_server.base_url + "/documentation/api/routing/use_route/")
        page_session.locator("text=Go to fruit/banana").wait_for()

        page_session.goto(solara_server.base_url + "/documentation/api/routing/use_route/fruit/fruit/banana")
        page_session.locator("text=You chose banana").wait_for()

        page_session.locator("text=Wrong fruit").click()
        page_session.locator("text=Fruit not found, go to banana").wait_for()


@solara.component
def ClickButton():
    count, set_count = solara.use_state(0)
    if not isinstance(count, int):
        print("oops, state issue?")  # noqa
        count = 0

    def on_click():
        set_count(count + 1)

    return solara.Button(f"Clicked: {count}", on_click=on_click)


@solara.component
def ThreadTest():
    label, set_label = solara.use_state("initial")
    use_thread, set_use_thread = solara.use_state(False)

    def from_thread():
        set_label("from thread")

    def start_thread():
        if use_thread:
            thread = threading.Thread(target=from_thread)
            thread.start()
            return thread.join

    solara.use_side_effect(start_thread, [use_thread])
    # we need to trigger creating a new widget, to make sure we
    # invoke a solara.server.app.get_current_context
    if label == "initial":
        return w.Button(description=label, on_click=lambda: set_use_thread(True))
    else:
        return w.Label(value=label)


def test_from_thread(page_session: playwright.sync_api.Page, solara_server, solara_app, extra_include_path):
    with extra_include_path(HERE), solara_app("server_test:ThreadTest"):
        page_session.goto(solara_server.base_url)
        el = page_session.locator(".jupyter-widgets")
        assert el.text_content() == "initial"
        page_session.wait_for_timeout(500)
        el.click()
        page_session.locator("text=from thread").wait_for()


def test_state(page_session: playwright.sync_api.Page, solara_server, solara_app, extra_include_path):
    with extra_include_path(HERE), solara_app("server_test:ClickButton"):
        page_session.goto(solara_server.base_url)
        page_session.locator("text=Clicked: 0").click()
        page_session.locator("text=Clicked: 1").click()
        # refresh...
        page_session.goto(solara_server.base_url)
        # and state should NOT be restored
        page_session.locator("text=Clicked: 0").wait_for()


def test_from_thread_two_users(browser: playwright.sync_api.Browser, solara_server, solara_app, extra_include_path):
    with extra_include_path(HERE), solara_app("server_test:ThreadTest"):
        context1 = browser.new_context()
        page1 = context1.new_page()
        context2 = browser.new_context()
        page2 = context2.new_page()

        page1.goto(solara_server.base_url)

        el1 = page1.locator(".jupyter-widgets")
        assert el1.text_content() == "initial"

        page2.goto(solara_server.base_url)
        el2 = page2.locator(".jupyter-widgets")
        assert el2.text_content() == "initial"

        page1.wait_for_timeout(500)
        page1.wait_for_timeout(500)

        el1.click()
        page1.locator("text=from thread").wait_for()

        page2.wait_for_timeout(500)
        assert el2.text_content() == "initial"

        el2.click()
        page2.locator("text=from thread").wait_for()
        page1.close()
        page2.close()


@solara.component
def StaticPage():
    return w.Label(value="Hello world")


def test_run_in_iframe(page_session: playwright.sync_api.Page, solara_server, solara_app, extra_include_path):
    page_session.context.clear_cookies()
    with extra_include_path(HERE), solara_app("server_test:StaticPage"):
        page_session.set_content(
            f"""
            <html>
            <body>
                <iframe name="main" src="{solara_server.base_url}"></iframe>
            </body>
            </html>
        """
        )

        iframe = page_session.frame("main")
        assert iframe is not None
        el = iframe.locator(".jupyter-widgets")
        assert el.text_content() == "Hello world"


@solara.component
def ClickTaskButton():
    count = solara.use_reactive(0)

    @solara.lab.use_task(dependencies=None)
    def on_click():
        count.value += 1

    return solara.Button(f"Clicked: {count}", on_click=on_click)


def test_kernel_asyncio(browser: playwright.sync_api.Browser, solara_server, solara_app, extra_include_path, request):
    if request.node.callspec.params["solara_server"] != "starlette":
        pytest.skip("Async is only supported on starlette.")
        return
    # ClickTaskButton also tests the use of tasks
    try:
        threaded = solara.server.settings.kernel.threaded
        solara.server.settings.kernel.threaded = False
        with extra_include_path(HERE), solara_app("server_test:ClickTaskButton"):
            context1 = browser.new_context()
            page1 = context1.new_page()
            page1.goto(solara_server.base_url)
            page1.locator("text=Clicked: 0").click()
            page1.locator("text=Clicked: 1").click()
            context2 = browser.new_context()
            page2 = context2.new_page()
            page2.goto(solara_server.base_url)
            page2.locator("text=Clicked: 0").click()
            page2.locator("text=Clicked: 1").click()
            page1.locator("text=Clicked: 2").wait_for()
            page2.locator("text=Clicked: 2").wait_for()
    finally:
        page1.close()
        page2.close()
        context1.close()
        context2.close()
        solara.server.settings.kernel.threaded = threaded


def _session_cookies(response: requests.Response) -> Dict[str, str]:
    headers = [header.lower() for header in response.raw.headers.getlist("set-cookie")]
    return {header.split("=", 1)[0]: header for header in headers}


def test_session_cookies(solara_server, solara_app, extra_include_path):
    with extra_include_path(HERE), solara_app("server_test:ClickButton"):
        # on http://localhost: Secure + SameSite=None for cross-site iframes, plus a Lax copy for Safari
        cookies = _session_cookies(requests.get(solara_server.base_url))
        secure = cookies[solara.server.server.COOKIE_KEY_SESSION_ID]
        lax = cookies[solara.server.server.COOKIE_KEY_SESSION_ID_LAX]
        assert "secure" in secure and "samesite=none" in secure
        assert "secure" not in lax and "samesite=lax" in lax
        assert secure.split(";")[0].split("=")[1] == lax.split(";")[0].split("=")[1]
        # Safari only sends the Lax copy back: the server must keep using that session id
        cookies = _session_cookies(requests.get(solara_server.base_url, cookies={solara.server.server.COOKIE_KEY_SESSION_ID_LAX: "safari-id"}))
        assert cookies[solara.server.server.COOKIE_KEY_SESSION_ID].startswith(solara.server.server.COOKIE_KEY_SESSION_ID + "=safari-id;")
        # over https Safari accepts the Secure cookie, so no Lax copy
        cookies = _session_cookies(requests.get(solara_server.base_url, headers={"x-forwarded-proto": "https"}))
        assert solara.server.server.COOKIE_KEY_SESSION_ID in cookies
        assert solara.server.server.COOKIE_KEY_SESSION_ID_LAX not in cookies


def test_cdn_secure(solara_server, solara_app, extra_include_path):
    cdn_url = solara_server.base_url + "/_solara/cdn"
    assert solara.settings.assets.proxy

    with extra_include_path(HERE), solara_app("server_test:ClickButton"):
        url = cdn_url + "/vue-grid-layout@1.0.2/dist/vue-grid-layout.min.js"
        response = requests.get(url)
        assert response.status_code == 200
        # create a file in /share/solara
        test_file = settings.assets.proxy_cache_dir.parent / "not-allowed"
        test_file.write_text("test")
        url = cdn_url + "/..%2fnot-allowed"
        response = requests.get(url)
        assert response.status_code == 404

        # test sibling directory with similar prefix
        sibling_dir = settings.assets.proxy_cache_dir.parent / (settings.assets.proxy_cache_dir.name + "_sibling")
        sibling_dir.mkdir(exist_ok=True)
        (sibling_dir / "secret").write_text("not allowed")
        url = cdn_url + "/..%2f" + sibling_dir.name + "%2fsecret"
        response = requests.get(url)
        assert response.status_code == 404


def test_nbextension_secure(solara_server, solara_app, extra_include_path):
    nbextensions_url = solara_server.base_url + "/jupyter/nbextensions"
    nbextensions_directories = [k for k in solara.server.server.nbextensions_directories if k.exists()]
    assert nbextensions_directories, "we should at least test one directory"
    nbextensions_directory = nbextensions_directories[0]

    with extra_include_path(HERE), solara_app("server_test:ClickButton"):
        url = nbextensions_url + "/jupyter-vuetify/nodeps.js"
        response = requests.get(url)
        assert response.status_code == 200
        test_file = nbextensions_directory.parent / "not-allowed"
        test_file.write_text("test")
        url = nbextensions_url + "/..%2fnot-allowed"
        response = requests.get(url)
        assert response.status_code == 404

        url = nbextensions_url + "/foo/..%2f..%2fnot-allowed"
        response = requests.get(url)
        assert response.status_code == 404


def test_assets_secure(solara_server, solara_app, extra_include_path):
    assets_url = solara_server.base_url + "/static/assets"
    assets_directory = solara.server.server.solara_static.parent / "assets"

    with extra_include_path(HERE), solara_app("server_test:ClickButton"):
        url = assets_url + "/theme.js"
        response = requests.get(url)
        assert response.status_code == 200
        test_file = assets_directory.parent / "__init__.py"
        assert test_file.exists()
        url = assets_url + "/..%2f__init__.py"
        response = requests.get(url)
        assert response.status_code == 404

        url = assets_url + "/foo/..%2f..%2f__init__.py"
        response = requests.get(url)
        assert response.status_code == 404


def test_public_secure(solara_server, solara_app, extra_include_path):
    public_url = solara_server.base_url + "/static/public"

    with solara_app(str(HERE / "apps/secure/app.py")):
        apps = list(solara.server.app.apps.values())
        assert len(apps) == 1
        app = apps[0]
        public_directory = app.directory.parent / "public"
        url = public_url + "/test.txt"
        response = requests.get(url)
        assert response.status_code == 200
        test_file = public_directory.parent / "not-allowed"
        assert test_file.exists()
        url = public_url + "/..%2fnot-allowed"
        response = requests.get(url)
        assert response.status_code == 404

        url = public_url + "/foo/..%2f..%2fnot-allowed"
        response = requests.get(url)
        assert response.status_code == 404


def test_static_secure(solara_server, solara_app, extra_include_path):
    static_url = solara_server.base_url + "/static"
    static_directory = solara.server.server.solara_static

    with extra_include_path(HERE), solara_app("server_test:ClickButton"):
        url = static_url + "/main.js"
        response = requests.get(url)
        assert response.status_code == 200
        test_file = static_directory.parent / "__init__.py"
        assert test_file.exists()
        url = static_url + "/..%2f__init__.py"
        response = requests.get(url)
        assert response.status_code == 404

        url = static_url + "/foo/..%2f..%2f__init__.py"
        response = requests.get(url)
        assert response.status_code == 404


def test_app_that_fails_to_load_does_not_break_the_next_test(solara_app, tmp_path: Path):
    # the failed app must not leave the reloader attached, or every later test fails with
    # "Previous reloader still had a on_change attached"
    failing_app = tmp_path / "failing_app.py"
    failing_app.write_text("raise ZeroDivisionError('this app fails to load')\n")
    with pytest.raises(ZeroDivisionError):
        with solara_app(str(failing_app)):
            pass
    with solara_app("tests.integration.testapp"):
        pass


def test_nodeps_preloads_match_requirejs_without_double_fetch(page_session: playwright.sync_api.Page, solara_server, solara_app, extra_include_path):
    with extra_include_path(HERE), solara_app("server_test:ClickButton"):
        context = page_session.context.browser.new_context()
        try:
            page = context.new_page()
            requests_seen = []
            page.on("request", lambda req: requests_seen.append(req.url))
            page.goto(solara_server.base_url)
            page.locator("text=Clicked: 0").wait_for()

            preloads = page.evaluate(
                """() => Array.from(document.head.querySelectorAll('link[rel="preload"][as="script"]'))
                    .map(el => ({ href: el.href, crossorigin: el.getAttribute('crossorigin') }))"""
            )
            preload_href_by_name: Dict[str, str] = {}
            for name in ("jupyter-vue", "jupyter-vuetify"):
                preload = next((p for p in preloads if f"/nbextensions/{name}/nodeps.js" in p["href"]), None)
                assert preload is not None, f"missing preload hint for {name}/nodeps.js in {preloads}"
                assert preload["crossorigin"] is None, f"preload for {name} must omit crossorigin"
                preload_href_by_name[name] = preload["href"]

            requirejs_scripts = page.evaluate(
                """() => Array.from(document.querySelectorAll('script[data-requiremodule]'))
                    .map(el => ({ mod: el.getAttribute('data-requiremodule'), src: el.src }))"""
            )
            for name, preload_href in preload_href_by_name.items():
                matching_scripts = [s for s in requirejs_scripts if f"/nbextensions/{name}/nodeps.js" in s["src"]]
                assert len(matching_scripts) == 1, f"expected RequireJS script for {name}, got {requirejs_scripts}"
                assert matching_scripts[0]["src"] == preload_href

            vue_reqs = [u for u in requests_seen if "/nbextensions/jupyter-vue/nodeps.js" in u]
            vuetify_reqs = [u for u in requests_seen if "/nbextensions/jupyter-vuetify/nodeps.js" in u]
            assert vue_reqs == [preload_href_by_name["jupyter-vue"]], f"expected single preloaded fetch for jupyter-vue/nodeps.js, got {vue_reqs}"
            assert vuetify_reqs == [preload_href_by_name["jupyter-vuetify"]], (
                f"expected single preloaded fetch for jupyter-vuetify/nodeps.js, got {vuetify_reqs}"
            )
        finally:
            context.close()


def test_mounts_before_window_load(page_session: playwright.sync_api.Page, solara_server, solara_app, extra_include_path):
    with extra_include_path(HERE), solara_app("server_test:ClickButton"):
        context = page_session.context.browser.new_context()
        pending_routes = []
        try:
            page = context.new_page()

            def hold_image(route: playwright.sync_api.Route):
                pending_routes.append(route)

            page.route("**/slow-subresource-test.png", hold_image)
            page.add_init_script(
                """
                document.addEventListener('DOMContentLoaded', () => {
                    const img = document.createElement('img');
                    img.src = '/static/assets/slow-subresource-test.png';
                    document.body.appendChild(img);
                }, { once: true });
                """
            )

            page.goto(solara_server.base_url + "/", wait_until="domcontentloaded")
            page.locator("text=Clicked: 0").wait_for()
            assert len(pending_routes) >= 1
            assert page.evaluate("document.readyState") == "interactive"

            for route in list(pending_routes):
                route.abort()
            pending_routes.clear()
            page.wait_for_function("() => document.readyState === 'complete'")
        finally:
            for route in pending_routes:
                try:
                    route.abort()
                except Exception:
                    pass
            context.close()
