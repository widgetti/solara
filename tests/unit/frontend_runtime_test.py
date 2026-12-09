import logging
from pathlib import Path
import subprocess
import sys
from unittest import mock

import pytest

import solara
import solara.server.app as appmod
import solara.server.kernel_context as kernel_context
import solara.server.server as server
import solara.server.settings as server_settings


def test_frontend_runtime_invalid_setting():
    solara_root = str(Path(solara.__file__).resolve().parent.parent)
    code = f"import os, sys; sys.path.insert(0, {solara_root!r}); os.environ['SOLARA_SERVER_FRONTEND_RUNTIME'] = 'invalid'; import solara.server.settings"
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode != 0
    assert "SOLARA_SERVER_FRONTEND_RUNTIME" in proc.stderr


def test_vuetify_loading_invalid_setting():
    solara_root = str(Path(solara.__file__).resolve().parent.parent)
    code = f"import os, sys; sys.path.insert(0, {solara_root!r}); os.environ['SOLARA_SERVER_VUETIFY_LOADING'] = 'invalid'; import solara.server.settings"
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode != 0
    assert "SOLARA_SERVER_VUETIFY_LOADING" in proc.stderr


@pytest.mark.parametrize("vue3", [False, True])
@pytest.mark.parametrize("mode", ["production", "development"])
def test_read_root_default_vs_lite(monkeypatch, tmp_path: Path, vue3: bool, mode: str):
    app_file = tmp_path / "app.py"
    app_file.write_text("import solara\n@solara.component\ndef Page():\n    solara.Text('hello')\n")

    prev_ctx = kernel_context.get_current_context()
    prev_apps = dict(appmod.apps)
    kernel_context.set_current_context(None)
    app_script = appmod.AppScript(str(app_file))
    appmod.apps["__default__"] = app_script
    monkeypatch.setattr(server_settings.main, "mode", mode)
    js_ext = ".min.js" if mode == "production" else ".js"
    css_ext = ".min.css" if mode == "production" else ".css"
    pkg = "@widgetti/solara-vuetify3-app@5.2.1" if vue3 else "@widgetti/solara-vuetify-app@10.1.2"
    try:
        with mock.patch.object(server, "vue3", vue3), mock.patch.object(server, "ipywidgets_major", 8):
            monkeypatch.setattr(server_settings.server, "frontend_runtime", "default")
            monkeypatch.setattr(server_settings.server, "vuetify_loading", "lazy")
            html_default = server.read_root("/")
            assert html_default is not None
            assert f"{pkg}/dist/solara-vuetify-app8{js_ext}" in html_default
            assert f"{pkg}/dist/main8.css" in html_default
            assert "requirejs@2.3.6/require.js" in html_default
            assert "window.solara.nbextensionsReady = new Promise(" in html_default
            assert ".lite." not in html_default
            assert "lite.vuetify" not in html_default

            monkeypatch.setattr(server_settings.server, "frontend_runtime", "lite")
            monkeypatch.setattr(server_settings.server, "vuetify_loading", "eager")
            html_lite = server.read_root("/")
            assert html_lite is not None
            assert f"{pkg}/dist/solara-vuetify-app8.lite{js_ext}" in html_lite
            assert f"{pkg}/dist/main8.lite.css" in html_lite
            assert f"{pkg}/dist/lite.vuetify{css_ext}" in html_lite
            assert (
                f'<script src="/_solara/cdn/{pkg}/dist/lite.vuetify{js_ext}"></script>' in html_lite
                or f'{pkg}/dist/lite.vuetify{js_ext}"></script>' in html_lite
            )
            assert "<v-app " in html_lite
            assert "requirejs@2.3.6/require.js" not in html_lite
            assert "window.solara.WidgetManager.installAmd" in html_lite
            assert 'media="print" onload="this.media=\'all\'"' in html_lite
            assert "window.solara.nbextensionsReady = new Promise(" in html_lite

            monkeypatch.setattr(server_settings.server, "vuetify_loading", "prefetch")
            html_prefetch = server.read_root("/")
            assert html_prefetch is not None
            assert 'rel="prefetch" as="style" href="' in html_prefetch and f"{pkg}/dist/lite.vuetify{css_ext}" in html_prefetch
            assert 'rel="prefetch" as="script" href="' in html_prefetch and f"{pkg}/dist/lite.vuetify{js_ext}" in html_prefetch
            assert f'lite.vuetify{js_ext}"></script>' not in html_prefetch
            assert "solara-shell-overlay" in html_prefetch
            assert "<v-app " not in html_prefetch

            monkeypatch.setattr(server_settings.server, "vuetify_loading", "lazy")
            html_lazy = server.read_root("/")
            assert html_lazy is not None
            assert "lite.vuetify" not in html_lazy
            assert "jupyter-vuetify/nodeps.js" not in html_lazy
            assert "solara-shell-overlay" in html_lazy
            assert "<v-app " not in html_lazy

            # Pre-rendered SSG markup containing Vuetify classes still emits Vuetify CSS in lazy mode
            html_ssg_lazy = server.read_root("/", ssg_data={"html": '<div class="v-btn">Hi</div>', "styles": [], "metas": [], "title": "SSG"})
            assert html_ssg_lazy is not None
            assert f'data-href="lite.vuetify{css_ext}" rel="stylesheet"' in html_ssg_lazy

            monkeypatch.setattr(server_settings.server, "vuetify_loading", "off")
            html_off = server.read_root("/")
            assert html_off is not None
            assert "lite.vuetify" not in html_off
            assert "jupyter-vuetify/nodeps" not in html_off
            assert "Vuetify loading is disabled (SOLARA_SERVER_VUETIFY_LOADING=off)" in html_off
            assert "solara-shell-overlay" in html_off
            assert "<v-app " not in html_off

            # Off mode refuses Vuetify CSS even when pre-rendered SSG markup has Vuetify classes
            html_ssg_off = server.read_root("/", ssg_data={"html": '<div class="v-btn">Hi</div>', "styles": [], "metas": [], "title": "SSG"})
            assert html_ssg_off is not None
            assert "lite.vuetify" not in html_ssg_off
    finally:
        app_script.close()
        appmod.apps.clear()
        appmod.apps.update(prev_apps)
        kernel_context.set_current_context(prev_ctx)


def test_read_root_lite_falls_back_on_ipywidgets7(monkeypatch, tmp_path: Path, caplog):
    app_file = tmp_path / "app.py"
    app_file.write_text("import solara\n@solara.component\ndef Page():\n    solara.Text('hello')\n")

    prev_ctx = kernel_context.get_current_context()
    prev_apps = dict(appmod.apps)
    kernel_context.set_current_context(None)
    app_script = appmod.AppScript(str(app_file))
    appmod.apps["__default__"] = app_script
    monkeypatch.setattr(server_settings.server, "frontend_runtime", "lite")
    monkeypatch.setattr(server, "_warned_lite_ipywidgets_fallback", False)
    try:
        with caplog.at_level(logging.WARNING, logger="solara.server.server"), mock.patch.object(server, "ipywidgets_major", 7):
            html = server.read_root("/")
            html2 = server.read_root("/")
        assert html is not None
        assert html2 is not None
        assert "solara-vuetify-app7" in html
        assert ".lite." not in html
        assert "requirejs@2.3.6/require.js" in html
        warnings = [r for r in caplog.records if "requires ipywidgets 8" in r.message]
        assert len(warnings) == 1
    finally:
        app_script.close()
        appmod.apps.clear()
        appmod.apps.update(prev_apps)
        kernel_context.set_current_context(prev_ctx)


def test_client_version_changes_with_frontend_runtime(monkeypatch):
    monkeypatch.setattr(server_settings.server, "frontend_runtime", "default")
    monkeypatch.setattr(server_settings.server, "vuetify_loading", "eager")
    v_default = appmod.client_version()
    monkeypatch.setattr(server_settings.server, "frontend_runtime", "lite")
    v_lite_eager = appmod.client_version()
    monkeypatch.setattr(server_settings.server, "vuetify_loading", "lazy")
    v_lite_lazy = appmod.client_version()
    monkeypatch.setattr(server_settings.server, "vuetify_loading", "off")
    v_lite_off = appmod.client_version()
    assert len({v_default, v_lite_eager, v_lite_lazy, v_lite_off}) == 4


def test_layout_containers_avoid_vuetify_sheet_in_lite_non_eager_mode(monkeypatch):
    import ipyvuetify as v
    import solara

    @solara.component
    def LayoutPage():
        with solara.AppLayout(navigation=False, title=None):
            with solara.Column(margin=2):
                with solara.Row(gap="8px"):
                    solara.Text("inside")

    monkeypatch.setattr(server_settings.server, "frontend_runtime", "lite")
    monkeypatch.setattr(server_settings.server, "vuetify_loading", "off")
    box, rc = solara.render_fixed(LayoutPage(), handle_error=False)
    try:
        widgets_seen = []

        def walk(w):
            widgets_seen.append(w)
            for child in getattr(w, "children", ()) or ():
                if hasattr(child, "_model_name"):
                    walk(child)

        walk(box)
        non_html_vuetify = [type(w).__name__ for w in widgets_seen if getattr(w, "_model_module", None) == "jupyter-vuetify" and not isinstance(w, v.Html)]
        assert non_html_vuetify == [], non_html_vuetify
        # Inline flex and margin are preserved when Vuetify CSS is absent
        styles = [getattr(w, "style_", "") or "" for w in widgets_seen]
        assert any("display: flex;" in s and "margin: 8px;" in s for s in styles), styles
    finally:
        rc.close()

    monkeypatch.setattr(server_settings.server, "vuetify_loading", "eager")
    box_eager, rc_eager = solara.render_fixed(LayoutPage(), handle_error=False)
    try:
        widgets_eager = []

        def walk_eager(w):
            widgets_eager.append(w)
            for child in getattr(w, "children", ()) or ():
                if hasattr(child, "_model_name"):
                    walk_eager(child)

        walk_eager(box_eager)
        assert any(isinstance(w, v.Sheet) for w in widgets_eager)
    finally:
        rc_eager.close()


def test_applayout_preserves_sidebar_and_appbar_portals_in_lite_lazy_mode(monkeypatch):
    import ipyvuetify as v
    import solara

    @solara.component
    def PortalPage():
        with solara.AppLayout():
            with solara.Sidebar():
                solara.Text("sidebar text")
            with solara.AppBarTitle():
                solara.Text("app bar title")
            solara.Text("main content")

    monkeypatch.setattr(server_settings.server, "frontend_runtime", "lite")
    monkeypatch.setattr(server_settings.server, "vuetify_loading", "lazy")
    box, rc = solara.render_fixed(PortalPage(), handle_error=False)
    try:
        widgets_seen = []

        def walk(w):
            widgets_seen.append(w)
            for child in getattr(w, "children", ()) or ():
                if hasattr(child, "_model_name"):
                    walk(child)

        walk(box)
        assert any(isinstance(w, v.NavigationDrawer) for w in widgets_seen)
        assert any(isinstance(w, v.AppBar) for w in widgets_seen)
    finally:
        rc.close()
