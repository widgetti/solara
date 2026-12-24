import collections
import contextlib
import hashlib
import json
import logging
import os
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, OrderedDict, Tuple, TypeVar, Union

import ipykernel
import ipyvue
import ipywidgets
import jinja2
import re
import requests
import solara
import solara.routing
import solara.settings
import solara.server.settings
from jinja2.utils import htmlsafe_json_dumps
from solara.lab import cookies as solara_cookies
from solara.lab import headers as solara_headers

from . import app, jupytertools, patch, request_guard, settings, websocket
from .kernel import Kernel, deserialize_binary_message
from .kernel_context import initialize_virtual_kernel

COOKIE_KEY_SESSION_ID = "solara-session-id"
# Safari refuses the Secure session cookie from http://localhost (https://bugs.webkit.org/show_bug.cgi?id=218980),
# so on http://localhost we also set this SameSite=Lax copy without Secure
COOKIE_KEY_SESSION_ID_LAX = "solara-session-id-lax"

_INVALID_ROOT_PATH_CHARS = frozenset("\\:?#\"'`<>;")
_MAX_LOG_HEADER_LENGTH = 200
_MAX_SESSION_REQUEST_URLS = 10_000
_session_request_urls_lock = threading.Lock()
_session_request_urls: "OrderedDict[str, Tuple[str, str]]" = collections.OrderedDict()


def truncate_log_value(value: str, max_length: int = _MAX_LOG_HEADER_LENGTH) -> str:
    if len(value) <= max_length:
        return value
    return value[:max_length] + "...(truncated)"


def validate_root_path(value: str) -> Optional[str]:
    """Validate a request-supplied root path (such as Script-Name / X-Script-Name).

    Returns a normalized plain absolute path with no trailing slash ("" for "/"),
    or None if the value is not a safe plain absolute path.
    """
    if not value or not value.startswith("/") or value.startswith("//"):
        return None
    if "//" in value:
        return None
    if any(ord(ch) <= 0x20 or ord(ch) >= 0x7F or ch in _INVALID_ROOT_PATH_CHARS for ch in value):
        return None
    normalized = value.rstrip("/")
    if any(segment in (".", "..") for segment in normalized.split("/")):
        return None
    decoded = urllib.parse.unquote(normalized)
    if "\x00" in decoded or any(segment in (".", "..") for segment in decoded.replace("\\", "/").split("/")):
        return None
    parsed = urllib.parse.urlsplit(normalized)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment or parsed.path != normalized:
        return None
    return normalized


def set_session_request_urls(session_id: str, *, root_path: str, base_url: str) -> None:
    """Remember validated per-session root_path and base_url in a bounded LRU map."""
    if not session_id or session_id.startswith("session-id-cookie-unavailable:"):
        return
    with _session_request_urls_lock:
        _session_request_urls[session_id] = (root_path, base_url)
        _session_request_urls.move_to_end(session_id)
        while len(_session_request_urls) > _MAX_SESSION_REQUEST_URLS:
            _session_request_urls.popitem(last=False)


def get_session_request_urls(session_id: str) -> Tuple[Optional[str], str]:
    if not session_id or session_id.startswith("session-id-cookie-unavailable:"):
        return None, ""
    with _session_request_urls_lock:
        entry = _session_request_urls.get(session_id)
        if entry is None:
            return None, ""
        _session_request_urls.move_to_end(session_id)
        return entry


def _current_kernel_context_or_none():
    """Return the active kernel context, or None. Never raises.

    With ``SOLARA_KERNEL_THREADED=False`` an HTTP request runs with no context
    variable set, and ``has_current_context()`` raises there instead of returning False.
    """
    from . import kernel_context

    return kernel_context._get_current_context_or_none()


def get_root_path() -> str:
    """Return the effective root path for the current kernel context or deployment.

    Precedence:
    1. Explicit operator setting (SOLARA_ROOT_PATH / settings.main.root_path)
    2. Current kernel context's per-session validated root_path
    3. ""
    """
    if settings.main.root_path is not None:
        return settings.main.root_path.rstrip("/")
    ctx = _current_kernel_context_or_none()
    if ctx is not None:
        if ctx.root_path is not None:
            return ctx.root_path.rstrip("/")
    return ""


def get_base_url() -> str:
    """Return the effective base URL for the current kernel context or deployment.

    Precedence:
    1. Explicit operator setting (SOLARA_BASE_URL / settings.main.base_url)
    2. Current kernel context's per-session base_url
    3. ""
    """
    if settings.main.base_url:
        return settings.main.base_url
    ctx = _current_kernel_context_or_none()
    if ctx is not None:
        if ctx.base_url:
            return ctx.base_url
    return ""


def get_session_id_cookie(cookies) -> Optional[str]:
    return cookies.get(COOKIE_KEY_SESSION_ID) or cookies.get(COOKIE_KEY_SESSION_ID_LAX)


T = TypeVar("T")


directory = Path(__file__).parent
template_name = "index.html.j2"
ipykernel_major = int(ipykernel.__version__.split(".")[0])
ipywidgets_major = int(ipywidgets.__version__.split(".")[0])
cache_memory = solara.cache.Memory(max_items=128)
vue3 = ipyvue.__version__.startswith("3")
_redirects: Dict[str, str] = {}

# first look at the project directory, then the builtin solara directory


@solara.memoize(storage=cache_memory)
def get_jinja_env(app_name: str) -> jinja2.Environment:
    jinja_loader = jinja2.FileSystemLoader(
        [
            app.apps["__default__"].directory.parent / "templates",
            str(directory / "templates"),
        ]
    )
    jinja_env = jinja2.Environment(loader=jinja_loader, autoescape=True)
    return jinja_env


logger = logging.getLogger("solara.server.server")
nbextensions_ignorelist = [
    "jupytext/index",
    "nbextensions_configurator/config_menu/main",
    "jupytext/index",
    "nbdime/index",
    "voila/extension",
    "contrib_nbextensions_help_item/main",
    "execute_time/ExecuteTime",
    "dominocode/extension",
    "low-code-assistant/extension",
    "domino-code-assist/extension",
    "jupyter-js/extension",
    "jupyter-js-widgets/extension",
    "jupyter_dash/main",
    "dash/main",
    *solara.server.settings.server.ignore_nbextensions,
]


def readyz():
    return {"status": "ok"}, 200


def wait_ready(url, timeout=10) -> None:
    """Wait for a solara server at root url to be ready, or throw a TimeoutError

    This uses the /readyz endpoint to check if the server is ready.

    >>> solara.server.server.wait_ready("http://localhost:8888")
    ...

    """
    t0 = time.time()
    while True:
        try:
            r = requests.get(url + "/readyz")
            if r.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.1)
        if time.time() - t0 > timeout:
            raise TimeoutError(f"Timeout waiting for {url}")


def is_ready(url) -> bool:
    """Returns whether a solara server at root url is ready.

    This uses the /readyz endpoint to check if the server is ready.

    >>> solara.server.server.is_ready("http://localhost:8888")
    True

    """
    try:
        r = requests.get(url + "/readyz")
        if r.status_code == 200:
            return True
    except Exception:
        pass
    return False


async def app_loop(
    ws: websocket.WebsocketWrapper,
    cookies: Dict[str, str],
    headers,
    session_id: str,
    kernel_id: str,
    page_id: str,
    user: dict = None,
    root_path: Optional[str] = None,
    base_url: Optional[str] = None,
):
    context = initialize_virtual_kernel(
        session_id,
        kernel_id,
        ws,
        root_path=root_path,
        base_url=base_url or "",
    )
    if context is None:
        logging.warning("invalid kernel id: %r", kernel_id)
        # to avoid very fast reconnects (we are in a thread anyway)
        time.sleep(0.5)
        return
    # Reconnects reuse an existing kernel context; refresh its session URLs here.
    if root_path is not None:
        context.root_path = root_path
    if base_url:
        context.base_url = base_url

    if settings.main.tracer:
        import viztracer

        output_file = f"viztracer-{page_id}.html"
        run_context = viztracer.VizTracer(output_file=output_file, max_stack_depth=10)
        logger.warning(f"Running with tracer: {output_file}")
    else:
        run_context = solara.util.nullcontext()

    kernel = context.kernel
    connection = context.page_connect(page_id)
    try:
        with run_context, context:
            if user:
                from solara_enterprise.auth import user as solara_user

                solara_user.set(user)

            solara_cookies.set(cookies)  # type: ignore
            solara_headers.set(headers)  # type: ignore

            while True:
                if settings.main.timing:
                    widgets_ids = set(patch.widgets)
                try:
                    message = await ws.receive()
                except websocket.WebSocketDisconnect:
                    try:
                        if context.kernel is not None and context.kernel.session is not None:
                            context.kernel.session.websockets.remove(ws)
                    except KeyError:
                        pass
                    logger.debug("Disconnected")
                    break
                t0 = time.time()
                if isinstance(message, str):
                    msg = json.loads(message)
                else:
                    msg = deserialize_binary_message(message)
                t1 = time.time()
                # we don't want to have the kernel closed while we are processing a message
                # therefore we use this mutex that is also used in the context.close method
                shutdown = False
                with context.lock:
                    if context.closed_event.is_set():
                        return
                    if not process_kernel_messages(kernel, msg):
                        shutdown = True
                if shutdown:
                    # if we shut down the kernel, we do not keep the page session alive. close()
                    # OUTSIDE context.lock: its persistence teardown does backend I/O (§5.3)
                    context.close()
                    return
                t2 = time.time()
                if settings.main.timing:
                    widgets_ids_after = set(patch.widgets)
                    created_widgets_count = len(widgets_ids_after - widgets_ids)
                    close_widgets_count = len(widgets_ids - widgets_ids_after)
                    print(  # noqa: T201
                        f"timing: total={t2 - t0:.3f}s, deserialize={t1 - t0:.3f}s, kernel={t2 - t1:.3f}s"
                        f" widget: created: {created_widgets_count} closed: {close_widgets_count}"
                    )
    finally:
        context.page_disconnect(page_id, connection)


def process_kernel_messages(kernel: Kernel, msg: Dict) -> bool:
    session = kernel.session
    assert session is not None
    comm_manager = kernel.comm_manager

    def send_status(status, parent):
        session.send(
            kernel.iopub_socket,
            "status",
            {"execution_state": status},
            parent=parent,
            ident=None,
        )

    @contextlib.contextmanager
    def busy_idle(parent):
        send_status("busy", parent=parent)
        try:
            yield
        finally:
            send_status("idle", parent=parent)

    msg_type = msg["header"]["msg_type"]

    if ipykernel_major < 6:
        # the channel argument was added in 6.0
        kernel.set_parent(None, msg)
    else:
        kernel.set_parent(None, msg, msg["channel"])
    if msg_type == "kernel_info_request":
        content = {
            "status": "ok",
            "protocol_version": "5.3",
            "implementation": Kernel.implementation,
            "implementation_version": Kernel.implementation_version,
            "language_info": {},
            "banner": Kernel.banner,
            "help_links": [],
        }
        with busy_idle(msg["header"]):
            msg = kernel.session.send(kernel.shell_stream, "kernel_info_reply", content, msg["header"], None)
        return True
    elif msg_type in ["comm_open", "comm_msg", "comm_close"]:
        with busy_idle(msg["header"]):
            getattr(comm_manager, msg_type)(kernel.shell_stream, None, msg)
        return True
    elif msg_type in ["comm_info_request"]:
        content = msg["content"]
        # target_name lives in the message CONTENT (Jupyter protocol); reading it from the
        # top-level msg made the filter always None, so the reply leaked non-widget comms
        # (solara.control) to the widget manager, which then request_state's them.
        target_name = content.get("target_name", None)

        comms = {
            k: dict(target_name=v.target_name)
            for (k, v) in comm_manager.comms.items()  # type: ignore
            if v.target_name == target_name or target_name is None  # type: ignore
        }
        reply_content = dict(comms=comms, status="ok")
        with busy_idle(msg["header"]):
            msg = session.send(
                kernel.shell_stream,
                "comm_info_reply",
                reply_content,
                msg["header"],
                None,
            )
        return True
    elif msg_type == "shutdown_request":
        send_status("dead", parent=msg["header"])
        return False
    else:
        logger.error("Unsupported msg with msg_type %r", msg_type)
        return False


_warned_lite_ipywidgets_fallback = False


def asset_directories():
    application = [app.directory.parent / "assets" for app in app.apps.values()]
    extra_paths = settings.assets.extra_paths()
    solara_assets = solara_static.parent / "assets"
    return [*application, *extra_paths, solara_assets]


def _vue_file_to_js(source: str) -> str:
    """The Vue options object of a .vue file, as a JavaScript expression for in a <script> tag.

    Takes the same files as solara.component_vue. The page needs no extra request and no websocket for it.
    """

    def take(tag: str) -> Tuple[Optional[str], str]:
        nonlocal source
        # a template can contain other <template> tags (for slots), so that one ends at the last closing tag
        body = r"(.*)" if tag == "template" else r"(.*?)"
        match = re.search(rf"<{tag}\b([^>]*)>{body}</{tag}\s*>", source, re.DOTALL)
        if match is None:
            return None, ""
        source = source[: match.start()] + source[match.end() :]
        return match.group(2), match.group(1)

    # the script first: it can contain the other tags in a string or in a comment
    script, _ = take("script")
    style, style_attributes = take("style")
    template, _ = take("template")
    if script is None and template is None:
        raise ValueError("a .vue file needs a <template> or a <script>")

    # a browser ends the <script> tag of the page also at </SCRIPT> in a JavaScript string; there <\/ means the same
    script = re.sub(r"</(?=script)", r"<\\/", script or "", flags=re.IGNORECASE)
    lines = ["(function () {", "const module = {exports: {}};"]
    lines.append(re.sub(r"^\s*export\s+default\b", "module.exports =", script, count=1, flags=re.MULTILINE))
    lines.append(";")
    if style is not None:
        style_id = re.search(r"\bid=[\"']([^\"']+)[\"']", style_attributes)
        # the id that ipyvue uses, so the app does not add the same style again
        element_id = f"ipyvue-{style_id.group(1)}" if style_id else ""
        lines.append("const style = document.createElement('style');")
        lines.append(f"style.id = {htmlsafe_json_dumps(element_id)};")
        lines.append(f"style.innerHTML = {htmlsafe_json_dumps(style)};")
        lines.append("document.head.appendChild(style);")
    if template is not None:
        lines.append(f"module.exports.template = {htmlsafe_json_dumps(template)};")
    lines += ["return module.exports;", "})()"]
    return "\n".join(lines)


def read_root(
    path: str,
    root_path: str = "",
    jupyter_root_path: Union[str, None] = None,
    render_kwargs={},
    use_nbextensions=True,
    ssg_data=None,
    refusal: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    # refusal: {"data": ...} when the guard refused this visitor (see request_guard.py). The page then shows data
    # with templates/guard.html and starts no kernel. It contains nothing that depends on the page asked for.
    if settings.ssg.enabled and ssg_data is None and refusal is None:
        # simply return the pre-rendered html
        from solara_enterprise import ssg

        content = ssg.ssg_content(path)
        if content is not None:
            return content

    default_app = app.apps["__default__"]
    default_app.check()
    routes = default_app.routes
    router = solara.routing.Router(path, routes)
    if not router.possible_match and refusal is None:
        return None
    if use_nbextensions:
        nbextensions, nbextensions_hashes = get_nbextensions()
    else:
        nbextensions, nbextensions_hashes = [], {}

    from markupsafe import Markup, escape

    def resolve_static_path(path: str) -> Path:
        # this solve a similar problem as the starlette and flask endpoints
        # maybe this can be common code for all of them.
        if path.startswith("/static/public/"):
            directories = [default_app.directory.parent / "public"]
            filename = path[len("/static/public/") :]
        elif path.startswith("/static/assets/"):
            directories = asset_directories()
            filename = path[len("/static/assets/") :]
        elif path.startswith("/static/"):
            directories = [solara_static.parent / "static"]
            filename = path[len("/static/") :]
        else:
            raise ValueError(f"invalid static path: {path}")
        for directory in directories:
            full_path = directory / filename
            if full_path.exists():
                return full_path
        raise ValueError(f"static path not found: {filename} (path={path}), looked in {directories}")

    def include_css(path: str) -> Markup:
        filepath = resolve_static_path(path)
        content, hash = solara.util.get_file_hash(filepath)
        url = f"{root_path}{path}?v={hash}"
        # when < 10k we embed, also when we use a url, it can be relative, which can break the url
        embed = len(content) < 1024 * 10 and b"url" not in content
        # Always embed the jupyterlab theme CSS to make theme switching possible (see solara.html.j2 template)
        # TODO: Prevent browser from caching the theme CSS files
        if path.endswith("theme-dark.css") or path.endswith("theme-light.css"):
            content_utf8 = content.decode("utf-8")
            code = content_utf8
        elif embed:
            content_utf8 = content.decode("utf-8")
            code = f'<style class="solara-template-css">/*\npath={path}\n*/\n{content_utf8}</style>'
        else:
            escaped_url = escape(url)
            code = f'<link rel="stylesheet" type="text/css" href="{escaped_url}" class="solara-template-css">'
        return Markup(code)

    def versioned_asset_url(path: str) -> str:
        # for files the page fetches itself; the content hash lets the server mark them immutable
        _, hash = solara.util.get_file_hash(resolve_static_path(path))
        return f"{root_path}{path}?v={hash}"

    def include_js(path: str, module=False) -> Markup:
        filepath = resolve_static_path(path)
        content, hash = solara.util.get_file_hash(filepath)
        content_utf8 = content.decode("utf-8")
        url = f"{root_path}{path}?v={hash}"
        # main-vuetify.js must be embedded on the Jupyter ipypopout page,
        # where /solara/static/main-vuetify.js is not a valid static asset URL.
        embed = (len(content) < 1024 * 10 or path == "/static/main-vuetify.js") and b"currentScript" not in content
        if embed:
            if module:
                code = f'<script type="module">/*\npath={path}\n*/{content_utf8}</script>'
            else:
                code = f"<script>/*\npath={path}\n*/{content_utf8}</script>"
        else:
            escaped_url = escape(url)
            if module:
                code = f'<script type="module" src="{escaped_url}"></script>'
            else:
                code = f'<script src="{escaped_url}"></script>'
        return Markup(code)

    def include_vue(path: str) -> Markup:
        # path is relative to the directory of the app, where solara.component_vue users have their .vue files
        return Markup(_vue_file_to_js((default_app.directory / path).read_text(encoding="utf-8")))

    module_urls = []
    try:
        import ipyvue

        if hasattr(ipyvue, "define_module"):
            from solara.server import esm_vue

            module_urls += esm_vue.get_module_urls(root_path=root_path)
    except ModuleNotFoundError:
        pass
    try:
        import ipyreact  # noqa: F401

        from solara.server import esm

        module_urls += esm.get_module_urls(root_path=root_path)
    except ModuleNotFoundError:
        pass

    resources = {
        "theme": "light",
        "module_urls": module_urls,
        "nbextensions": nbextensions,
        "nbextensions_hashes": nbextensions_hashes,
        "include_css": include_css,
        "include_js": include_js,
        "include_vue": include_vue,
        "versioned_asset_url": versioned_asset_url,
    }
    template: jinja2.Template = get_jinja_env(app_name="__default__").get_template(template_name)
    pre_rendered_html = ""
    pre_rendered_css = ""
    pre_rendered_metas = ""
    title = settings.theme.title
    if ssg_data is not None:
        pre_rendered_html = ssg_data["html"]
        pre_rendered_css = "\n".join(ssg_data["styles"])
        pre_rendered_metas = "\n    ".join(ssg_data["metas"])
        title = ssg_data["title"]

    if solara.settings.assets.proxy:
        # solara acts as a proxy
        cdn = f"{root_path}/_solara/cdn"
    else:
        cdn = solara.settings.assets.cdn.rstrip("/")

    if jupyter_root_path is None:
        jupyter_root_path = f"{root_path}/jupyter"

    global _warned_lite_ipywidgets_fallback
    lite_frontend = settings.server.frontend_runtime == "lite" and ipywidgets_major == 8
    if settings.server.frontend_runtime == "lite" and ipywidgets_major != 8 and not _warned_lite_ipywidgets_fallback:
        _warned_lite_ipywidgets_fallback = True
        logger.warning(
            "SOLARA_SERVER_FRONTEND_RUNTIME='lite' requires ipywidgets 8 (found %s); falling back to default frontend.",
            ipywidgets_major,
        )

    render_settings = {
        "title": title,
        "path": path,
        "root_path": root_path,
        "jupyter_root_path": jupyter_root_path,
        "force_refresh": settings.theme.force_refresh,
        "guarded": request_guard.current is not None,
        "refusal": refusal,
        # opaque asset hash baked into the page; the client compares it against the app-status
        # reply on reconnect to decide soft-remount vs hard-refresh (design §6.1)
        "client_version": app.client_version(),
        "resources": resources,
        "theme": settings.theme.dict(),
        "production": settings.main.mode == "production",
        "pre_rendered_html": pre_rendered_html,
        "pre_rendered_css": pre_rendered_css,
        "pre_rendered_metas": pre_rendered_metas,
        "assets": settings.assets.dict(),
        "cdn": cdn,
        "ipywidget_major_version": ipywidgets_major,
        "lite_frontend": lite_frontend,
        "vuetify_loading": settings.server.vuetify_loading if lite_frontend else "eager",
        "pre_rendered_needs_vuetify_css": bool(
            lite_frontend and settings.server.vuetify_loading in ("prefetch", "lazy") and pre_rendered_html and re.search(r"\bv-[a-z]", pre_rendered_html)
        ),
        "solara_version": solara.__version__,
        "platform": settings.main.platform,
        "vue3": vue3,
        "perform_check": settings.main.mode != "production" and solara.checks.should_perform_solara_check(),
        **render_kwargs,
    }
    response = template.render(**render_settings)
    return response


def find_prefixed_directory(path):
    prefixes = [sys.prefix, os.path.expanduser("~/.local")]
    for prefix in prefixes:
        directory = f"{prefix}{path}"
        if Path(directory).exists():
            return directory
    else:
        raise RuntimeError(f"{path} not found at prefixes: {prefixes}")


@solara.memoize(storage=cache_memory)
def public_directories() -> List[Path]:
    from . import app as appmod

    return [app.directory.parent / "public" for app in appmod.apps.values()]


_content_hash_cache: Dict[str, str] = {}


def _md5() -> "hashlib._Hash":
    if sys.version_info[:2] < (3, 9):
        # usedforsecurity is only available in Python 3.9+
        return hashlib.new("md5")
    return hashlib.new("md5", usedforsecurity=False)  # type: ignore


def file_content_hash(path: Path) -> str:
    """md5 of a file's content, as used in ?v=<hash> urls.

    In production files do not change on disk while the server runs, so each file is
    hashed once. In development they do, so the current content is hashed on every call.
    """
    key = str(path)
    if settings.main.mode == "production" and key in _content_hash_cache:
        return _content_hash_cache[key]
    h = _md5()
    h.update(path.read_bytes())
    digest = _content_hash_cache[key] = h.hexdigest()
    return digest


def public_url_content_hash(filename: str) -> Optional[str]:
    """Short content hash of a file served at /static/public/<filename>, or None."""
    for directory in public_directories():
        path = (directory / filename).resolve()
        if not str(path).startswith(str(directory.resolve())):
            return None
        if path.exists():
            return file_content_hash(path)[:12]
    return None


_PUBLIC_PREFIX = "/static/public/"


def versioned_url(url: str, root_path: Optional[str] = None) -> str:
    """Append ?v=<content-hash> to urls solara serves itself.

    The same url is used for the modulepreload hint in the page and the
    Module widget, so the preload always hits the cache; the static file
    handlers send long-lived cache headers when the hash matches (see starlette.py).
    Urls with an existing query string keep it. Solara's urls get the deployment
    root path (e.g. /myapp), because the browser resolves them against the page's
    origin; external urls pass through unchanged.
    """
    if not url.startswith(_PUBLIC_PREFIX):
        return url
    if "?" not in url:
        digest = public_url_content_hash(url[len(_PUBLIC_PREFIX) :])
        if digest:
            url = f"{url}?v={digest}"
    effective_root_path = get_root_path() if root_path is None else root_path.rstrip("/")
    return effective_root_path + url


def get_nbextensions_directories() -> List[Path]:
    from jupyter_core.paths import jupyter_path

    all_nb_directories = [Path(k) for k in jupyter_path("nbextensions")]
    # FIXME: remove IPython nbextensions path after a migration period
    try:
        from IPython.paths import get_ipython_dir
    except ImportError:
        pass
    else:
        all_nb_directories.append(Path(get_ipython_dir()) / "nbextensions")
    return [Path(k) for k in all_nb_directories]


@solara.memoize(storage=cache_memory)
def get_nbextension_names() -> List[str]:
    """The enabled nbextensions that are installed (read from the notebook config once)."""
    from jupyter_core.paths import jupyter_config_path

    paths = [Path(p) / "nbconfig" for p in jupyter_config_path()]

    load_extensions = jupytertools.get_config(paths, "notebook")["load_extensions"]

    def exists(name):
        for directory in nbextensions_directories:
            try:
                file_path = directory / (name + ".js")
                if file_path.exists():
                    return True
            except PermissionError:
                logger.warning(f"Caught PermissionError while checking for existence of nbextension {name!r} at path: {file_path}. This path will be ignored.")
        logger.info(f"nbextension {name} not found")
        return False

    return [name for name, enabled in load_extensions.items() if enabled and (name not in nbextensions_ignorelist) and exists(name)]


def get_nbextensions() -> Tuple[List[str], Dict[str, Optional[str]]]:
    nbextensions = get_nbextension_names()
    return nbextensions, {name: nbextension_hash(name) for name in nbextensions}


def nbextension_root(name: str) -> Optional[Path]:
    """The resolved folder an nbextension owns, or None when it is not installed.

    jupyter-vue/ for jupyter-vue/extension, or the file itself for a top level extension,
    from the first nbextensions directory that holds it: the order StaticNbFiles serves
    from. Resolved, so a symlinked install (jupyter nbextension install --symlink,
    common in development) points at the real files.
    """
    for directory in nbextensions_directories:
        try:
            if (directory / (name + ".js")).exists():
                owned = directory / name.split("/")[0] if "/" in name else directory / (name + ".js")
                return owned.resolve()
        except PermissionError:
            logger.warning(f"Caught PermissionError while checking for existence of nbextension {name!r} in {directory}. This path will be ignored.")
    return None


_nbextension_hash_cache: Dict[str, str] = {}


def nbextension_hash(name: str) -> str:
    """md5 over the names and content of the files in the folder an nbextension owns.

    Like file_content_hash: computed once in production, from the current files on every
    call in development.
    """
    if settings.main.mode == "production" and name in _nbextension_hash_cache:
        return _nbextension_hash_cache[name]
    h = _md5()
    root = nbextension_root(name)
    if root is not None:
        files = [root] if root.is_file() else sorted(path for path in root.rglob("*") if path.is_file())
        for file in files:
            h.update(file.relative_to(root).as_posix().encode())
            h.update(file.read_bytes())
    digest = _nbextension_hash_cache[name] = h.hexdigest()
    return digest


nbextensions_directories = get_nbextensions_directories()
solara_static = Path(__file__).parent / "static"
