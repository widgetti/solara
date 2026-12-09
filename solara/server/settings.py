import os
import importlib
import re
import site
import sys
import uuid
import warnings
from enum import Enum
from pathlib import Path
from typing import Optional, List

try:
    from filelock import FileLock
except ModuleNotFoundError:
    FileLock = None  # type: ignore

import solara.util
from solara.minisettings import BaseSettings

from .. import (  # noqa  # sidefx is that this module creates the ~/.solara directory
    settings,
)
from ..util import get_solara_home

if site.getuserbase() and __file__.startswith(site.getuserbase()):
    prefix = site.getuserbase()
else:
    prefix = sys.prefix


class ThemeVariant(str, Enum):
    light = "light"
    dark = "dark"
    auto = "auto"


class ThemeSettings(BaseSettings):
    variant: ThemeVariant = ThemeVariant.light
    loader: str = "solara"
    show_banner: bool = True
    title: str = "Solara ☀️"
    force_refresh: bool = False

    class Config:
        env_prefix = "solara_theme_"
        case_sensitive = False
        env_file = ".env"


class SSG(BaseSettings):
    # the first app create will initialize this if it is not set
    build_path: Optional[Path] = None
    enabled: bool = False
    headed: bool = False

    class Config:
        env_prefix = "solara_ssg_"
        case_sensitive = False
        env_file = ".env"


class Search(BaseSettings):
    enabled: bool = False

    class Config:
        env_prefix = "solara_search_"


class Telemetry(BaseSettings):
    mixpanel_token: str = "91845eb13a68e3db4e58d64ad23673b7"
    mixpanel_enable: bool = True
    server_user_id: str = "not_set"
    server_fingerprint: str = str(uuid.getnode())
    server_session_id: str = str(uuid.uuid4())

    class Config:
        env_prefix = "solara_telemetry_"
        case_sensitive = False
        env_file = ".env"


class Assets(BaseSettings):
    proxy_cache_dir: Path = Path(prefix + "/share/solara/cdn/")
    # where solara-assets2 installs its files. We only read from here, and pip owns these files,
    # so they stay apart from the cache, and from the files of the old solara-assets package.
    preinstalled_dir: Path = Path(prefix + "/share/solara-assets2/cdn/")
    # serve only preinstalled and already-cached assets; never fetch from the upstream CDN
    proxy_local_only: bool = False
    proxy_cache_max_file_size: str = "50MB"
    proxy_cache_max_size: str = "256MB"
    fontawesome_enabled: bool = True
    fontawesome_path: str = "/font-awesome@4.5.0/css/font-awesome.min.css"
    extra_locations: List[str] = []

    def extra_paths(self) -> List[Path]:
        # translate locations (packages, directories) into list of paths
        paths = []
        for location in self.extra_locations:
            if Path(location).exists():
                paths.append(Path(location))
            else:
                try:
                    package = importlib.import_module(location)
                except ModuleNotFoundError:
                    raise RuntimeError(f"Could not find {location} as a file or package (SOLARA_ASSETS_EXTRA_LOCATION={self.extra_locations!r}) ")
                if not hasattr(package, "__path__"):
                    raise RuntimeError(f"{location} is not a package (SOLARA_ASSETS_EXTRA_LOCATION={self.extra_locations!r}) ")
                paths.append(Path(package.__path__[0]))
        return paths

    class Config:
        env_prefix = "solara_assets_"
        case_sensitive = False
        env_file = ".env"


class Kernel(BaseSettings):
    cull_timeout: str = "24h"
    max_count: Optional[int] = None
    threaded: bool = solara.util.has_threads
    # Closed kernel contexts are reference cycles and otherwise wait for a gen-2 gc, which
    # under load shows as a memory sawtooth (see docs/memory-usage-inspection.md). This runs
    # a deferred, coalesced gc.collect() after a kernel closes so memory returns promptly.
    gc_after_close: bool = True
    # Cap on live kernels a single session cookie may create. kernel_id is client-chosen and a
    # brand-new id accepts any cookie, so without this one session can spawn unbounded contexts,
    # threads and (with persistence) Redis keys. The default is far above any legitimate multi-tab
    # use; 0 disables the cap. Reconnects reuse an existing kernel and do not count against it.
    max_per_session: int = 100

    class Config:
        env_prefix = "solara_kernel_"
        case_sensitive = False
        env_file = ".env"


class State(BaseSettings):
    """Opt-in reactive state persistence (docs/design-redis-state-persistence.md).

    A server-only feature (restore happens on websocket connect, flushes from the server's
    write-behind worker), so it lives here with its coupled siblings: ``orphan_cull_timeout``
    modulates ``Kernel.cull_timeout``, ``secret_keys`` is the deliberate sibling of
    ``Session.secret_key``, and ``test_eviction`` gates on ``main.mode``.
    """

    backend: str = ""  # "" = disabled; a name in solara.state.state_backend_map ("redis", "memory", ...)
    url: str = ""  # backend DSN, e.g. "redis://localhost:6379/0"
    secret_keys: str = ""  # comma-separated HMAC keys; verify-any, sign-first (rotation). REQUIRED when enabled
    allow_pickle: bool = False  # deployer gate; the "pickle" codec raises without it
    ttl: Optional[str] = None  # default: kernel.cull_timeout
    orphan_cull_timeout: str = "5m"  # applies only with a shared backend
    prefix: str = "solara:state:"  # key prefix / table name, backend-interpreted
    flush_debounce: str = "300ms"
    connect_timeout: float = 0.3  # hard cap on takeover/flush blocking
    # dotted path to a callable(settings) -> redis.Redis, replacing the built-in client of the redis
    # backend ("" -> built-in). Lets a deployment bring its own pool, keepalive and retry policy.
    redis_client_factory: str = ""
    breaker_failures: int = 3  # circuit breaker: consecutive failures to open
    breaker_window: str = "30s"  # open duration before a half-open probe
    schema_tag: str = ""  # state-schema tag ("" -> derived); mismatch => clean state reset
    auto_remount: Optional[bool] = None  # None: on iff backend set; can force on/off
    bailout_storm_threshold: float = 0.5  # bail-out rate valve
    # §4.3 size guard: per-variable serialized (envelope) byte limits. A value over warn_value_bytes
    # is logged; a value over max_value_bytes is SKIPPED (not flushed) so one huge reactive cannot
    # fill Redis or spike memory - the rest of the kernel's state still persists. Persist references,
    # not large objects/DataFrames.
    warn_value_bytes: int = 1_000_000  # ~1 MB: log a warning, still persist
    max_value_bytes: int = 5_000_000  # ~5 MB: skip this key (persist the rest); 0 disables the cap
    test_eviction: bool = False  # dev/test-only kernel-eviction route gate (§6.4); refused in production

    def secret_key_list(self):
        # secret_keys is a comma-separated env value; minisettings has no native List type here
        return [key.strip() for key in self.secret_keys.split(",") if key.strip()]

    class Config:
        env_prefix = "solara_state_"
        case_sensitive = False
        env_file = ".env"


AUTH0_TEST_CLIENT_ID = "cW7owP5Q52YHMZAnJwT8FPlH2ZKvvL3U"
AUTH0_TEST_CLIENT_SECRET = "zxITXxoz54OjuSmdn-PluQgAwbeYyoB7ALlnLoodftvAn81usDXW0quchvoNvUYD"
AUTH0_TEST_API_BASE_URL = "dev-y02f2bpr8skxu785.us.auth0.com"
AUTH0_LOGOUT_PATH = "v2/logout"

FIEF_TEST_CLIENT_ID = "x2np62qgwp6hnEGTP4JYUE3igdZWhT-AvjpjwwDyKXU"
FIEF_TEST_CLIENT_SECRET = "XQlByE1pVIz5h2SBN2GYDwT_ziqArHJgLD3KqMlCHjg"
FIEF_TEST_API_BASE_URL = "solara-dev.fief.dev"
FIEF_LOGOUT_PATH = "logout"
SESSION_SECRET_KEY_DEFAULT = "change me"

OAUTH_TEST_CLIENT_IDs = [AUTH0_TEST_CLIENT_ID, FIEF_TEST_CLIENT_ID]


class Session(BaseSettings):
    secret_key: str = SESSION_SECRET_KEY_DEFAULT
    http_only: bool = False
    https_only: Optional[bool] = None
    same_site: str = "lax"

    class Config:
        env_prefix = "solara_session_"
        case_sensitive = False
        env_file = ".env"


class OAuth(BaseSettings):
    private: bool = False

    client_id: str = AUTH0_TEST_CLIENT_ID
    client_secret: str = AUTH0_TEST_CLIENT_SECRET
    api_base_url: str = AUTH0_TEST_API_BASE_URL
    logout_path: str = AUTH0_LOGOUT_PATH
    scope: str = "openid profile email"

    class Config:
        env_prefix = "solara_oauth_"
        case_sensitive = False
        env_file = ".env"


HOST_DEFAULT = os.environ.get("HOST", "localhost")
is_mac_os_conda = "arm64-apple-darwin" in HOST_DEFAULT
is_wsl_windows = re.match(r".*?-w1[0-9]", HOST_DEFAULT)
if is_mac_os_conda or is_wsl_windows:
    HOST_DEFAULT = "localhost"


class Server(BaseSettings):
    ignore_nbextensions: List[str] = []
    # gzip HTTP responses (SOLARA_SERVER_HTTP_GZIP=false when a fronting proxy
    # like nginx/caddy does the compressing)
    http_gzip: bool = True
    # write websocket frames synchronously from the sending thread instead of
    # scheduling every message on the event loop (SOLARA_SERVER_SYNC_WS_WRITE).
    # Requires uvicorn's websockets implementation; falls back to the default
    # path (with a log message) when unavailable. See starlette.py.
    sync_ws_write: bool = False
    # widget implementation for eligible ipyvue widgets (SOLARA_SERVER_WIDGET_BACKEND).
    # "default" uses standard ipywidgets; "fast" uses lightweight __slots__ DictWidget proxies.
    widget_backend: str = "default"
    # coalesce DictWidget comm frames emitted during a Reacton render pass into a single
    # solara_batch websocket frame (SOLARA_SERVER_WIDGET_BATCH). Only takes effect when
    # widget_backend == "fast".
    widget_batch: bool = False
    # serve file-backed ipyvue Template, VueComponent, and solara.Style(Path)
    # sources over HTTP at /_solara/vue-template/<root>/<relpath>?v=<sha>&sig=<hmac>
    # with immutable caching instead of sending them inline over the WebSocket on
    # every page load (SOLARA_SERVER_VUE_TEMPLATES_HTTP). Dynamic/inline strings
    # and files outside allowlisted roots stay on the comm. URLs are HMAC-signed
    # with a subkey derived from SOLARA_STATE_SECRET_KEYS or a non-default
    # SOLARA_SESSION_SECRET_KEY and verified before touching sys.meta_path or
    # disk; mismatched ?v= responses use Cache-Control: no-store. Multi-worker
    # and multi-instance deployments must configure one of those shared secrets
    # (when unset, each process falls back to an ephemeral key and cross-worker
    # requests return 404). Requires ipyvue with template_url support.
    vue_templates_http: bool = False
    # opt-in lightweight browser runtime replacing JupyterLabManager, @jupyterlab/services,
    # Backbone, Underscore, jQuery, Lumino, and require.js with a ~20 KB runtime that
    # lazy-loads classic ipywidgets and KaTeX on demand (SOLARA_SERVER_FRONTEND_RUNTIME).
    # Supported values: "default", "lite" (ipywidgets 8 only).
    frontend_runtime: str = "default"
    # how the lite frontend loads the split Vuetify JS and CSS chunk
    # (SOLARA_SERVER_VUETIFY_LOADING). Only takes effect when frontend_runtime == "lite".
    # "eager" (default): load lite.vuetify.{min.js,min.css} in parallel with the core bundle.
    # "prefetch": mount with a plain HTML shell and emit <link rel="prefetch"> for Vuetify.
    # "lazy": mount with a plain HTML shell and load Vuetify only if jupyter-vuetify mounts.
    # "off": mount with a plain HTML shell and refuse to load Vuetify JS, CSS, or jupyter-vuetify.
    vuetify_loading: str = "eager"

    class Config:
        env_prefix = "solara_server_"
        case_sensitive = False
        env_file = ".env"


class MainSettings(BaseSettings):
    use_pdb: bool = False
    mode: str = "production"
    tracer: bool = False
    timing: bool = False
    # gc.freeze() the startup state (imports, classes, module-level app state) after the app
    # first ran in the dummy kernel: those objects live for the whole process anyway, and
    # freezing moves them out of every later gc pass, so collections stay proportional to
    # live session state instead of process size. None (default): on in production mode,
    # off in development - hot reload would freeze each generation of stale app modules
    # into a permanent leak. Purely a gc-cost optimization, no correctness impact.
    gc_freeze: Optional[bool] = None
    root_path: Optional[str] = None  # e.g. /myapp (without trailing slash)
    base_url: str = ""  # e.g. https://myapp.solara.run/myapp/
    platform: str = sys.platform
    host: str = HOST_DEFAULT
    experimental_performance: bool = False
    # Bearer token gating the identifier-bearing /resourcez breakdowns in production. When set,
    # `Authorization: Bearer <token>` unlocks the un-redacted per-key/per-kernel tables; when
    # empty, production serves aggregates + hashed key labels only. Never gates /readyz.
    resourcez_token: str = ""
    # Extra comma-separated comm targets that the browser may open via comm_open, in addition to
    # Solara's built-in targets ("jupyter.widget.control", "solara.control").
    allowed_comm_targets: str = ""

    def allowed_comm_target_list(self) -> List[str]:
        return [target.strip() for target in self.allowed_comm_targets.split(",") if target.strip()]

    # Extra origins whose pages may open the kernel websocket (SOLARA_ALLOWED_ORIGINS), comma
    # separated, e.g. https://a.example,https://b.example. The app's own origin is always allowed.
    # "*" turns the origin check off. See solara/server/websocket_origin.py.
    allowed_origins: List[str] = []

    class Config:
        env_prefix = "solara_"
        case_sensitive = False
        env_file = ".env"


main = MainSettings()
server = Server()
theme = ThemeSettings()
telemetry = Telemetry()
ssg = SSG()
search = Search()
assets = Assets()
oauth = OAuth()
session = Session()
kernel = Kernel()
state = State()
# fail early
solara.util.parse_timedelta(kernel.cull_timeout)
VALID_WIDGET_BACKENDS = ("default", "fast")
if server.widget_backend not in VALID_WIDGET_BACKENDS:
    raise ValueError(f"Unknown SOLARA_SERVER_WIDGET_BACKEND={server.widget_backend!r}; expected one of {VALID_WIDGET_BACKENDS}")
VALID_FRONTEND_RUNTIMES = ("default", "lite")
if server.frontend_runtime not in VALID_FRONTEND_RUNTIMES:
    raise ValueError(f"Unknown SOLARA_SERVER_FRONTEND_RUNTIME={server.frontend_runtime!r}; expected one of {VALID_FRONTEND_RUNTIMES}")
VALID_VUETIFY_LOADINGS = ("eager", "prefetch", "lazy", "off")
if server.vuetify_loading not in VALID_VUETIFY_LOADINGS:
    raise ValueError(f"Unknown SOLARA_SERVER_VUETIFY_LOADING={server.vuetify_loading!r}; expected one of {VALID_VUETIFY_LOADINGS}")
if solara.util.parse_size(assets.proxy_cache_max_file_size) < 0:
    raise ValueError("SOLARA_ASSETS_PROXY_CACHE_MAX_FILE_SIZE must be non-negative")
if solara.util.parse_size(assets.proxy_cache_max_size) < 0:
    raise ValueError("SOLARA_ASSETS_PROXY_CACHE_MAX_SIZE must be non-negative")

if settings.assets.proxy and not assets.proxy_local_only:
    try:
        assets.proxy_cache_dir.mkdir(exist_ok=True, parents=True)
    except OSError as e:
        settings.assets.proxy = False
        warnings.warn(
            f"Could not create {assets.proxy_cache_dir} due to {e}. We will automatically disable the assets proxy for you. "
            "If you want to disable this warning, set SOLARA_ASSETS_PROXY to False (e.g. export SOLARA_ASSETS_PROXY=false). "
            "Or change the SOLARA_PROXY_CACHE_DIR environment variable to a directory where you have write access."
        )
        # that's ok, the user probably doesn't have permission to create the directory
        # in this case, we would need to install solara-assets2?
        pass

if telemetry.server_user_id == "not_set" and FileLock is not None:
    home = get_solara_home()
    server_user_id_file = home / "server_user_id.txt"
    try:
        with FileLock(str(server_user_id_file) + ".lock"):
            if not server_user_id_file.exists():
                server_user_id_file.write_text(str(uuid.uuid4()))
            telemetry.server_user_id = server_user_id_file.read_text()
    except OSError:
        pass  # it's ok

if oauth.client_id:
    if oauth.client_id not in OAUTH_TEST_CLIENT_IDs:
        if session.secret_key == SESSION_SECRET_KEY_DEFAULT:
            raise ValueError(
                "You must set a session secret key for oauth, it is not safe to use the default. Please set SOLARA_SESSION_SECRET_KEY in your environment."
            )
        if session.https_only is None:
            raise ValueError(
                "You must set https_only for the session to True (recommended) or False in your are using your own oauth provider."
                "Please set SOLARA_SESSION_HTTPS_ONLY in your environment to True or False"
            )
    else:
        # for the test accounts, this is fine
        if session.https_only is None:
            session.https_only = False


# call early so a misconfiguration fails early
assets.extra_paths()
