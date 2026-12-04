import re
from pathlib import Path

import pytest

import solara.server.app
from solara.server import server
from solara.server.app import AppScript


def _render_root(tmp_path: Path, monkeypatch, **kwargs) -> str:
    app_file = tmp_path / "app.py"
    app_file.write_text("import solara\n\n\n@solara.component\ndef Page():\n    solara.Text('hi')\n")
    app_script = AppScript(str(app_file))
    monkeypatch.setitem(solara.server.app.apps, "__default__", app_script)
    try:
        html = server.read_root("/", **kwargs)
    finally:
        app_script.close()
    assert html is not None
    return html


def test_html_preloads_vue_and_vuetify_nodeps_with_matching_hashes(no_kernel_context, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        server,
        "get_nbextensions",
        lambda: (
            ["jupyter-vue/extension", "jupyter-vuetify/extension", "other/extension"],
            {
                "jupyter-vue/extension": "aaa111",
                "jupyter-vuetify/extension": "bbb222",
                "other/extension": "ccc333",
            },
        ),
    )
    html = _render_root(tmp_path, monkeypatch)
    head = html.split("</head>", 1)[0]

    vue_tag = '<link rel="preload" as="script" href="/jupyter/nbextensions/jupyter-vue/nodeps.js?aaa111" />'
    vuetify_tag = '<link rel="preload" as="script" href="/jupyter/nbextensions/jupyter-vuetify/nodeps.js?bbb222" />'
    assert vue_tag in head
    assert vuetify_tag in head
    # Must not carry crossorigin, since RequireJS loads <script> without crossorigin
    assert "crossorigin" not in vue_tag
    assert "other/nodeps.js" not in head


def test_html_nodeps_preload_normalizes_trailing_slash_on_jupyter_root_path(no_kernel_context, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        server,
        "get_nbextensions",
        lambda: (
            ["jupyter-vue/extension", "jupyter-vuetify/extension"],
            {"jupyter-vue/extension": "aaa111", "jupyter-vuetify/extension": "bbb222"},
        ),
    )
    html = _render_root(tmp_path, monkeypatch, jupyter_root_path="/sub/jupyter/")
    head = html.split("</head>", 1)[0]

    assert 'href="/sub/jupyter/nbextensions/jupyter-vue/nodeps.js?aaa111"' in head
    assert 'href="/sub/jupyter/nbextensions/jupyter-vuetify/nodeps.js?bbb222"' in head
    assert "//nbextensions/" not in head


def test_html_omits_nodeps_preload_when_nbextensions_disabled(no_kernel_context, tmp_path: Path, monkeypatch):
    html = _render_root(tmp_path, monkeypatch, use_nbextensions=False)
    head = html.split("</head>", 1)[0]

    assert "jupyter-vue/nodeps.js" not in head
    assert "jupyter-vuetify/nodeps.js" not in head


def test_html_fetches_theme_css_before_vuetify_bundle(no_kernel_context, tmp_path: Path, monkeypatch):
    html = _render_root(tmp_path, monkeypatch)

    theme_fetch_idx = html.index("changeThemeCSS(inDarkMode()")
    vuetify_bundle_match = re.search(r"<script src=\"[^\"]*solara-vuetify-app\d+", html)
    assert vuetify_bundle_match is not None
    assert theme_fetch_idx < vuetify_bundle_match.start()


@pytest.mark.parametrize("is_vue3", [False, True])
def test_html_fonts_css_has_low_fetchpriority(no_kernel_context, tmp_path: Path, monkeypatch, is_vue3: bool):
    monkeypatch.setattr(server, "vue3", is_vue3)
    html = _render_root(tmp_path, monkeypatch)

    fonts_match = re.search(r"<link[^>]+fonts\.css[^>]*>", html)
    assert fonts_match is not None
    assert 'fetchpriority="low"' in fonts_match.group(0)
