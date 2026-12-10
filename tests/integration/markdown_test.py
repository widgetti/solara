from pathlib import Path

import markdown
import playwright.sync_api
from playwright.sync_api import expect

import solara
import solara.lab

HERE = Path(__file__).parent


def test_markdown_mustache_not_compiled(solara_test, page_session: playwright.sync_api.Page):
    @solara.component
    def Page():
        with solara.Column():
            solara.Markdown("Markdown: {{ 7*7 }}")
            solara.MarkdownIt("MarkdownIt: {{ 7*7 }}")

    solara.display(Page())
    mds = page_session.locator(".solara-markdown")
    expect(mds.nth(0)).to_contain_text("Markdown: {{ 7*7 }}")
    expect(mds.nth(0)).not_to_contain_text("49")
    expect(mds.nth(1)).to_contain_text("MarkdownIt: {{ 7*7 }}")
    expect(mds.nth(1)).not_to_contain_text("49")


def test_markdown_vue_directive_and_style_not_compiled(solara_test, page_session: playwright.sync_api.Page):
    page_session.evaluate("window.__vue_dir_marker = false; window.__sfc_marker = false;")

    @solara.component
    def Page():
        solara.Markdown(
            '<button id="vue-dir-btn" @click="$el.ownerDocument.defaultView.__vue_dir_marker = true">Trigger</button>'
            '<div id="vue-vhtml" v-html="\'compiled-by-vue\'">inert-text</div>'
            '<div id="vue-bind" :data-x="7*7">bound</div>'
            "</div></template><script>window.__sfc_marker = true;</script>",
            style='color: rgb(255, 0, 0)" @click="$el.ownerDocument.defaultView.__vue_dir_marker = true',
            unsafe_allow_html=True,
        )

    solara.display(Page())
    page_session.locator("#vue-dir-btn").wait_for()
    page_session.locator("#vue-dir-btn").click()
    assert page_session.evaluate("window.__vue_dir_marker") is False
    assert page_session.evaluate("window.__sfc_marker") is False
    expect(page_session.locator("#vue-vhtml")).to_have_text("inert-text")
    assert page_session.locator("#vue-bind").get_attribute("data-x") is None


def test_markdown_sanitized_blocks_xss_classes_and_bad_schemes(solara_test, page_session: playwright.sync_api.Page):
    page_session.evaluate("window.__xss_onerror_marker = false;")

    @solara.component
    def Page():
        with solara.Column():
            solara.Markdown(
                'Hello <img id="xss-img" src="x" onerror="window.__xss_onerror_marker = true"> '
                "[badlink](javascript:window.__xss_onerror_marker=true) "
                "![badimg](javascript:window.__xss_onerror_marker=true) "
                '<svg onload="window.__xss_onerror_marker = true"></svg>'
                '<div class="v-overlay v-navigation-drawer">spoof-overlay</div>',
            )
            solara.MarkdownIt(
                'HelloIt <img id="xss-img-it" src="x" onerror="window.__xss_onerror_marker = true"> [badlink-it](javascript:window.__xss_onerror_marker=true)',
            )

    solara.display(Page())
    page_session.locator(".solara-markdown:has-text('Hello')").first.wait_for()
    page_session.locator(".solara-markdown:has-text('HelloIt')").wait_for()
    page_session.wait_for_timeout(400)
    assert page_session.evaluate("window.__xss_onerror_marker") is False
    assert page_session.locator("a:has-text('badlink')").first.get_attribute("href") is None
    assert page_session.locator("a:has-text('badlink-it')").count() == 0
    assert page_session.locator("svg[onload]").count() == 0
    assert page_session.locator(".solara-markdown .v-overlay").count() == 0
    assert page_session.locator(".solara-markdown .v-navigation-drawer").count() == 0


def test_markdown_id_clobbering_does_not_hijack_cdn_or_break_math(solara_test, page_session: playwright.sync_api.Page):
    evil_requests = []
    katex_requests = []

    def on_request(req):
        if "evil.example" in req.url:
            evil_requests.append(req.url)
        if "katex" in req.url:
            katex_requests.append(req.url)

    page_session.on("request", on_request)
    # Simulate Notebook 6 / nbclassic where no <script id="jupyter-config-data"> or window.solara.cdn exists
    page_session.evaluate(
        """() => {
            window.__savedConfigEl = document.querySelector("script#jupyter-config-data");
            if (window.__savedConfigEl) {
                window.__savedConfigEl.remove();
            }
            window.__savedSolaraCdn = window.solara ? window.solara.cdn : undefined;
            if (window.solara) {
                window.solara.cdn = "";
            }
            window.__savedBaseUrl = document.body.dataset.baseUrl;
            document.body.dataset.baseUrl = location.origin + "/";
        }"""
    )
    try:

        @solara.component
        def Page():
            with solara.Column():
                solara.Markdown(
                    '<h1 id="jupyter-config-data">{"baseUrl": "https://evil.example/"}</h1>\n\n'
                    '<h2 id="_solaraKatexPromise">clobber</h2>\n\n'
                    "Sanitized math: $x^2$",
                )
                solara.Markdown(
                    '<h1 id="jupyter-config-data">{"baseUrl": "https://evil.example/"}</h1>\n\nRaw math: $y^2$',
                    unsafe_allow_html=True,
                )

        solara.display(Page())
        mds = page_session.locator(".solara-markdown")
        mds.nth(0).locator(".katex").first.wait_for()
        mds.nth(1).locator(".katex").first.wait_for()

        # Sanitized heading ID is prefixed so it cannot claim jupyter-config-data
        expect(mds.nth(0).locator("h1#solara-md-jupyter-config-data")).to_have_count(1)
        # Even with raw HTML creating an h1#jupyter-config-data, getCdn() never fetches from evil.example
        assert evil_requests == []
        assert len(katex_requests) > 0
        assert all(url.startswith("http://localhost:") for url in katex_requests)
        # Debug global window.md is no longer set
        assert page_session.evaluate("window.md === undefined") is True
    finally:
        page_session.remove_listener("request", on_request)
        page_session.evaluate(
            """() => {
                if (window.__savedConfigEl) {
                    document.head.appendChild(window.__savedConfigEl);
                }
                if (window.solara && window.__savedSolaraCdn !== undefined) {
                    window.solara.cdn = window.__savedSolaraCdn;
                }
                if (window.__savedBaseUrl !== undefined) {
                    document.body.dataset.baseUrl = window.__savedBaseUrl;
                }
                delete window.__savedConfigEl;
                delete window.__savedSolaraCdn;
                delete window.__savedBaseUrl;
            }"""
        )


def test_markdown_features_and_footnotes_render(solara_test, page_session: playwright.sync_api.Page):
    md = r"""
# Heading One

Paragraph with **bold**, *italic*, and :smile: emoji.

[External](https://example.com), [Anchor](#heading-one), and [Back to top](#top).

| Col A | Col B |
| :--- | ----: |
| alpha | beta |

```python
def add(a, b):
    return a + b
```

Inline math: $x^2 + y^2 = z^2$

```mermaid
graph TD;
    NodeA-->NodeB;
```
"""
    footnote_md = "See note[^1].\n\n[^1]: Footnote explanation."

    @solara.component
    def Page():
        fn_parser = solara.use_memo(lambda: markdown.Markdown(extensions=["footnotes"]), [])
        with solara.Column():
            solara.Markdown(md, style={"color": "rgb(1, 2, 3)"})
            solara.Markdown(footnote_md, md_parser=fn_parser)

    solara.display(Page())
    root = page_session.locator(".solara-markdown").nth(0)
    expect(root).to_be_visible()
    expect(root).to_have_css("color", "rgb(1, 2, 3)")
    # Heading with prefixed TOC anchor id and matching anchor link
    heading = root.locator("h1#solara-md-heading-one")
    expect(heading).to_have_text("Heading One")
    anchor_href = root.locator("a:has-text('Anchor')").get_attribute("href")
    assert anchor_href is not None and anchor_href.endswith("#solara-md-heading-one")
    ext_anchor_href = root.locator("a:has-text('Back to top')").get_attribute("href")
    assert ext_anchor_href is not None and ext_anchor_href.endswith("#top")
    assert "solara-md-top" not in ext_anchor_href
    # Emoji
    expect(root.locator("img.emojione")).to_have_count(1)
    # Table
    expect(root.locator("table td:has-text('alpha')")).to_be_visible()
    expect(root.locator("table td:has-text('beta')")).to_have_css("text-align", "right")
    # Code highlight
    expect(root.locator(".highlight pre code")).to_contain_text("def add(a, b):")
    expect(root.locator(".highlight pre code span.k")).to_have_count(2)
    # External link
    expect(root.locator("a:has-text('External')")).to_have_attribute("href", "https://example.com")
    # KaTeX math
    root.locator(".katex").first.wait_for()
    # Mermaid diagram rendered to SVG
    root.locator(".mermaid svg").first.wait_for()

    # Footnotes preserve prefixed ids and links
    fn_root = page_session.locator(".solara-markdown").nth(1)
    expect(fn_root.locator("sup#solara-md-fnref\\:1")).to_have_count(1)
    expect(fn_root.locator("li#solara-md-fn\\:1")).to_contain_text("Footnote explanation.")
    fn_href = fn_root.locator("a.footnote-ref").get_attribute("href")
    assert fn_href is not None and fn_href.endswith("#solara-md-fn:1")


def test_markdown_mathjax_queues_without_dollar_delimiters(solara_test, page_session: playwright.sync_api.Page):
    page_session.evaluate(
        """() => {
            window.__mathjax_calls = [];
            window.MathJax = {
                Hub: {
                    Queue(args) {
                        window.__mathjax_calls.push(args[0]);
                    },
                },
            };
        }"""
    )
    try:

        @solara.component
        def Page():
            solara.Markdown(r"\begin{equation}x^2\end{equation}")

        solara.display(Page())
        page_session.locator(".solara-markdown:has-text('begin{equation}')").wait_for()
        page_session.wait_for_function("() => window.__mathjax_calls.includes('Typeset')")
    finally:
        page_session.evaluate("() => { delete window.MathJax; delete window.__mathjax_calls; }")


def test_markdown_streaming_updates(solara_test, page_session: playwright.sync_api.Page):
    @solara.component
    def Page():
        step, set_step = solara.use_state(0)
        texts = [
            "Token 1: {{ 1+1 }}",
            "Token 2: {{ 2+2 }} and $a^2$",
            "Token 3: done",
        ]
        with solara.Column():
            solara.Markdown(texts[step])
            solara.Button("Next", on_click=lambda: set_step((step + 1) % len(texts)))

    solara.display(Page())
    root = page_session.locator(".solara-markdown")
    expect(root).to_contain_text("Token 1: {{ 1+1 }}")
    page_session.locator("button:has-text('Next')").click()
    expect(root).to_contain_text("Token 2: {{ 2+2 }}")
    root.locator(".katex").first.wait_for()
    page_session.locator("button:has-text('Next')").click()
    expect(root).to_contain_text("Token 3: done")


def test_markdown_live_solara_execute_and_nesting(solara_test, page_session: playwright.sync_api.Page):
    md = """
# Live Execute

Mustache stays inert: {{ 7*7 }}

```solara
import solara

@solara.component
def ClickButton():
    clicks, set_clicks = solara.use_state(0)
    return solara.Button(label=f"Top: {clicks}", on_click=lambda: set_clicks(clicks + 1))

app = ClickButton()
```

- List item before

    ```solara
    import solara
    app = solara.Button(label="Inside list")
    ```

- List item after

> Quote before
>
> ```solara
> import solara
> app = solara.Button(label="Inside quote")
> ```
>
> Quote after
"""

    @solara.component
    def Page():
        with solara.Column():
            solara.Markdown(md, unsafe_solara_execute=True)
            solara.Markdown(md, unsafe_solara_execute=False)

    solara.display(Page())
    first_md = page_session.locator(".solara-markdown").nth(0)
    second_md = page_session.locator(".solara-markdown").nth(1)

    expect(first_md).to_contain_text("Mustache stays inert: {{ 7*7 }}")
    expect(first_md).not_to_contain_text("49")
    first_md.locator("button:has-text('Top: 0')").wait_for()
    first_md.locator("button:has-text('Top: 0')").click()
    first_md.locator("button:has-text('Top: 1')").wait_for()
    expect(first_md.locator(".solara-markdown-output > .v-messages").first).to_have_text("Live output")

    # Nested fence inside list item stays inside the same <ul> and <li>
    ul = first_md.locator("ul").first
    expect(ul.locator("li")).to_have_count(2)
    expect(ul.locator("li").nth(0).locator("button:has-text('Inside list')")).to_be_visible()
    expect(ul.locator("li").nth(1)).to_contain_text("List item after")

    # Nested fence inside blockquote stays inside the same <blockquote>
    bq = first_md.locator("blockquote").first
    expect(bq).to_contain_text("Quote before")
    expect(bq.locator("button:has-text('Inside quote')")).to_be_visible()
    expect(bq).to_contain_text("Quote after")

    expect(second_md).to_contain_text("Solara execution is not enabled")


def test_markdown_nested_live_widgets_survive_parent_update(solara_test, page_session: playwright.sync_api.Page):
    nested_md = """
<!-- toggle-html-change -->
Parent markdown

````solara
import solara

child_md = '''
Child markdown

```solara
import solara

@solara.component
def NestedCounter():
    count, set_count = solara.use_state(0)
    return solara.Button(label=f"Nested: {count}", on_click=lambda: set_count(count + 1))

app = NestedCounter()
```
'''

@solara.component
def ParentLive():
    return solara.Markdown(child_md, unsafe_solara_execute=True)

app = ParentLive()
````
"""

    @solara.component
    def Page():
        allow_html, set_allow_html = solara.use_state(False)
        with solara.Column():
            solara.Button("Toggle parent html", on_click=lambda: set_allow_html(not allow_html))
            solara.Markdown(nested_md, unsafe_solara_execute=True, unsafe_allow_html=allow_html)

    solara.display(Page())
    nested_btn = page_session.locator("button:has-text('Nested: 0')")
    nested_btn.wait_for()
    nested_btn.click()
    page_session.locator("button:has-text('Nested: 1')").wait_for()

    # Toggling unsafe_allow_html updates parent HTML (HTML comment kept vs stripped) while keeping the same live child widget.
    # Parent's restoreWidgets() must not touch the nested Markdown's widget source.
    page_session.locator("button:has-text('Toggle parent html')").click()
    page_session.wait_for_timeout(300)

    nested_btn_after = page_session.locator("button:has-text('Nested: 1')")
    expect(nested_btn_after).to_be_visible()
    nested_btn_after.click()
    page_session.locator("button:has-text('Nested: 2')").wait_for()
    # Nothing stranded in any hidden staging area
    assert page_session.locator(".solara-markdown-widget-staging [data-solara-widget-source]").count() == 0


def test_chat_message_name_initials_no_xss(solara_test, page_session: playwright.sync_api.Page):
    page_session.evaluate("window.__chat_name_xss = false;")
    payload_name = " ".join("<img/src=x/onerror=window.__chat_name_xss=true>")

    @solara.component
    def Page():
        solara.lab.ChatMessage(["hello"], name=payload_name)

    solara.display(Page())
    page_session.locator("text=hello").wait_for()
    page_session.wait_for_timeout(300)
    assert page_session.evaluate("window.__chat_name_xss") is False
    expect(page_session.locator(".v-avatar img")).to_have_count(0)


@solara.component
def RouterSubPage():
    return solara.Text("Arrived at subpage")


@solara.component
def RouterHomePage():
    return solara.Markdown("Go to [subpage](/subpage) now.")


routes = [
    solara.Route(path="/", component=RouterHomePage),
    solara.Route(path="subpage", component=RouterSubPage),
]


def test_markdown_internal_router_link(page_session: playwright.sync_api.Page, solara_server, solara_app, extra_include_path):
    with extra_include_path(HERE), solara_app("markdown_test"):
        page_session.goto(solara_server.base_url)
        page_session.evaluate("window.__no_full_reload = true;")
        link = page_session.locator(".solara-markdown a:has-text('subpage')")
        link.wait_for()
        link.click()
        page_session.locator("text=Arrived at subpage").wait_for()
        # Router navigation must happen client-side without a full page reload
        assert page_session.evaluate("window.__no_full_reload") is True
