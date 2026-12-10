from pathlib import Path
from typing import Dict, List

import pytest
from playwright.sync_api import Browser, Page, expect

from solara.server import patch as server_patch
from solara.server import settings, vue_templates

requires_ipyvue_template_url = pytest.mark.skipif(
    not vue_templates.ipyvue_supports_http_templates(),
    reason="requires ipyvue with template_url and component_url support",
)


@pytest.fixture
def enable_http_templates(monkeypatch):
    vue_templates.clear()
    assert vue_templates.ipyvue_supports_http_templates(), "expected ipyvue with template_url and component_url support"
    monkeypatch.setattr(settings.server, "vue_templates_http", True)
    yield
    vue_templates.clear()


def _padded_vue(body: str, script: str = "") -> str:
    # Pad past MIN_COMPRESS_BYTES so both HTTP serving and compression are exercised.
    pad = "<!-- HTTP_ONLY_TEMPLATE_PAYLOAD " + ("x" * 1200) + " -->"
    script_block = f"\n<script>\n{script}\n</script>" if script else ""
    return f"<template>\n{body}\n{pad}\n</template>{script_block}\n"


@requires_ipyvue_template_url
def test_http_templates_cold_warm_and_interactive(solara_server, solara_app, browser: Browser, tmp_path: Path, enable_http_templates):
    tpl_file = tmp_path / "http_counter.vue"
    tpl_file.write_text(
        _padded_vue(
            """<div class="http-tpl-root">
  <span class="http-tpl-count">Count: {{ count }}</span>
  <button class="http-tpl-inc" @click="bump()">Increment</button>
  <http-test-badge label="BadgeOK"></http-test-badge>
</div>""",
            "module.exports = {};",
        ),
        encoding="utf-8",
    )
    comp_file = tmp_path / "http_badge.vue"
    comp_file.write_text(
        _padded_vue(
            """<span class="http-vcm-badge">{{ label }}</span>""",
            "module.exports = { props: ['label'] };",
        ),
        encoding="utf-8",
    )
    css_file = tmp_path / "http_style.css"
    css_file.write_text(
        ".http-tpl-styled { color: rgb(12, 134, 56) !important; }\n" + ("/* padding */\n" * 80),
        encoding="utf-8",
    )
    app_file = tmp_path / "app.py"
    app_file.write_text(
        f"""
from pathlib import Path
import ipyvue
import solara

INLINE_CSS = ".inline-only-styled {{ color: rgb(10, 20, 30) !important; }}\\n" + ("/* inline */\\n" * 80)

@solara.component_vue({str(tpl_file)!r})
def HttpCounter(count=0, event_bump=None):
    pass

@solara.component
def Page():
    ipyvue.register_component_from_file("http-test-badge", {str(comp_file)!r})
    count, set_count = solara.use_state(0)
    with solara.Column():
        solara.Style(Path({str(css_file)!r}))
        solara.Style(INLINE_CSS)
        solara.Text("Styled OK", classes=["http-tpl-styled"])
        solara.Text("Inline OK", classes=["inline-only-styled"])
        HttpCounter(count=count, event_bump=lambda *_: set_count(count + 1))
""",
        encoding="utf-8",
    )

    context = browser.new_context()
    page: Page = context.new_page()
    page.add_init_script(
        """
        window.__wm_instances = [];
        let _solara;
        Object.defineProperty(window, 'solara', {
            configurable: true,
            get() { return _solara; },
            set(v) {
                _solara = v;
                if (v && v.WidgetManager && !v.WidgetManager.prototype.__hooked) {
                    const orig = v.WidgetManager.prototype.new_model;
                    v.WidgetManager.prototype.new_model = function(...args) {
                        if (!window.__wm_instances.includes(this)) window.__wm_instances.push(this);
                        return orig.apply(this, args);
                    };
                    v.WidgetManager.prototype.__hooked = true;
                }
            },
        });
        """
    )
    responses: List[Dict[str, object]] = []
    console_errors: List[str] = []
    ws_sent: List[str] = []
    ws_recv: List[str] = []
    page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
    page.on(
        "websocket",
        lambda ws: (
            ws.on("framesent", lambda payload: ws_sent.append(payload if isinstance(payload, str) else payload.decode("utf-8", errors="replace"))),
            ws.on("framereceived", lambda payload: ws_recv.append(payload if isinstance(payload, str) else payload.decode("utf-8", errors="replace"))),
        ),
    )
    page.on(
        "response",
        lambda resp: (
            responses.append(
                {
                    "url": resp.url,
                    "status": resp.status,
                    "cache_control": resp.headers.get("cache-control"),
                    "nosniff": resp.headers.get("x-content-type-options"),
                    "encoding": resp.headers.get("content-encoding"),
                }
            )
            if "/_solara/vue-template/" in resp.url
            else None
        ),
    )

    try:
        with solara_app(str(app_file)):
            page.goto(solara_server.base_url)

            # File-backed TemplateModel, VueComponentModel, and solara.Style(Path) all render cleanly,
            # while inline string Style stays on the comm and still styles properly.
            expect(page.locator(".http-tpl-count")).to_have_text("Count: 0")
            expect(page.locator(".http-vcm-badge")).to_have_text("BadgeOK")
            expect(page.locator(".http-tpl-styled")).to_have_css("color", "rgb(12, 134, 56)")
            expect(page.locator(".inline-only-styled")).to_have_css("color", "rgb(10, 20, 30)")

            # Interactive event from HTTP-loaded TemplateModel works.
            page.locator(".http-tpl-inc").click()
            expect(page.locator(".http-tpl-count")).to_have_text("Count: 1")

            # Verify fetched template/component text never crossed the WebSocket in either direction,
            # never dirtied _buffered_state_diff, and save_changes() sends zero frames back to Python.
            assert not any("HTTP_ONLY_TEMPLATE_PAYLOAD" in frame for frame in ws_recv)
            assert not any("HTTP_ONLY_TEMPLATE_PAYLOAD" in frame for frame in ws_sent)
            url_models = page.evaluate(
                """async () => {
                    const wm = window.__wm_instances[0];
                    const models = await Promise.all(Object.values(wm._models));
                    return models
                        .filter(m => m.get('template_url') || m.get('component_url'))
                        .map(m => ({
                            name: m.get('_model_name'),
                            buffered: Object.keys(m._buffered_state_diff || {}),
                            template: m.get('template'),
                            component: m.get('component'),
                        }));
                }"""
            )
            assert len(url_models) >= 3
            for m in url_models:
                assert m["buffered"] == [], f"URL-loaded model dirtied _buffered_state_diff: {m}"
                assert m["template"] is None and m["component"] is None, f"URL-loaded model mutated synced trait: {m}"

            sent_before_save = len(ws_sent)
            page.evaluate(
                """async () => {
                    const wm = window.__wm_instances[0];
                    const models = await Promise.all(Object.values(wm._models));
                    for (const m of models) {
                        if (m.get('template_url') || m.get('component_url')) {
                            m.save_changes();
                        }
                    }
                }"""
            )
            page.wait_for_timeout(200)
            assert len(ws_sent) == sent_before_save, f"save_changes() synced back to kernel: {ws_sent[sent_before_save:]}"

            # Verify HTTP responses had signed path+?v=&sig= URLs, immutable caching and nosniff, and >=3 large templates were compressed.
            assert len(responses) >= 3, f"expected >=3 HTTP template fetches, got {responses}"
            for r in responses:
                assert "?v=" in str(r["url"]) and "&sig=" in str(r["url"]), f"expected signed versioned path URL: {r}"
                assert r["status"] == 200
                assert r["cache_control"] == "public, max-age=31536000, immutable"
                assert r["nosniff"] == "nosniff"
            compressed = [r for r in responses if r["encoding"] in ("gzip", "br")]
            assert len(compressed) >= 3, f"expected >=3 compressed template responses, got {responses}"

            # Warm reload: browser HTTP cache serves every template with transferSize == 0.
            page.reload()
            expect(page.locator(".http-tpl-count")).to_have_text("Count: 0")
            expect(page.locator(".http-vcm-badge")).to_have_text("BadgeOK")
            expect(page.locator(".http-tpl-styled")).to_have_css("color", "rgb(12, 134, 56)")

            warm_entries = page.evaluate(
                """() => performance.getEntriesByType('resource')
                    .filter(e => e.name.includes('/_solara/vue-template/'))
                    .map(e => ({ name: e.name, transferSize: e.transferSize }))"""
            )
            assert len(warm_entries) >= 3
            assert all(e["transferSize"] == 0 for e in warm_entries), f"expected browser cache hits on reload: {warm_entries}"
            assert console_errors == [], f"unexpected console errors: {console_errors}"
    finally:
        context.close()


@requires_ipyvue_template_url
def test_http_templates_hot_reload_updates_url_including_nested(solara_server, solara_app, browser: Browser, tmp_path: Path, enable_http_templates):
    child_tpl = tmp_path / "hot_child.vue"
    child_tpl.write_text(
        _padded_vue("""<div class="hot-tpl-text">Version 1</div>"""),
        encoding="utf-8",
    )
    parent_tpl = tmp_path / "hot_parent.vue"
    parent_tpl.write_text(
        _padded_vue("""<div class="hot-parent"><jupyter-widget :widget="child_widget"></jupyter-widget></div>"""),
        encoding="utf-8",
    )
    app_file = tmp_path / "app.py"
    app_file.write_text(
        f"""
import solara

@solara.component_vue({str(child_tpl)!r})
def HotChild():
    pass

@solara.component_vue({str(parent_tpl)!r})
def HotParent(child_widget=None):
    pass

@solara.component
def Page():
    with solara.Column():
        HotChild()
        HotParent(child_widget=HotChild())
""",
        encoding="utf-8",
    )

    context = browser.new_context()
    page: Page = context.new_page()
    fetched_urls: List[str] = []
    page.on(
        "response",
        lambda resp: fetched_urls.append(resp.url) if "/_solara/vue-template/" in resp.url else None,
    )

    try:
        with solara_app(str(app_file)):
            page.goto(solara_server.base_url)
            expect(page.locator(".hot-tpl-text")).to_have_count(2)
            expect(page.locator(".hot-tpl-text").nth(0)).to_have_text("Version 1")
            expect(page.locator(".hot-tpl-text").nth(1)).to_have_text("Version 1")
            v1_urls = list(fetched_urls)
            assert len(v1_urls) >= 2

            child_tpl.write_text(
                _padded_vue("""<div class="hot-tpl-text">Version 2</div>"""),
                encoding="utf-8",
            )
            server_patch._update_templates(child_tpl)

            # Both top-level AND nested <jupyter-widget> instances update to Version 2!
            expect(page.locator(".hot-tpl-text").nth(0)).to_have_text("Version 2")
            expect(page.locator(".hot-tpl-text").nth(1)).to_have_text("Version 2")
            assert len(fetched_urls) > len(v1_urls)
            assert fetched_urls[-1] != v1_urls[-1]
    finally:
        context.close()


@requires_ipyvue_template_url
def test_http_templates_style_cascade_order_under_out_of_order_fetch(solara_server, solara_app, browser: Browser, tmp_path: Path, enable_http_templates):
    import hashlib

    from solara.components.style import _build_style_template

    css_base = ".cascade-ooo-target { color: rgb(255, 0, 0) !important; }\n" + ("/* base */\n" * 60)
    css_override = ".cascade-ooo-target { color: rgb(0, 0, 255) !important; }\n" + ("/* override */\n" * 60)
    base_file = tmp_path / "base.css"
    override_file = tmp_path / "override.css"
    base_file.write_text(css_base, encoding="utf-8")
    override_file.write_text(css_override, encoding="utf-8")

    base_hash = hashlib.sha256(css_base.encode("utf-8")).hexdigest()
    base_tpl = _build_style_template(css_base, base_hash)
    base_sha = hashlib.sha256(base_tpl.encode("utf-8")).hexdigest()[:32]

    app_file = tmp_path / "app.py"
    app_file.write_text(
        f"""
from pathlib import Path
import solara

@solara.component
def Page():
    with solara.Column():
        solara.Style(Path({str(base_file)!r}))
        solara.Style(Path({str(override_file)!r}))
        solara.Text("Cascade Target", classes=["cascade-ooo-target"])
""",
        encoding="utf-8",
    )

    context = browser.new_context()
    page: Page = context.new_page()
    held_base_routes = []

    def handle_route(route):
        if base_sha in route.request.url:
            held_base_routes.append(route)
        else:
            route.continue_()

    page.route("**/_solara/vue-template/**", handle_route)

    try:
        with solara_app(str(app_file)):
            page.goto(solara_server.base_url)

            # Wait until override mounts FIRST while base is still held in flight.
            page.wait_for_function("() => document.head.querySelectorAll('style[data-solara-style]').length === 1")
            expect(page.locator(".cascade-ooo-target")).to_have_css("color", "rgb(0, 0, 255)")
            assert len(held_base_routes) == 1

            # Release base AFTER override is already in <head>; base must insert BEFORE override.
            held_base_routes[0].continue_()
            page.wait_for_function("() => document.head.querySelectorAll('style[data-solara-style]').length === 2")
            expect(page.locator(".cascade-ooo-target")).to_have_css("color", "rgb(0, 0, 255)")
    finally:
        context.close()


@requires_ipyvue_template_url
def test_http_component_url_hot_reload_and_clear(solara_server, solara_app, browser: Browser, tmp_path: Path, enable_http_templates):
    comp_file = tmp_path / "live_badge.vue"
    comp_file.write_text(
        _padded_vue("""<span class="live-badge-text">Badge V1</span>"""),
        encoding="utf-8",
    )
    host_file = tmp_path / "live_host.vue"
    host_file.write_text(
        _padded_vue("""<div class="live-host"><live-badge></live-badge></div>"""),
        encoding="utf-8",
    )
    app_file = tmp_path / "app.py"
    app_file.write_text(
        f"""
import ipyvue
import solara
from ipyvue.VueComponentRegistry import vue_component_registry

@solara.component_vue({str(host_file)!r})
def LiveHost():
    pass

@solara.component
def Page():
    ipyvue.register_component_from_file("live-badge", {str(comp_file)!r})

    def reload_badge():
        ipyvue.register_component_from_file("live-badge", {str(comp_file)!r})

    def clear_badge():
        comp = vue_component_registry["live-badge"]
        with comp.hold_sync():
            comp.component_url = None
            comp.component = ""

    with solara.Column():
        LiveHost()
        solara.Button("Reload Badge", on_click=reload_badge)
        solara.Button("Clear Badge", on_click=clear_badge)
""",
        encoding="utf-8",
    )

    context = browser.new_context()
    page: Page = context.new_page()
    try:
        with solara_app(str(app_file)):
            page.goto(solara_server.base_url)
            expect(page.locator(".live-badge-text")).to_have_text("Badge V1")

            comp_file.write_text(
                _padded_vue("""<span class="live-badge-text">Badge V2</span>"""),
                encoding="utf-8",
            )
            page.locator("button:has-text('Reload Badge')").click()
            expect(page.locator(".live-badge-text")).to_have_text("Badge V2")

            page.locator("button:has-text('Clear Badge')").click()
            expect(page.locator(".live-badge-text")).to_have_count(0)
    finally:
        context.close()
