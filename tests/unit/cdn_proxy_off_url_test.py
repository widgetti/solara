import solara
import solara.components.echarts as echarts_mod
import solara.components.markdown as markdown_mod
import solara.components.markdown_editor as markdown_editor_mod
import solara.components.sql_code as sql_code_mod
import solara.server.app as appmod
import solara.server.cdn_helper as cdn_helper
import solara.server.kernel_context as kernel_context
import solara.server.server as server
import solara.settings
import solara.widgets.widgets as widgets_mod


def test_proxy_off_has_no_double_slash_in_rendered_html(monkeypatch, tmp_path):
    monkeypatch.setattr(solara.settings.assets, "proxy", False)
    monkeypatch.setattr(solara.settings.assets, "cdn", "https://cdn.jsdelivr.net/npm/")

    # a file app: the unit test environment has no jupyter_server, so no app from solara.server.jupyter
    app_file = tmp_path / "app.py"
    app_file.write_text("import solara\n@solara.component\ndef Page():\n    solara.Text('hello')\n")
    prev_ctx = kernel_context.get_current_context()
    prev_apps = dict(appmod.apps)
    kernel_context.set_current_context(None)
    app_script = appmod.AppScript(str(app_file))
    appmod.apps["__default__"] = app_script
    try:
        html = server.read_root("/")
        assert html is not None
        assert "https://cdn.jsdelivr.net/npm/" in html
        assert "https://cdn.jsdelivr.net/npm//" not in html
    finally:
        app_script.close()
        appmod.apps.clear()
        appmod.apps.update(prev_apps)
        kernel_context.set_current_context(prev_ctx)


def test_proxy_off_widgets_strip_trailing_slash(monkeypatch):
    monkeypatch.setattr(solara.settings.assets, "proxy", False)
    monkeypatch.setattr(solara.settings.assets, "cdn", "https://cdn.jsdelivr.net/npm/")

    assert echarts_mod.EchartsWidget().cdn == "https://cdn.jsdelivr.net/npm"
    assert markdown_editor_mod.MarkdownEditorWidget().cdn == "https://cdn.jsdelivr.net/npm"
    assert sql_code_mod.SqlCodeWidget().cdn == "https://cdn.jsdelivr.net/npm"
    assert widgets_mod.VegaLite().cdn == "https://cdn.jsdelivr.net/npm"
    assert widgets_mod.GridLayout().cdn == "https://cdn.jsdelivr.net/npm"
    assert "'https://cdn.jsdelivr.net/npm'" in markdown_mod._markdown_template("<p>hi</p>")
    assert "'https://cdn.jsdelivr.net/npm/'" not in markdown_mod._markdown_template("<p>hi</p>")


def test_get_cdn_url_handles_with_and_without_trailing_slash(monkeypatch):
    monkeypatch.setattr(solara.settings.assets, "cdn", "https://cdn.jsdelivr.net/npm/")
    assert cdn_helper.get_cdn_url("requirejs@2.3.6/require.js") == "https://cdn.jsdelivr.net/npm/requirejs@2.3.6/require.js"

    monkeypatch.setattr(solara.settings.assets, "cdn", "https://cdn.jsdelivr.net/npm")
    assert cdn_helper.get_cdn_url("requirejs@2.3.6/require.js") == "https://cdn.jsdelivr.net/npm/requirejs@2.3.6/require.js"
