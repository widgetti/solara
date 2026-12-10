import os
from pathlib import Path
import shutil
from typing import List

import ipyvue
import ipywidgets as widgets
import playwright.sync_api
import pytest
import traitlets

import solara
import solara.server.kernel_context
import solara.server.server
import solara.server.settings
import solara.settings

HERE = Path(__file__).parent
REPO_ROOT = HERE.parent.parent


class LiteTestCard(ipyvue.VueTemplate):
    template = traitlets.Unicode(
        """
        <template>
            <div data-testid="lite-sfc">
                <span>{{ title }}</span>
                <button data-testid="lite-sfc-btn" @click="bump()">SFC +10</button>
            </div>
        </template>
        """
    ).tag(sync=True)
    title = traitlets.Unicode("Card").tag(sync=True)

    def __init__(self, bump_cb=None, **kwargs):
        super().__init__(**kwargs)
        self._bump_cb = bump_cb

    def vue_bump(self, _data=None):
        if self._bump_cb:
            self._bump_cb()


@solara.component
def LiteHomeApp():
    count, set_count = solara.use_state(0)
    text, set_text = solara.use_state("init")
    checked, set_checked = solara.use_state(False)
    show_classic, set_show_classic = solara.use_state(False)
    slider_val, set_slider_val = solara.use_state(7)
    math_text, set_math_text = solara.use_state(r"$E = mc^2$")
    context = solara.server.kernel_context.get_current_context()

    def disconnect_and_bump():
        assert context is not None
        for ws in list(context.kernel.session.websockets):
            ws.close()
        set_count(lambda c: c + 50)

    with solara.Column():
        solara.Text(f"LITE_STATE:count={count}|text={text}|checked={checked}|slider={slider_val}")
        solara.Button(
            label="Inc",
            attributes={"data-testid": "inc-btn"},
            on_click=lambda: set_count(lambda c: c + 1),
        )
        solara.Button(
            label="DisconnectAndBump",
            attributes={"data-testid": "disconnect-bump-btn"},
            on_click=disconnect_and_bump,
        )
        solara.Button(
            label="ShowClassic",
            attributes={"data-testid": "show-classic-btn"},
            on_click=lambda: set_show_classic(True),
        )
        solara.Button(
            label="SwapMath",
            attributes={"data-testid": "swap-math-btn"},
            on_click=lambda: set_math_text(r"$\alpha$"),
        )
        solara.InputText(label="Echo", value=text, on_value=set_text, continuous_update=True)
        solara.Checkbox(label="CheckMe", value=checked, on_value=set_checked)
        LiteTestCard.element(title=f"Card {count}", bump_cb=lambda: set_count(lambda c: c + 10))
        if show_classic:
            widgets.IntSlider.element(
                value=slider_val,
                min=0,
                max=20,
                layout=widgets.Layout(width="320px"),
                on_value=set_slider_val,
            )
            widgets.Checkbox.element(
                value=False,
                description='<svg onload="window.__liteXss=1"></svg><span onclick="window.__liteXss=1"><b>SafeLabel</b></span>',
                description_allow_html=True,
            )
            widgets.Label.element(value=math_text)
            widgets.Output.element(outputs=({"output_type": "display_data", "data": {"text/plain": f"LITE_OUTPUT:{slider_val}"}, "metadata": {}},))
            # Multiple classic sibling widgets after Vue elements verify lite model cid never collides with Backbone cid
            for i in range(1, 9):
                widgets.Label.element(value=f"CLASSIC_SIBLING_{i}")
            # Mixed widget tree: classic VBox wrapping a Vuetify Button (exercises Lumino -> lite view lifecycle)
            with widgets.VBox.element():
                solara.Button(
                    label="InsideVBox",
                    attributes={"data-testid": "vbox-child-btn"},
                    on_click=lambda: set_count(lambda c: c + 5),
                )


@pytest.fixture
def lite_frontend_env(tmp_path: Path):
    if solara.server.server.ipywidgets_major != 8:
        pytest.skip("Lite frontend runtime requires ipywidgets 8")
    if solara.server.server.vue3:
        pkg_dir = REPO_ROOT / "packages" / "solara-vuetify3-app" / "dist"
        cdn_rel = Path("@widgetti") / "solara-vuetify3-app@5.3.0" / "dist"
    else:
        pkg_dir = REPO_ROOT / "packages" / "solara-vuetify-app" / "dist"
        cdn_rel = Path("@widgetti") / "solara-vuetify-app@10.2.0" / "dist"

    if not (pkg_dir / "solara-vuetify-app8.lite.min.js").exists():
        if os.environ.get("CI"):
            pytest.fail(f"Lite bundle missing in CI at {pkg_dir}")
        pytest.skip(f"Lite bundle not built at {pkg_dir}")

    cdn_dir = tmp_path / "cdn"
    target = cdn_dir / cdn_rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(pkg_dir, target)

    orig_runtime = solara.server.settings.server.frontend_runtime
    orig_proxy = solara.settings.assets.proxy
    orig_cache = solara.server.settings.assets.proxy_cache_dir
    orig_mode = solara.server.settings.main.mode
    try:
        solara.server.server.cache_memory.clear()
        solara.server.settings.server.frontend_runtime = "lite"
        solara.settings.assets.proxy = True
        solara.server.settings.assets.proxy_cache_dir = cdn_dir
        solara.server.settings.main.mode = "production"
        yield cdn_dir
    finally:
        solara.server.server.cache_memory.clear()
        solara.server.settings.server.frontend_runtime = orig_runtime
        solara.settings.assets.proxy = orig_proxy
        solara.server.settings.assets.proxy_cache_dir = orig_cache
        solara.server.settings.main.mode = orig_mode


def test_lite_frontend_end_to_end(
    lite_frontend_env,
    page_session: playwright.sync_api.Page,
    solara_server,
    solara_app,
    extra_include_path,
):
    urls: List[str] = []
    console_errors: List[str] = []
    page_errors: List[str] = []

    def on_response(resp):
        urls.append(resp.url)

    def on_console(msg):
        if msg.type == "error":
            console_errors.append(msg.text)

    def on_pageerror(err):
        stack = getattr(err, "stack", None)
        page_errors.append(f"{err}\n{stack}" if stack else str(err))

    page_session.on("response", on_response)
    page_session.on("console", on_console)
    page_session.on("pageerror", on_pageerror)
    try:
        with extra_include_path(HERE), solara_app("frontend_lite_test:LiteHomeApp"):
            solara.server.server.cache_memory.clear()
            page_session.goto(solara_server.base_url)
            page_session.locator("text=LITE_STATE:count=0|text=init|checked=False|slider=7").wait_for()

            # Lite bundle loaded; eager vuetify chunk loaded once without duplicate requests;
            # require.js, classic chunk, and KaTeX chunk stayed out of initial load
            assert any("solara-vuetify-app8.lite.min.js" in u for u in urls)
            assert sum(1 for u in urls if "lite.vuetify.min.js" in u) == 1
            assert sum(1 for u in urls if "lite.vuetify.min.css" in u) == 1
            assert page_session.evaluate("""() => document.head.querySelectorAll('link[href*="lite.vuetify"]').length""") == 1
            assert not any("requirejs@2.3.6/require.js" in u for u in urls)
            assert not any("lite-classic-widgets" in u for u in urls)
            assert not any("lite-katex" in u for u in urls)
            # Minimal lodash shim is available for Solara Vue templates before classic chunk loads
            assert page_session.evaluate("() => Boolean(window._) && typeof window._.debounce === 'function' && typeof window._.isEqual === 'function'")

            # Vuetify button, SFC event, TextField, and Checkbox interactions
            page_session.locator("[data-testid='inc-btn']").click()
            page_session.locator("text=LITE_STATE:count=1|").wait_for()

            page_session.locator("[data-testid='lite-sfc-btn']").click()
            page_session.locator("text=LITE_STATE:count=11|").wait_for()

            inp = page_session.locator("input[type='text']").first
            inp.click()
            inp.fill("typed")
            page_session.locator("text=text=typed|").wait_for()

            page_session.locator("label:has-text('CheckMe')").click()
            page_session.locator("text=checked=True|").wait_for()

            # Hot reconnect with server-side mutation while disconnected
            assert console_errors == []
            assert page_errors == []
            page_session.locator("[data-testid='disconnect-bump-btn']").click()
            page_session.locator("text=LITE_STATE:count=61|").wait_for()
            # Abrupt server-side ws.close() on Flask can log a Chromium WebSocket transport error
            console_errors = [e for e in console_errors if "WebSocket connection to" not in e]

            # Lazy-load classic widgets (IntSlider with Layout, sanitized HTML Checkbox, Output, Label with KaTeX)
            page_session.locator("[data-testid='show-classic-btn']").click()
            page_session.locator(".widget-slider").wait_for()
            assert page_session.locator(".widget-slider").evaluate("el => el.style.width") == "320px"
            page_session.locator("text=SafeLabel").wait_for()
            assert page_session.evaluate("() => window.__liteXss === undefined && document.querySelector('[onclick]') === null")
            page_session.locator("text=LITE_OUTPUT:7").wait_for()
            page_session.locator(".katex").first.wait_for()
            page_session.locator("[data-testid='vbox-child-btn']").click()
            page_session.locator("text=LITE_STATE:count=66|").wait_for()
            # Every classic sibling rendered (no Backbone cid collision duplicating child 0)
            for i in range(1, 9):
                page_session.locator(f"text=CLASSIC_SIBLING_{i}").wait_for()
            assert any("lite-classic-widgets" in u for u in urls)
            assert any("lite-katex" in u for u in urls)
            # Lazy chunk CSS is inserted before Solara's style.css so cascade order matches default mode
            assert page_session.evaluate("""() => {
                const links = Array.from(document.head.querySelectorAll('link[rel="stylesheet"]'));
                const styleIdx = links.findIndex(l => l.href.includes('/static/assets/style.css'));
                const lazyIdx = links.findIndex(l => /\\/lite\\.[^/]+\\.css/.test(l.href));
                return styleIdx !== -1 && lazyIdx !== -1 && lazyIdx < styleIdx;
            }""")

            # Dynamic KaTeX update on DescriptionView
            page_session.locator("[data-testid='swap-math-btn']").click()
            page_session.locator(".katex .mathnormal").first.wait_for()

            assert console_errors == []
            assert page_errors == []
    finally:
        page_session.remove_listener("response", on_response)
        page_session.remove_listener("console", on_console)
        page_session.remove_listener("pageerror", on_pageerror)


def test_lite_frontend_lazy_vuetify(
    lite_frontend_env,
    tmp_path: Path,
    page_session: playwright.sync_api.Page,
    solara_server,
    solara_app,
):
    app_file = tmp_path / "lazy_vuetify_app.py"
    app_file.write_text(
        """
import ipyvue
import ipywidgets as widgets
import traitlets
import solara


class LazyVuetifyShell(ipyvue.VueTemplate):
    template = traitlets.Unicode(
        '''
        <template>
            <div data-testid="pure-vue-root">
                <span>PURE_VUE_STATE:vuetify={{ show_vuetify }}|clicks={{ clicks }}</span>
                <button data-testid="enable-vuetify-btn" @click="enable_vuetify()">Enable Vuetify</button>
            </div>
        </template>
        '''
    ).tag(sync=True)
    show_vuetify = traitlets.Bool(False).tag(sync=True)
    clicks = traitlets.Int(0).tag(sync=True)

    def __init__(self, enable_cb=None, **kwargs):
        super().__init__(**kwargs)
        self._enable_cb = enable_cb

    def vue_enable_vuetify(self, _data=None):
        if self._enable_cb:
            self._enable_cb()


@solara.component
def Layout(children=[]):
    return solara.Div(children=children)


@solara.component
def Page():
    show_vuetify, set_show_vuetify = solara.use_state(False)
    clicks, set_clicks = solara.use_state(0)
    with solara.Div():
        solara.Text("PLAIN_HTML_HEADER")
        LazyVuetifyShell.element(
            show_vuetify=show_vuetify,
            clicks=clicks,
            enable_cb=lambda: set_show_vuetify(True),
        )
        if show_vuetify:
            with solara.AppLayout():
                solara.AppBarTitle("LazyAppBarTitle")
                solara.Button(
                    label="LazyVuetifyBtn",
                    attributes={"data-testid": "lazy-vuetify-btn"},
                    on_click=lambda: set_clicks(lambda c: c + 1),
                )
"""
    )
    urls: List[str] = []
    console_errors: List[str] = []
    page_errors: List[str] = []

    def on_response(resp):
        urls.append(resp.url)

    def on_console(msg):
        if msg.type == "error":
            console_errors.append(msg.text)

    def on_pageerror(err):
        stack = getattr(err, "stack", None)
        page_errors.append(f"{err}\n{stack}" if stack else str(err))

    orig_vuetify_loading = solara.server.settings.server.vuetify_loading
    solara.server.settings.server.vuetify_loading = "lazy"
    page_session.on("response", on_response)
    page_session.on("console", on_console)
    page_session.on("pageerror", on_pageerror)
    try:
        with solara_app(str(app_file)):
            solara.server.server.cache_memory.clear()
            page_session.goto(solara_server.base_url)
            page_session.locator("text=PLAIN_HTML_HEADER").wait_for()
            page_session.locator("text=PURE_VUE_STATE:vuetify=false|clicks=0").wait_for()

            # Initial load had zero Vuetify JS, Vuetify CSS, or jupyter-vuetify
            assert any("solara-vuetify-app8.lite.min.js" in u for u in urls)
            assert not any("lite.vuetify" in u for u in urls)
            assert not any("jupyter-vuetify" in u for u in urls)
            assert page_session.evaluate("() => typeof window.Vuetify === 'undefined'")
            assert console_errors == []
            assert page_errors == []

            # Dynamically mount AppLayout (VAppBar + VMain) and a Vuetify button -> lazy-loads Vuetify JS + CSS on demand
            page_session.locator("[data-testid='enable-vuetify-btn']").click()
            page_session.locator("text=LazyAppBarTitle").wait_for()
            page_session.locator("[data-testid='lazy-vuetify-btn']").wait_for()
            page_session.locator("[data-testid='lazy-vuetify-btn']").click()
            page_session.locator("text=PURE_VUE_STATE:vuetify=true|clicks=1").wait_for()

            assert any("lite.vuetify.min.js" in u for u in urls)
            assert any("lite.vuetify.min.css" in u for u in urls)
            assert any("jupyter-vuetify" in u for u in urls)
            assert page_session.evaluate("""() => {
                const links = Array.from(document.head.querySelectorAll('link[rel="stylesheet"]'));
                const styleIdx = links.findIndex(l => l.href.includes('/static/assets/style.css'));
                const vuetifyIdx = links.findIndex(l => l.href.includes('lite.vuetify.min.css'));
                return styleIdx !== -1 && vuetifyIdx !== -1 && vuetifyIdx < styleIdx;
            }""")
            assert console_errors == []
            assert page_errors == []
    finally:
        solara.server.settings.server.vuetify_loading = orig_vuetify_loading
        solara.server.server.cache_memory.clear()
        page_session.remove_listener("response", on_response)
        page_session.remove_listener("console", on_console)
        page_session.remove_listener("pageerror", on_pageerror)


def test_lite_frontend_vuetify_off(
    lite_frontend_env,
    tmp_path: Path,
    page_session: playwright.sync_api.Page,
    solara_server,
    solara_app,
):
    app_file = tmp_path / "vuetify_off_app.py"
    app_file.write_text(
        """
import ipyvue
import traitlets
import solara


class OffShell(ipyvue.VueTemplate):
    template = traitlets.Unicode(
        '''
        <template>
            <div>
                <span>OFF_STATE:vuetify={{ show_vuetify }}</span>
                <button data-testid="try-vuetify-btn" @click="enable_vuetify()">Try Vuetify</button>
            </div>
        </template>
        '''
    ).tag(sync=True)
    show_vuetify = traitlets.Bool(False).tag(sync=True)

    def __init__(self, enable_cb=None, **kwargs):
        super().__init__(**kwargs)
        self._enable_cb = enable_cb

    def vue_enable_vuetify(self, _data=None):
        if self._enable_cb:
            self._enable_cb()


@solara.component
def Page():
    show_vuetify, set_show_vuetify = solara.use_state(False)
    # CSS comments referencing <v-*> or $vuetify inside solara.Style must not trigger Vuetify loading,
    # and solara.Column / solara.Row / bare AppLayout must work without Vuetify.
    solara.Style("/* replaces <v-expand-transition> and $vuetify */ .off-check { color: inherit; }")
    with solara.Column(classes=["off-check"]):
        with solara.Row():
            solara.Text("VUETIFY_OFF_HEADER")
        OffShell.element(show_vuetify=show_vuetify, enable_cb=lambda: set_show_vuetify(True))
        if show_vuetify:
            solara.Button(label="BlockedBtn")
"""
    )
    urls: List[str] = []
    console_errors: List[str] = []
    page_errors: List[str] = []

    def on_response(resp):
        urls.append(resp.url)

    def on_console(msg):
        if msg.type == "error":
            console_errors.append(msg.text)

    def on_pageerror(err):
        page_errors.append(str(err))

    orig_vuetify_loading = solara.server.settings.server.vuetify_loading
    solara.server.settings.server.vuetify_loading = "off"
    page_session.on("response", on_response)
    page_session.on("console", on_console)
    page_session.on("pageerror", on_pageerror)
    try:
        with solara_app(str(app_file)):
            solara.server.server.cache_memory.clear()
            page_session.goto(solara_server.base_url)
            page_session.locator("text=VUETIFY_OFF_HEADER").wait_for()
            page_session.locator("text=OFF_STATE:vuetify=false").wait_for()

            assert any("solara-vuetify-app8.lite.min.js" in u for u in urls)
            assert not any("lite.vuetify" in u for u in urls)
            assert not any("jupyter-vuetify" in u for u in urls)
            assert console_errors == []
            assert page_errors == []

            # Direct JS loaders and AMD requests for Vuetify / jupyter-vuetify reject cleanly without fetching
            reasons = page_session.evaluate("""async () => {
                const out = [];
                for (const fn of [
                    () => window.solara.loadVuetify(),
                    () => window.solara.ensureVuetify(),
                    () => new Promise((res, rej) => requirejs(['jupyter-vuetify'], res, rej)),
                ]) {
                    try {
                        await fn();
                        out.push('resolved');
                    } catch (e) {
                        out.push(String(e && e.message || e));
                    }
                }
                return out;
            }""")
            assert all("SOLARA_SERVER_VUETIFY_LOADING=off" in r for r in reasons), reasons

            # Attempting to mount a Vuetify widget refuses to fetch Vuetify JS/CSS or jupyter-vuetify
            page_session.locator("[data-testid='try-vuetify-btn']").click()
            page_session.locator("text=OFF_STATE:vuetify=true").wait_for()
            page_session.wait_for_timeout(300)

            assert page_session.evaluate("() => typeof window.Vuetify === 'undefined'")
            assert not any("lite.vuetify" in u for u in urls)
            assert not any("jupyter-vuetify" in u for u in urls)
            assert any("SOLARA_SERVER_VUETIFY_LOADING=off" in e and "jupyter-vuetify/BtnModel" in e for e in console_errors + page_errors), (
                console_errors,
                page_errors,
            )
    finally:
        solara.server.settings.server.vuetify_loading = orig_vuetify_loading
        solara.server.server.cache_memory.clear()
        page_session.remove_listener("response", on_response)
        page_session.remove_listener("console", on_console)
        page_session.remove_listener("pageerror", on_pageerror)
