import re
import unittest.mock
import urllib.parse
from pathlib import Path

import markdown
import pytest

import solara
import solara.autorouting
import solara.components.markdown
import solara.lab
import solara.widgets


def _walk_widgets(widget):
    yield widget
    for child in getattr(widget, "children", ()) or ():
        if hasattr(child, "_model_id"):
            yield from _walk_widgets(child)


def test_sanitize_html_strips_xss_bad_schemes_and_disallowed_classes():
    raw = (
        '<h1 id="intro">Intro</h1>'
        '<h2 id="jupyter-config-data">{"baseUrl": "https://evil.example/"}</h2>'
        '<p><a href="https://example.com" title="ok" target="_blank">ok</a>'
        '<a href="/internal">local</a>'
        '<a href="./rel">rel</a>'
        '<a href="#intro">hash</a>'
        '<a href="#top">top</a>'
        '<a href="#controls">controls</a>'
        '<a href="mailto:test@example.com">mail</a>'
        '<a href="javascript:alert(1)">js</a>'
        '<a href="JAVASCRIPT:alert(1)">JS</a>'
        '<a href="&#106;avascript:alert(1)">ent</a>'
        '<a href="data:text/html,<script>alert(1)</script>">data</a>'
        '<a href="vbscript:msgbox(1)">vbs</a>'
        '<a href="https://example.com" target="otherframe">frame</a></p>'
        '<img src="https://example.com/a.png" alt="ok" onerror="alert(1)">'
        '<img src="javascript:alert(1)" alt="bad">'
        "<script>alert(1)</script>"
        "<svg onload=alert(1)></svg>"
        '<iframe src="https://evil.com"></iframe>'
        '<table><tr><th style="text-align: center;">H</th><td style="background: red;">D</td></tr></table>'
        '<div class="v-overlay v-navigation-drawer">fake</div>'
        '<div class="highlight v-overlay"><pre><code class="language-python"><span class="k v-btn">def</span></code></pre></div>'
        '<div class="mermaid">graph TD; A--&gt;B;</div>'
    )
    cleaned = solara.components.markdown._sanitize_html(raw)
    assert 'id="solara-md-intro"' in cleaned
    assert 'id="solara-md-jupyter-config-data"' in cleaned
    assert 'id="jupyter-config-data"' not in cleaned
    assert 'href="#solara-md-intro"' in cleaned
    assert 'href="#top"' in cleaned
    assert 'href="#controls"' in cleaned
    assert "solara-md-top" not in cleaned
    assert "solara-md-controls" not in cleaned
    assert 'href="https://example.com"' in cleaned
    assert 'target="_blank"' in cleaned
    assert 'target="otherframe"' not in cleaned
    assert 'href="/internal"' in cleaned
    assert 'href="./rel"' in cleaned
    assert 'href="mailto:test@example.com"' in cleaned
    assert "javascript:" not in cleaned.lower()
    assert "vbscript:" not in cleaned.lower()
    assert "data:text/html" not in cleaned.lower()
    assert "onerror" not in cleaned.lower()
    assert "<script" not in cleaned.lower()
    assert "<svg" not in cleaned.lower()
    assert "<iframe" not in cleaned.lower()
    assert 'style="text-align: center;"' in cleaned
    assert "background" not in cleaned
    assert "v-overlay" not in cleaned
    assert "v-navigation-drawer" not in cleaned
    assert "v-btn" not in cleaned
    assert 'class="mermaid"' in cleaned
    assert 'class="highlight"' in cleaned
    assert 'class="language-python"' in cleaned
    assert 'class="k"' in cleaned


def test_sanitize_html_fails_closed_without_nh3():
    with unittest.mock.patch.object(solara.components.markdown, "has_nh3", False), pytest.raises(ModuleNotFoundError, match="nh3"):
        solara.components.markdown._sanitize_html("<p>hello</p>")


def test_markdown_widget_does_not_embed_content_in_template():
    @solara.component
    def Test():
        return solara.Markdown("{{ 7*7 }}", style='color: red" @click="1')

    widget, rc = solara.render_fixed(Test(), handle_error=False)
    try:
        assert isinstance(widget, solara.components.markdown.MarkdownWidget)
        assert "{{ 7*7 }}" in widget.html
        assert widget.style == 'color: red" @click="1'
        assert widget.widgets == []
    finally:
        rc.close()


def test_markdown_spoofed_jupyter_widget_not_promoted_to_widget():
    spoof = (
        '<div class="solara-markdown-output v-card v-sheet elevation-7">'
        '<jupyter-widget widget="IPY_MODEL_deadbeef">loading widget...</jupyter-widget>'
        '<div class="v-messages">Live output</div></div>'
    )

    @solara.component
    def Test():
        return solara.Markdown(spoof, unsafe_solara_execute=True, unsafe_allow_html=True)

    widget, rc = solara.render_fixed(Test(), handle_error=False)
    try:
        assert isinstance(widget, solara.components.markdown.MarkdownWidget)
        assert widget.widgets == []
        assert "IPY_MODEL_deadbeef" in widget.html
    finally:
        rc.close()


def test_markdown_sanitizes_by_default_and_opt_in_allows_raw_html():
    payload = 'Hello <img src="x" onerror="pwn()"> [bad](javascript:alert(1)) <video controls></video>'

    @solara.component
    def DefaultMd():
        return solara.Markdown(payload)

    @solara.component
    def RawMd():
        return solara.Markdown(payload, unsafe_allow_html=True)

    w_default, rc1 = solara.render_fixed(DefaultMd(), handle_error=False)
    try:
        assert "onerror" not in w_default.html
        assert "javascript:" not in w_default.html
        assert "<video" not in w_default.html
    finally:
        rc1.close()

    w_raw, rc2 = solara.render_fixed(RawMd(), handle_error=False)
    try:
        assert "<video controls></video>" in w_raw.html
    finally:
        rc2.close()


def test_markdown_it_sanitizes_same_as_markdown():
    @solara.component
    def Test():
        return solara.MarkdownIt('Hello<br><img src="x" onerror="pwn()"> <a href="javascript:alert(1)">rawbad</a> [bad](javascript:alert(1)) {{ 7*7 }}')

    widget, rc = solara.render_fixed(Test(), handle_error=False)
    try:
        assert isinstance(widget, solara.components.markdown.MarkdownWidget)
        assert "{{ 7*7 }}" in widget.html
        assert "<br>" in widget.html
        assert "onerror" not in widget.html
        assert 'href="javascript:' not in widget.html
        assert "<a " in widget.html
    finally:
        rc.close()


def test_markdown_footnotes_keep_prefixed_ids_and_links():
    md_text = "Text with footnote[^1].\n\n[^1]: Footnote body."

    @solara.component
    def Test():
        parser = solara.use_memo(lambda: markdown.Markdown(extensions=["footnotes"]), [])
        return solara.Markdown(md_text, md_parser=parser)

    widget, rc = solara.render_fixed(Test(), handle_error=False)
    try:
        assert isinstance(widget, solara.components.markdown.MarkdownWidget)
        assert 'id="solara-md-fnref:1"' in widget.html
        assert 'href="#solara-md-fn:1"' in widget.html
        assert 'id="solara-md-fn:1"' in widget.html
        assert 'href="#solara-md-fnref:1"' in widget.html
        assert 'class="footnote"' in widget.html
        assert 'class="footnote-ref"' in widget.html
        assert 'class="footnote-backref"' in widget.html
    finally:
        rc.close()


def test_autorouting_md_routes_allow_html_and_respect_custom_component(tmp_path: Path):
    md_file = tmp_path / "01-page.md"
    md_file.write_text("# Doc\n\n<video controls></video>\n", encoding="utf-8")

    routes_default = solara.autorouting.generate_routes_directory(tmp_path)
    assert len(routes_default) == 1

    @solara.component
    def DefaultRouteApp():
        with solara.autorouting.RoutingProvider(routes=routes_default, pathname="/"):
            solara.autorouting.RenderPage()

    box1, rc1 = solara.render_fixed(DefaultRouteApp(), handle_error=False)
    try:
        md_widgets = [w for w in _walk_widgets(box1) if isinstance(w, solara.components.markdown.MarkdownWidget)]
        assert len(md_widgets) == 1
        assert "<video controls></video>" in md_widgets[0].html
    finally:
        rc1.close()

    seen = []

    @solara.component
    def CustomMarkdown(content: str, unsafe_solara_execute=True):
        seen.append((content, unsafe_solara_execute))
        return solara.Text("custom-rendered")

    routes_custom = solara.autorouting.generate_routes_directory(tmp_path, markdown_component=CustomMarkdown)

    @solara.component
    def CustomRouteApp():
        with solara.autorouting.RoutingProvider(routes=routes_custom, pathname="/"):
            solara.autorouting.RenderPage()

    box2, rc2 = solara.render_fixed(CustomRouteApp(), handle_error=False)
    try:
        assert len(seen) == 1
        assert "<video controls></video>" in seen[0][0]
        assert seen[0][1] is True
    finally:
        rc2.close()

    pos_only_seen = []

    @solara.component
    def PositionalOnlyMarkdown(content: str, unsafe_allow_html=False, /, *, unsafe_solara_execute=True):
        pos_only_seen.append((content, unsafe_allow_html, unsafe_solara_execute))
        return solara.Text("pos-only-rendered")

    routes_pos_only = solara.autorouting.generate_routes_directory(tmp_path, markdown_component=PositionalOnlyMarkdown)

    @solara.component
    def PositionalOnlyRouteApp():
        with solara.autorouting.RoutingProvider(routes=routes_pos_only, pathname="/"):
            solara.autorouting.RenderPage()

    box3, rc3 = solara.render_fixed(PositionalOnlyRouteApp(), handle_error=False)
    try:
        assert len(pos_only_seen) == 1
        assert pos_only_seen[0][1] is False
        assert pos_only_seen[0][2] is True
    finally:
        rc3.close()


def test_markdown_live_widget_in_unclosed_attribute_or_comment_dropped():
    # Single-quoted attribute stays open across the double-quoted solara fence
    attr_md = "<p title='x\n```solara\nimport solara\napp = solara.Button(\"Hi\")\n```\n'>"
    comment_md = '<!--\n```solara\nimport solara\napp = solara.Button("Hi")\n```\n-->'

    for payload in (attr_md, comment_md):

        @solara.component
        def Test(text=payload):
            return solara.Markdown(text, unsafe_solara_execute=True)

        widget, rc = solara.render_fixed(Test(), handle_error=False)
        try:
            assert isinstance(widget, solara.components.markdown.MarkdownWidget)
            assert widget.widgets == []
            assert "<div data-solara-widget-slot=" not in widget.html
        finally:
            rc.close()


def test_sanitize_html_percent_encoded_fragments():
    encoded_cafe = urllib.parse.quote("café")
    raw = (
        '<h1 id="café">Café</h1>'
        '<h1 id="intro">Intro</h1>'
        f'<p><a href="#{encoded_cafe}">Jump cafe</a>'
        '<a href="#%69ntro">Jump intro</a>'
        '<a href="#top">External</a>'
        '<a href="#100%">Invalid percent</a></p>'
    )
    cleaned = solara.components.markdown._sanitize_html(raw)
    assert 'id="solara-md-café"' in cleaned
    assert 'id="solara-md-intro"' in cleaned
    hrefs = re.findall(r'href="([^"]+)"', cleaned)
    assert hrefs == [f"#solara-md-{encoded_cafe}", "#solara-md-%69ntro", "#top", "#100%"]
    assert urllib.parse.unquote(hrefs[0][1:]) == "solara-md-café"
    assert urllib.parse.unquote(hrefs[1][1:]) == "solara-md-intro"


def test_chat_message_initials_rendered_as_text():
    payload_name = " ".join("<img/src=x/onerror=pwn()>")

    @solara.component
    def Test():
        return solara.lab.ChatMessage(["hello"], name=payload_name)

    box, rc = solara.render_fixed(Test(), handle_error=False)
    try:
        html_widgets = [w for w in _walk_widgets(box) if isinstance(w, solara.widgets.HTML)]
        for hw in html_widgets:
            assert "<img" not in (hw.unsafe_innerHTML or "")
    finally:
        rc.close()
