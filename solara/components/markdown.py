import contextvars
import html
import logging
import re
import secrets
import textwrap
import traceback
import typing
import urllib.parse
import warnings
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple, Union, cast

import ipyvue
import ipyvuetify as v
import reacton.core
import traitlets

try:
    import pymdownx.emoji
    import pymdownx.highlight
    import pymdownx.superfences

    has_pymdownx = True
except ModuleNotFoundError:
    has_pymdownx = False

try:
    import nh3

    has_nh3 = True
except ModuleNotFoundError:
    has_nh3 = False

import solara
import solara.components.applayout

try:
    import pygments
    import pygments.token

    has_pygments = True
except ModuleNotFoundError:
    has_pygments = False
else:
    from pygments.formatters import HtmlFormatter
    from pygments.lexers import get_lexer_by_name
    from pygments.util import ClassNotFound

if typing.TYPE_CHECKING:
    import markdown

logger = logging.getLogger(__name__)

html_no_execute_enabled = "<div><i>Solara execution is not enabled</i></div>"

# Default for allowing raw HTML in Markdown and MarkdownIt.
# Change this single line to True to allow raw HTML by default.
_DEFAULT_UNSAFE_ALLOW_HTML = False

_active_widget_ids: contextvars.ContextVar[Optional[List[str]]] = contextvars.ContextVar("_active_widget_ids", default=None)

_ID_PREFIX = "solara-md-"
_ALLOWED_TABLE_ALIGN_RE = re.compile(r"^\s*text-align\s*:\s*(left|center|right)\s*;?\s*$", re.IGNORECASE)
_LANGUAGE_CLASS_RE = re.compile(r"^language-[a-zA-Z0-9_+-]+$")
_ALLOWED_URL_SCHEMES = {"http", "https", "mailto"}

_PYGMENTS_SPAN_CLASSES: Set[str] = ({cls for cls in pygments.token.STANDARD_TYPES.values() if cls} if has_pygments else set()) | {"hll", "normal", "linenos"}

_ALLOWED_CLASSES: Dict[str, Set[str]] = {
    "div": {
        "highlight",
        "codehilite",
        "linenodiv",
        "mermaid",
        "footnote",
        "footnotes",
        "note",
        "admonition",
        "tip",
        "warning",
        "danger",
        "info",
        "important",
        "caution",
    },
    "table": {"highlighttable"},
    "td": {"linenos", "code"},
    "span": _PYGMENTS_SPAN_CLASSES,
    "pre": {"highlight"},
    "code": {"highlight"},
    "img": {"emojione"},
    "a": {"footnote-ref", "footnote-backref", "toclink"},
    "p": {"admonition-title"},
    "hr": {"footnotes-sep"},
    "li": {"footnote-item"},
}

_WIDGET_DIV_CLASSES: Set[str] = {"solara-markdown-output", "v-card", "v-sheet", "elevation-7", "v-messages"}

if has_nh3:
    _SANITIZE_ATTRIBUTES: Dict[str, Set[str]] = {tag: set(attrs) for tag, attrs in nh3.ALLOWED_ATTRIBUTES.items()}
    for _id_tag in ("h1", "h2", "h3", "h4", "h5", "h6", "li", "sup", "a"):
        _SANITIZE_ATTRIBUTES.setdefault(_id_tag, set()).add("id")
    for _class_tag in _ALLOWED_CLASSES:
        _SANITIZE_ATTRIBUTES.setdefault(_class_tag, set()).add("class")
    _SANITIZE_ATTRIBUTES.setdefault("a", set()).update({"title", "target"})
    _SANITIZE_ATTRIBUTES.setdefault("img", set()).add("title")
    for _cell in ("th", "td"):
        _SANITIZE_ATTRIBUTES.setdefault(_cell, set()).add("style")
else:
    _SANITIZE_ATTRIBUTES = {}


def _is_allowed_class(element: str, cls: str, allow_widget_classes: bool = False) -> bool:
    if cls in _ALLOWED_CLASSES.get(element, ()):
        return True
    if allow_widget_classes and element == "div" and cls in _WIDGET_DIV_CLASSES:
        return True
    if element in ("code", "pre", "div") and _LANGUAGE_CLASS_RE.match(cls):
        return True
    return False


def _sanitize_html_with_slots(raw_html: str, allowed_widget_slots: Optional[Set[str]] = None) -> Tuple[str, Set[str]]:
    if not has_nh3:
        raise ModuleNotFoundError("nh3 is required to sanitize markdown HTML (unsafe_allow_html=False). Install it with: pip install nh3")

    has_widget_slots = bool(allowed_widget_slots)
    attributes = _SANITIZE_ATTRIBUTES
    if has_widget_slots:
        attributes = {tag: set(attrs) for tag, attrs in _SANITIZE_ATTRIBUTES.items()}
        attributes.setdefault("div", set()).add("data-solara-widget-slot")

    defined_ids: Set[str] = set()
    seen_fragments: Set[str] = set()
    surviving_slots: Set[str] = set()

    def first_pass_filter(element: str, attribute: str, value: str) -> Optional[str]:
        if attribute == "style":
            if element in ("th", "td") and _ALLOWED_TABLE_ALIGN_RE.match(value):
                return value
            return None
        if attribute == "target":
            if element == "a" and value == "_blank":
                return "_blank"
            return None
        if attribute == "class":
            allowed = [cls for cls in value.split() if _is_allowed_class(element, cls, allow_widget_classes=has_widget_slots)]
            return " ".join(allowed) if allowed else None
        if attribute == "data-solara-widget-slot":
            if element == "div" and allowed_widget_slots and value in allowed_widget_slots:
                surviving_slots.add(value)
                return value
            return None
        if attribute == "id":
            cleaned_id = value.strip()
            if not cleaned_id:
                return None
            if cleaned_id.startswith(_ID_PREFIX):
                defined_ids.add(cleaned_id[len(_ID_PREFIX) :])
                return cleaned_id
            defined_ids.add(cleaned_id)
            return f"{_ID_PREFIX}{cleaned_id}"
        if element == "a" and attribute == "href" and value.startswith("#"):
            frag = value[1:]
            decoded_frag = urllib.parse.unquote(frag)
            if decoded_frag and not decoded_frag.startswith(_ID_PREFIX):
                seen_fragments.add(decoded_frag)
            return value
        return value

    cleaned = nh3.clean(
        raw_html,
        tags=nh3.ALLOWED_TAGS,
        attributes=attributes,
        url_schemes=_ALLOWED_URL_SCHEMES,
        attribute_filter=first_pass_filter,
    )

    # Rewrite #fragment links only when the target id is defined in this markdown content.
    # External fragments such as #top or #controls stay unchanged.
    to_rewrite = defined_ids & seen_fragments
    if to_rewrite:

        def rewrite_fragment_filter(element: str, attribute: str, value: str) -> Optional[str]:
            if element == "a" and attribute == "href" and value.startswith("#"):
                frag = value[1:]
                if urllib.parse.unquote(frag) in to_rewrite:
                    return f"#{_ID_PREFIX}{frag}"
            return value

        cleaned = nh3.clean(
            cleaned,
            tags=nh3.ALLOWED_TAGS,
            attributes=attributes,
            url_schemes=_ALLOWED_URL_SCHEMES,
            attribute_filter=rewrite_fragment_filter,
        )

    return cleaned, surviving_slots


def _sanitize_html(raw_html: str) -> str:
    cleaned, _ = _sanitize_html_with_slots(raw_html)
    return cleaned


def _widget_marker(widget_id: str) -> str:
    return (
        '<div class="solara-markdown-output v-card v-sheet elevation-7">'
        f'<jupyter-widget widget="IPY_MODEL_{widget_id}">loading widget...</jupyter-widget>'
        '<div class="v-messages">Live output</div></div>'
    )


def _widget_slot_html(slot_id: str) -> str:
    return (
        '<div class="solara-markdown-output v-card v-sheet elevation-7">'
        f'<div data-solara-widget-slot="{slot_id}">loading widget...</div>'
        '<div class="v-messages">Live output</div></div>'
    )


def _prepare_html_and_widgets(raw_html: str, created_widget_ids: Sequence[str], unsafe_allow_html: bool) -> Tuple[str, List[Dict[str, str]]]:
    if not created_widget_ids:
        html_out = raw_html if unsafe_allow_html else _sanitize_html(raw_html)
        return html_out, []

    nonce = secrets.token_hex(16)
    widgets: List[Dict[str, str]] = []
    allowed_slots: Set[str] = set()
    html_with_slots = raw_html

    for idx, wid in enumerate(created_widget_ids):
        marker = _widget_marker(wid)
        if marker not in html_with_slots:
            continue
        slot_id = f"{nonce}-{idx}"
        html_with_slots = html_with_slots.replace(marker, _widget_slot_html(slot_id), 1)
        allowed_slots.add(slot_id)
        widgets.append({"slot_id": slot_id, "widget": f"IPY_MODEL_{wid}"})

    if unsafe_allow_html:
        return html_with_slots, widgets

    # Send slot elements through nh3 so slots only survive when they are real element content
    # (not inside an unclosed attribute or HTML comment).
    cleaned_html, surviving_slots = _sanitize_html_with_slots(html_with_slots, allowed_widget_slots=allowed_slots)
    active_widgets = [w for w in widgets if w["slot_id"] in surviving_slots]
    return cleaned_html, active_widgets


class MarkdownWidget(ipyvue.VueTemplate):
    template_file = (__file__, "markdown.vue")
    html = traitlets.Unicode("").tag(sync=True)
    widgets = traitlets.List(default_value=cast(List[Dict[str, str]], [])).tag(sync=True)
    style = traitlets.Unicode("").tag(sync=True)
    cdn = traitlets.Unicode(None, allow_none=True).tag(sync=True)

    @traitlets.default("cdn")
    def _cdn(self):
        import solara.settings

        if not solara.settings.assets.proxy:
            return solara.settings.assets.cdn.rstrip("/")
        return None


@solara.component
def ExceptionGuard(children=[]):
    exception, clear_exception = solara.use_exception()
    if exception:
        # the class lets the SSG detect the error, the traceback below is collapsed and may not be in the DOM
        solara.Error(f"Oops, an error occurred: {str(exception)}", classes=["solara-markdown-error"])
        with solara.Details("Exception details"):
            error = "".join(traceback.format_exception(None, exception, exception.__traceback__))
            solara.Preformatted(error)
    else:
        if len(children) == 1:
            return children[0]
        else:
            solara.Column(children=children)


def _run_solara(code, cleanups):
    ast = compile(code, "markdown", "exec")
    local_scope: Dict[Any, Any] = {}
    exec(ast, local_scope)
    app = None
    if "app" in local_scope:
        app = local_scope["app"]
    elif "Page" in local_scope:
        Page = local_scope["Page"]
        app = solara.components.applayout._AppLayoutEmbed(children=[ExceptionGuard(children=[Page()])])
    else:
        raise NameError("No Page or app defined")
    box = v.Html(tag="div")

    rc: reacton.core.RenderContext

    def cleanup():
        rc.close()

    cleanups.append(cleanup)
    box, rc = solara.render(cast(solara.Element, app), container=box)  # type: ignore
    widget_id = box._model_id
    active = _active_widget_ids.get()
    if active is not None:
        active.append(widget_id)
    return _widget_marker(widget_id)


def _highlight(src, language, class_name=None, options=None, md=None, unsafe_solara_execute=False, cleanups=None, **kwargs):
    """Highlight a block of code"""
    if not has_pygments:
        warnings.warn("Pygments is not installed, code highlighting will not work, use pip install pygments to install it.")
        src_safe = html.escape(src)
        return f"<pre><code>{src_safe}</code></pre>"

    run_src_with_solara = False
    if language == "solara":
        run_src_with_solara = True
        language = "python"

    try:
        lexer = get_lexer_by_name(language or "text")
    except ClassNotFound:
        src_safe = html.escape(src)
        return f"<pre><code>{src_safe}</code></pre>"
    formatter = HtmlFormatter()
    src_html = pygments.highlight(src, lexer, formatter)

    if run_src_with_solara:
        if unsafe_solara_execute:
            html_widget = _run_solara(src, cleanups)
            return src_html + html_widget
        else:
            return src_html + html_no_execute_enabled
    else:
        return src_html


def formatter(unsafe_solara_execute: bool, cleanups: List[Callable[[], None]]):
    def wrapper(*args, **kwargs):
        try:
            kwargs["unsafe_solara_execute"] = unsafe_solara_execute
            kwargs["cleanups"] = cleanups
            return _highlight(*args, **kwargs)
        except Exception as e:
            logger.exception("Error while highlighting code")
            raise e

    return wrapper


@solara.component
def MarkdownIt(
    md_text: str,
    highlight: List[int] = [],
    unsafe_solara_execute: bool = False,
    unsafe_allow_html: bool = _DEFAULT_UNSAFE_ALLOW_HTML,
):
    md_text = textwrap.dedent(md_text)

    from markdown_it import MarkdownIt as MarkdownItMod
    from mdit_py_plugins import container, deflist  # noqa: F401
    from mdit_py_plugins.footnote import footnote_plugin  # noqa: F401
    from mdit_py_plugins.front_matter import front_matter_plugin  # noqa: F401

    cleanups = solara.use_ref(cast(List[Callable[[], None]], []))

    def highlight_code(code, name, attrs):
        return _highlight(code, name, unsafe_solara_execute=unsafe_solara_execute, cleanups=cleanups.current)

    def convert_markdown() -> Tuple[str, Tuple[str, ...]]:
        md = MarkdownItMod(
            "js-default",
            {
                "html": True,
                "typographer": True,
                "highlight": highlight_code,
            },
        )
        md = md.use(container.container_plugin, name="note")
        created_widget_ids: List[str] = []
        token = _active_widget_ids.set(created_widget_ids) if unsafe_solara_execute else None
        try:
            raw_html = md.render(md_text)
        finally:
            if token is not None:
                _active_widget_ids.reset(token)
        return raw_html, tuple(created_widget_ids)

    raw_html, created_widget_ids = solara.use_memo(
        convert_markdown,
        dependencies=[md_text, unsafe_solara_execute, tuple(highlight)],
    )
    html_out, widgets = solara.use_memo(
        lambda: _prepare_html_and_widgets(raw_html, created_widget_ids, unsafe_allow_html),
        dependencies=[raw_html, created_widget_ids, unsafe_allow_html],
    )

    def cleanup_wrapper():
        def cleanup():
            for cleanup in cleanups.current:
                cleanup()

        return cleanup

    solara.use_effect(cleanup_wrapper, [])
    return MarkdownWidget.element(html=html_out, widgets=widgets)


if has_pymdownx:
    _index = pymdownx.emoji.emojione(None, None)


def _no_deep_copy_emojione(options, md):
    return _index


@solara.component
def Markdown(
    md_text: str,
    unsafe_solara_execute: bool = False,
    style: Union[str, Dict, None] = None,
    md_parser: Optional["markdown.Markdown"] = None,
    unsafe_allow_html: bool = _DEFAULT_UNSAFE_ALLOW_HTML,
):
    """Renders markdown text

    Renders markdown using https://python-markdown.github.io/

    Math rendering is done using Latex syntax, using https://katex.org/.

    ## Security

    By default, `unsafe_allow_html=False` sanitizes rendered HTML with `nh3`, stripping unsafe HTML tags,
    event handlers, disallowed classes, and dangerous URL schemes such as `javascript:`.
    Generated `id` attributes are prefixed with `solara-md-` (and matching `#` anchor links are rewritten)
    so untrusted content cannot collide with page element IDs.
    Only pass `unsafe_allow_html=True` for trusted markdown that needs raw HTML.
    Never pass `unsafe_allow_html=True` or `unsafe_solara_execute=True` when `md_text` comes from a user,
    a database, an external file, or an LLM.

    ## Examples

    ### Basic

    ```solara
    import solara


    @solara.component
    def Page():
        return solara.Markdown(r'''
        # This is a title

        ## This is a subtitle
        This is a markdown text, **bold** and *italic* text is supported.

        ## Math
        Also, $x^2$ is rendered as math.

        Or multiline math:
        $$
        \\int_0^1 x^2 dx = \\frac{1}{3}
        $$

        ''')
    ```

    ## Arguments

     * `md_text`: The markdown text to render
     * `unsafe_solara_execute`: If True, code marked with language "solara" will be executed. This is potentially unsafe
        if the markdown text can come from user input and should only be used for trusted markdown.
     * `style`: A string or dict of css styles to apply to the rendered markdown.
     * `md_parser`: A markdown object to use for rendering. If not provided, a markdown object will be created.
     * `unsafe_allow_html`: If False (default), sanitize the rendered HTML with `nh3` to strip unsafe tags,
        attributes, classes, and URL schemes. Set to True only for trusted markdown that requires raw HTML.

    """
    import markdown

    md_text = textwrap.dedent(md_text)
    style_flat = solara.util._flatten_style(style)
    cleanups = solara.use_ref(cast(List[Callable[[], None]], []))

    def make_markdown_object():
        if md_parser is not None:
            # we won't use the use_memo
            return None
        if has_pymdownx:
            return markdown.Markdown(  # type: ignore
                extensions=[
                    "pymdownx.highlight",
                    "pymdownx.superfences",
                    "pymdownx.emoji",
                    "toc",  # so we get anchors for h1 h2 etc
                    "tables",
                ],
                extension_configs={
                    "pymdownx.emoji": {
                        "emoji_index": _no_deep_copy_emojione,
                    },
                    "pymdownx.superfences": {
                        "custom_fences": [
                            {
                                "name": "mermaid",
                                "class": "mermaid",
                                "format": pymdownx.superfences.fence_div_format,
                            },
                            {
                                "name": "solara",
                                "class": "",
                                "format": formatter(unsafe_solara_execute, cleanups=cleanups.current),
                            },
                        ],
                    },
                },
            )
        else:
            logger.warning("Pymdownx not installed, using default markdown. For a better experience, install pymdownx.")
            return markdown.Markdown(  # type: ignore
                extensions=[
                    "fenced_code",
                    "codehilite",
                    "toc",
                    "tables",
                ],
            )

    md_self = solara.use_memo(make_markdown_object, dependencies=[unsafe_solara_execute])
    if md_parser is None:
        assert md_self is not None
        md_parser = md_self

    # Converting executable markdown can run live examples. Recompute only
    # when the input or parser changes, not on unrelated component rerenders.
    def convert_markdown() -> Tuple[str, Tuple[str, ...]]:
        created_widget_ids: List[str] = []
        token = _active_widget_ids.set(created_widget_ids) if unsafe_solara_execute else None
        try:
            raw_html = md_parser.convert(md_text)  # type: ignore[union-attr]
        finally:
            if token is not None:
                _active_widget_ids.reset(token)
        return raw_html, tuple(created_widget_ids)

    raw_html, created_widget_ids = solara.use_memo(convert_markdown, dependencies=[md_text, md_parser, unsafe_solara_execute])
    html_out, widgets = solara.use_memo(
        lambda: _prepare_html_and_widgets(raw_html, created_widget_ids, unsafe_allow_html),
        dependencies=[raw_html, created_widget_ids, unsafe_allow_html],
    )

    def cleanup_wrapper():
        def cleanup():
            for cleanup in cleanups.current:
                cleanup()

        return cleanup

    solara.use_effect(cleanup_wrapper, [])
    return MarkdownWidget.element(html=html_out, widgets=widgets, style=style_flat)
