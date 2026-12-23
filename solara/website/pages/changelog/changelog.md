# Solara Changelog

## Version 1.69.2

- Bug Fix: A widget sends its state again after a dropped connection lost one of its updates. Before, that widget stopped sending changes to the server until you reloaded the page. After the reconnect the state of the server wins, so a lost change is reset in the browser. [#1349](https://github.com/widgetti/solara/pull/1349)
- Bug Fix: Solara with Flask works with flask-sock 1.0, which refused websocket connections when the origin differs from the host, for example behind a reverse proxy. Solara checks the origin itself. [#1350](https://github.com/widgetti/solara/pull/1350)

## Version 1.69.1

- [FigureEcharts](https://github.com/widgetti/solara/pull/1346) skips initialization if you remove the chart while ECharts loads.
  This prevents the browser error `Initialize failed: invalid dom.`
- [FileBrowser](https://github.com/widgetti/solara/pull/1344) shows the full file name in a tooltip when you hover over a shortened name in JupyterLab or a dialog.

## Version 1.69.0

- Feature: Opt-in lite frontend runtime (`SOLARA_SERVER_FRONTEND_RUNTIME=lite`) for ipywidgets 8 replaces the eager RequireJS and JupyterLab bundle with a smaller runtime that loads classic ipywidgets, KaTeX, and Vuetify on demand. Control Vuetify loading with `SOLARA_SERVER_VUETIFY_LOADING` (`eager`, `prefetch`, `lazy`, or `off`). [#1336](https://github.com/widgetti/solara/pull/1336)
- Feature: Brief disconnects stay silent for 1 second, show a subtle top progress bar and "Reconnecting…" pill between 1 and 5 seconds, and show the full "Server disconnected." overlay after 5 seconds. [#1342](https://github.com/widgetti/solara/pull/1342)
- Performance: Kernel IPython shells initialize lazily on first access, speeding up kernel startup for apps that do not call `get_ipython()`. [#1338](https://github.com/widgetti/solara/pull/1338)
- Performance: Faster `fast_widget` batching, JSON encoding, GC tracking, and thread-local context key caching reduce server CPU overhead under load. [#1339](https://github.com/widgetti/solara/pull/1339) [#1340](https://github.com/widgetti/solara/pull/1340)
- Bug Fix: Serve HTTP Vue templates from HMAC-signed allowlisted path URLs. [#1337](https://github.com/widgetti/solara/pull/1337)
- Bug Fix: Hot reload tracks full file stat signatures and detects atomic file replaces. [#1334](https://github.com/widgetti/solara/pull/1334)
- Bug Fix: `VirtualKernelContext.close` handles concurrent clears and `on_close` callback errors cleanly. [#1333](https://github.com/widgetti/solara/pull/1333)
- Bug Fix: Refuse kernel websocket connections without `session_id` instead of raising `KeyError`. [#1327](https://github.com/widgetti/solara/pull/1327)
- Bug Fix: `FakeIPython` accepts magic registrations cleanly. [#1326](https://github.com/widgetti/solara/pull/1326)
- Packaging: `solara-assets2` 1.2.0 bundles `@widgetti/solara-vuetify-app@10.2.0` and `@widgetti/solara-vuetify3-app@5.3.0`, including the lite frontend bundles.

## Version 1.68.0

- Feature: `FileBrowser` and `FileBrowserMultiple` take `ellipsis="middle"` to cut long file names in the middle, so the end of the name, such as the file extension, stays visible. Hover a cut name to see it in full. [#1305](https://github.com/widgetti/solara/pull/1305)

## Version 1.67.0

- Security: Solara server (Starlette and Flask) now refuses browser `comm_open` messages for targets outside the default allowlist (`jupyter.widget.control` and `solara.control`) and isolates `jupyter.widget.control` comms per session. See [GHSA-g7x3-9vv9-4pg3](https://github.com/widgetti/solara/security/advisories/GHSA-g7x3-9vv9-4pg3).
  Apps that run in Jupyter or Voila use that system's kernel and are not covered.
  Apps that need extra browser-opened comm targets can allow them with `SOLARA_ALLOWED_COMM_TARGETS`.
- Security: Hardened the `/_solara/cdn/` asset proxy across Starlette, Flask, and Jupyter handlers. See [GHSA-37ff-hvvm-cqrq](https://github.com/widgetti/solara/security/advisories/GHSA-37ff-hvvm-cqrq).
  The proxy now serves only known static asset types with their real `Content-Type` (serving all other files, including `.html` and `.svg`, as `text/plain; charset=utf-8`), adds `X-Content-Type-Options: nosniff` and `Content-Security-Policy` headers on every response, enforces streaming file-size (`SOLARA_ASSETS_PROXY_CACHE_MAX_FILE_SIZE`, default `50MB`) and LRU total-cache (`SOLARA_ASSETS_PROXY_CACHE_MAX_SIZE`, default `256MB`) limits, and adds `SOLARA_ASSETS_PROXY_LOCAL_ONLY` to serve only preinstalled and cached files.
- Bug Fix: Stripped trailing slashes from `SOLARA_ASSETS_CDN` when rendering asset URLs with `SOLARA_ASSETS_PROXY=False`, avoiding double slashes in CDN URLs.
- Security: `solara.Markdown` and `solara.MarkdownIt` no longer compile rendered HTML or `style` strings as Vue templates, preventing Vue template injection (`{{ ... }}` and Vue directives). See [GHSA-w47v-m77r-8j9r](https://github.com/widgetti/solara/security/advisories/GHSA-w47v-m77r-8j9r).
- Security: `solara.Markdown` and `solara.MarkdownIt` now sanitize rendered HTML and block dangerous URL schemes (such as `javascript:`) with `nh3` by default (`unsafe_allow_html=False`). See [GHSA-w47v-m77r-8j9r](https://github.com/widgetti/solara/security/advisories/GHSA-w47v-m77r-8j9r).
  In sanitized output, `id` attributes and matching `#` anchor links receive a `solara-md-` prefix (so deep links like `page#section` into sanitized markdown change), and `class` values outside the allow list are removed.
  Pass `unsafe_allow_html=True` only for trusted markdown that needs raw HTML.
  Autorouted `.md` pages keep raw HTML enabled (`unsafe_allow_html=True`) because they already run trusted `solara` code blocks.
- Security: `solara.lab.ChatMessage` now renders avatar initials as plain text instead of raw HTML. See [GHSA-w47v-m77r-8j9r](https://github.com/widgetti/solara/security/advisories/GHSA-w47v-m77r-8j9r).
- Packaging: The `solara-ui[markdown]` extra now requires `nh3>=0.2.13`.
  `solara.Markdown` raises `ModuleNotFoundError` when `nh3` is missing. If you installed `markdown` and `pymdown-extensions` by hand instead of the extra, also install `nh3`.
- Security / Breaking Change: Solara now checks the `Origin` header of kernel websocket connections, so only the app's own pages can open them. See [GHSA-mj6p-2jwg-rx62](https://github.com/widgetti/solara/security/advisories/GHSA-mj6p-2jwg-rx62).
  Upgrade note: deployments behind a reverse proxy that rewrites `Host` without setting `X-Forwarded-Host`, or pages on another origin that open the kernel websocket directly, must set `SOLARA_BASE_URL` or `SOLARA_ALLOWED_ORIGINS`. See [Allowed origins](/documentation/getting_started/deploying/self-hosted#allowed-origins).
- Security: `Script-Name`, `X-Script-Name`, and request `Host` values now apply per request and per session instead of persisting in process-global `settings.main.root_path` or `settings.main.base_url`. See [GHSA-rrg2-23gm-m8p2](https://github.com/widgetti/solara/security/advisories/GHSA-rrg2-23gm-m8p2).
  Solara validates request-supplied root paths in Starlette and Flask as plain absolute paths starting with one `/` (refusing `//`, schemes, backslashes, quotes, angle brackets, control characters, and `.`/`..` or percent-encoded dot segments), escapes them in HTML and JavaScript, and sends `Vary: Script-Name, X-Script-Name`.
  Behavior change: an explicit ASGI `root_path` (`uvicorn --root-path` or `Mount`) now wins over `Script-Name`/`X-Script-Name` headers (previously the header won). Set `SOLARA_ROOT_PATH` only if you want to lock the prefix or need it outside a request or kernel session.
- Security: Also upgrade `ipyvue` to 1.14.0 or later (ipyvuetify 1.x) or to 3.2.0 or later (ipyvuetify 3.x). `pip install -U solara` does not upgrade it. See [GHSA-6vxm-7qrf-6c5x](https://github.com/widgetti/ipyvue/security/advisories/GHSA-6vxm-7qrf-6c5x).
- Breaking Change: `solara.Markdown` and `solara.MarkdownIt` now render a `MarkdownWidget`. The rendered HTML is in its `html` trait, not in `template`. Tests that read the rendered HTML from the widget's `template` must read `html`.

## Version 1.66.5

- Bug Fix: `Column` accepts a `dict[str, str]` style again without a type checker error. 1.66.4 typed `style` as a `Dict` with mixed values, which rejected the most common style. [#1301](https://github.com/widgetti/solara/pull/1301)

## Version 1.66.4

- Bug Fix: Scrolling a long page in Safari no longer raises `SecurityError: Attempt to use history.replaceState() more than 100 times per 10 seconds`. The router no longer saves the scroll position on every scroll event, and nothing read it. [#1300](https://github.com/widgetti/solara/pull/1300)
- Bug Fix: With ipyvuetify 3, embedded notebook layouts show their toolbar again, the sidebar menu opens, and fullscreen has a working layout and exit button. Sidebar launchers show their menu icon. [#1292](https://github.com/widgetti/solara/issues/1292) [#1294](https://github.com/widgetti/solara/issues/1294) [#1295](https://github.com/widgetti/solara/issues/1295)
- Bug Fix: An app served under a root path such as `/myapp` loads its ES modules from `/static/public` under that root path, not from the server root. [#1263](https://github.com/widgetti/solara/pull/1263)
- Bug Fix: Each `event_*` handler of a `component_vue` component looks up its own fallback callback name, not the name of the last one. [#1299](https://github.com/widgetti/solara/pull/1299)
- Bug Fix: Component arguments accept what the components already handle at runtime, such as an element as a `Card` title, so type checkers such as ty no longer flag correct code. A docs page no longer crashes. [#1259](https://github.com/widgetti/solara/pull/1259)

## Version 1.66.3

- Bug Fix: `SOLARA_CHECK_HOOKS=raise` now raises an error on an invalid hook use, as the docs say. Before, this setting silently turned the check off. [#1285](https://github.com/widgetti/solara/pull/1285)
- Bug Fix: The intersphinx inventory now lists common names such as `solara.component`, `solara.Reactive`, and `solara.Text`. `solara.component`, `solara.Text`, and `solara.Div` have new API pages. [#1288](https://github.com/widgetti/solara/pull/1288)
- Bug Fix: Reference counting now frees a closed kernel and its IPython shell, so they do not wait for the cycle garbage collector. [#1282](https://github.com/widgetti/solara/pull/1282) [#1284](https://github.com/widgetti/solara/pull/1284)
- Bug Fix: A websocket disconnect during kernel close no longer keeps the closed kernel alive until the cycle garbage collector runs. [#1286](https://github.com/widgetti/solara/pull/1286)
- Bug Fix: On the free-threaded Python builds, solara no longer makes a reference cycle for each task and each reactive store. [#1283](https://github.com/widgetti/solara/pull/1283)

## Version 1.66.2

Version 1.66.1 was tagged but never published. This release includes its fix.

- Bug Fix: `get_ipython()` no longer creates a `MagicMock` on every call, and it reuses one `FakeIPython` per kernel context. A server under load makes far less garbage. [#1279](https://github.com/widgetti/solara/pull/1279)
- Bug Fix: `Singleton`, `Computed` and threaded tasks no longer form reference cycles, so reference counting frees them without the garbage collector. A thread start no longer leaves a stale `current_context` entry. [#1280](https://github.com/widgetti/solara/pull/1280)

## Version 1.66.0

- Feature: `solara.lab.app_mounted` turns True once the browser shows the app. A component can render its skeleton first, and load its data after the loading screen is gone. [#1275](https://github.com/widgetti/solara/pull/1275)
- Feature: solara.dev publishes an intersphinx inventory, so Sphinx projects can link to the Solara API docs. [#1274](https://github.com/widgetti/solara/pull/1274)
- Bug Fix: With `SOLARA_SERVER_SYNC_WS_WRITE`, a client that reads slowly no longer stalls the server, and a write after a disconnect can no longer reach another socket. [#1262](https://github.com/widgetti/solara/pull/1262)

## Version 1.65.2

- Bug Fix: `GridDraggable` shows its items again with ipyvue 3, which a fresh install uses. [#1270](https://github.com/widgetti/solara/pull/1270)
- Bug Fix: `GridDraggable` items can be dragged and resized under voila with Vue 2. [#1270](https://github.com/widgetti/solara/pull/1270)
- Packaging: `solara-assets2` 1.1.0 adds `grid-layout-plus`, so `GridDraggable` works without a CDN. [#1270](https://github.com/widgetti/solara/pull/1270)

## Version 1.65.1

Version 1.65.0 was never published, because its build failed. This release includes everything planned for it.

- Feature: Select a range of files in the file browser with Shift-click. [#1205](https://github.com/widgetti/solara/pull/1205)
- Bug Fix: Hot reload works again with watchdog 7 when a file only gets a new timestamp. [#1271](https://github.com/widgetti/solara/pull/1271)
- Bug Fix: A binary send from the event loop no longer drops the websocket. [#1261](https://github.com/widgetti/solara/pull/1261)
- Bug Fix: The reconnect loop stops when the session cookie is lost. [#1264](https://github.com/widgetti/solara/pull/1264)
- Bug Fix: A stopped websocket portal counts as a closed websocket. [#1260](https://github.com/widgetti/solara/pull/1260)
- Bug Fix: Widget messages sent after the page is hidden are dropped instead of raising an error. [#1258](https://github.com/widgetti/solara/pull/1258)
- Bug Fix: A close beacon for an unknown page no longer fails with a `KeyError`. [#1247](https://github.com/widgetti/solara/pull/1247)
- Packaging: `solara[assets]` installs again. The assets moved to the new `solara-assets2` package, because `solara-assets` reached the PyPI storage limit. [#1269](https://github.com/widgetti/solara/pull/1269)
  `solara-assets2` installs in `share/solara-assets2/cdn` instead of `share/solara/cdn`. If you use that directory directly, for example to serve it with nginx, update the path.
  If you still have `solara-assets` installed, you can safely remove it.

## Version 1.64.1

- Bug Fix: Clicking a download link no longer disconnects the app. [#1253](https://github.com/widgetti/solara/pull/1253)
- Bug Fix: Pages restored by the browser's Back button reload to reconnect to a live kernel. [#1255](https://github.com/widgetti/solara/pull/1255)
- Bug Fix: Safari sessions remain stable on `http://localhost`, while cross-site iframe support stays intact. [#1254](https://github.com/widgetti/solara/pull/1254)
- Bug Fix: The plain loader gives `html` and `body` a viewport height. [#1252](https://github.com/widgetti/solara/pull/1252)
- Bug Fix: Hook validation detects hooks inside comprehensions and generator expressions. [#1257](https://github.com/widgetti/solara/pull/1257)
- Bug Fix: Vue 3 `AppLayout` reserves space for its sidebar and allows wide sidebar content to scroll horizontally. [#1239](https://github.com/widgetti/solara/pull/1239)
- Bug Fix: File browser selections are easier to see in dark mode. [#1246](https://github.com/widgetti/solara/pull/1246)
- Bug Fix: `define_module(dependencies=...)` works on the Solara server for ipyreact and ipyvue modules. [#1244](https://github.com/widgetti/solara/pull/1244)
- Performance: The Starlette server caches compressed static files instead of compressing them on every request. [#1243](https://github.com/widgetti/solara/pull/1243)
  Install `solara[brotli]` to enable Brotli compression; gzip remains the default.
- Packaging: `solara-assets` 1.64.1 is unavailable on PyPI because the project has reached its storage limit.
  The latest available asset package is 1.58.2.
  This blocks installing `solara[assets]==1.64.1` and `solara[all]==1.64.1`.

## Version 1.64.0

- Feature: Packages outside Solara can hot reload the non-Python files they read, such as templates, with `solara.server.reload.watch_file(path, on_change=None)`. Without `on_change`, a change to the file reloads the app, which re-imports the app's own modules but not installed packages. With `on_change`, Solara calls `on_change(path)` and does not reload. It works only in development mode. See [Reloading](/documentation/advanced/reference/reloading). [#1232](https://github.com/widgetti/solara/pull/1232)
- Bug Fix: A `.vue` file reached through a symlink now hot reloads too. A `.vue` change no longer makes the next page load reload all app modules. [#1232](https://github.com/widgetti/solara/pull/1232)
- Bug Fix: Browsers with more than 8kb of cookies can connect again with uvicorn 0.54. Solara's 32kb websocket header limit now also applies to the handshake code that uvicorn 0.54 uses. [#1231](https://github.com/widgetti/solara/pull/1231)
- Bug Fix(pytest-ipywidgets): A snapshot test that finds a difference shows a diff image again, and no longer crashes with pixelmatch 0.4. [#1230](https://github.com/widgetti/solara/pull/1230)
- Packaging: `solara-assets` 1.64.0 is unavailable on PyPI because the project has reached its storage limit.
  The latest available asset package is 1.58.2.

## Version 1.63.1

- Bug Fix: With the starlette server, a page load could deadlock with another kernel's ES module setup. Every user then got no response until a restart. It could happen whenever ipyreact is installed. [#1227](https://github.com/widgetti/solara/pull/1227)
- Bug Fix: With threaded kernels (the default), the test-only kernel eviction route can no longer hang the starlette server. The route is enabled only when `settings.state.test_eviction` is on and the server runs outside production mode. [#1228](https://github.com/widgetti/solara/pull/1228)
- Bug Fix: A reconnect now stops a pending kernel cull at once, also when the cull has not started yet. [#1220](https://github.com/widgetti/solara/pull/1220)
- Bug Fix: Clicking an `IconButton` without `on_click` no longer raises `TypeError`. [#1215](https://github.com/widgetti/solara/pull/1215)
- Bug Fix: `solara.express.histogram` no longer raises `KeyError: 'subtitle'` with newer plotly versions. [#1229](https://github.com/widgetti/solara/pull/1229)
- Bug Fix(pytest-ipywidgets): The `solara_test` fixture leaves the previous test's page first. On a slow machine, that page could reload and abort the next test's page load with `net::ERR_ABORTED`. [#1219](https://github.com/widgetti/solara/pull/1219)
- Bug Fix(pytest-ipywidgets): The `jupyter_server` and `voila_server` fixtures now allow 120 seconds for startup by default, previously 30. A larger `SOLARA_TEST_SERVER_START_TIMEOUT` still wins. Each startup probe now times out after 5 seconds. [#1224](https://github.com/widgetti/solara/pull/1224)
- Behavior: `solara ssg` detects a Python traceback or a live markdown error on the pages it generates. It does not write those pages, reports their URLs, and exits with an error. [#1229](https://github.com/widgetti/solara/pull/1229)
- Packaging: `solara[documentation]` now installs `anywidget`. Plotly 6 and later need it for `FigureWidget`, which `FigurePlotly` uses. [#1229](https://github.com/widgetti/solara/pull/1229)
- Docs: Eight pre-rendered solara.dev pages no longer show a Python traceback, among them the `Title` documentation page. [#1229](https://github.com/widgetti/solara/pull/1229)
- Docs: The ipywidget libraries how-to has an example with anywidget. [#1229](https://github.com/widgetti/solara/pull/1229)
- Docs: The custom storage example no longer raises `KeyError` when a kernel id is reused. [#1223](https://github.com/widgetti/solara/pull/1223)
- Packaging: `solara-assets` 1.63.1 is unavailable on PyPI because the project has reached its storage limit.
  The latest available asset package is 1.58.2.

## Version 1.63.0

- Feature: Allow injecting the Redis client used for state persistence. [#1209](https://github.com/widgetti/solara/pull/1209)
- Bug Fix: Keep a page connected while any of its websockets is open. When the new websocket of a reconnecting page connected before the old one disconnected, the page was marked as disconnected, its kernel could be culled under the open page, and the next disconnect raised "cannot disconnect a page that is in state: DISCONNECTED". [#1210](https://github.com/widgetti/solara/pull/1210)
- Bug Fix: Move a reused kernel to the event loop of its new connection. [#1208](https://github.com/widgetti/solara/pull/1208)
- Bug Fix: The assets proxy never serves a half-written cdn cache file. On a fresh server, several first visitors at once could get a truncated `require.js`, and the page hung on "Loading resources". [#1214](https://github.com/widgetti/solara/pull/1214)
- Performance: Content-hashed static files, including the theme css, are cached forever (immutable). [#1212](https://github.com/widgetti/solara/pull/1212)
- Revert: The reactive subscription lifecycle change from 1.60.3 (#1192) is reverted. [#1211](https://github.com/widgetti/solara/pull/1211)
- Compatibility: CI tests with reacton 1.11.0, in which a state change from another thread never waits for the render lock. Solara still works with reacton 1.9 and later. [#1213](https://github.com/widgetti/solara/pull/1213)
- Packaging: `solara-assets` 1.63.0 is unavailable on PyPI because the project has reached its storage limit.
  The latest available asset package is 1.58.2.

## Version 1.62.1

- Bug Fix: Restore file selection, opening, and directory navigation in file browsers with Vuetify 3. [#1203](https://github.com/widgetti/solara/pull/1203)
- Bug Fix: Build documentation pages with the same widget versions as the production server.
- Packaging: `solara-assets` 1.62.1 remains unavailable on PyPI after an upload failure.
  The project remains at its storage limit, and the latest available asset package is 1.58.2.

## Version 1.62.0

- Feature: Add `FileBrowserMultiple` for selecting multiple files and directories with `Path` values. [#1162](https://github.com/widgetti/solara/pull/1162)
- Bug Fix: Run the router widget lookup once to prevent errors during repeated renders. [#1198](https://github.com/widgetti/solara/pull/1198)
- Bug Fix: Include exception information in error logs so error trackers can group exceptions correctly. [#1198](https://github.com/widgetti/solara/pull/1198)
- Bug Fix: Guard ECharts updates until the chart has initialized. [#1201](https://github.com/widgetti/solara/pull/1201)
- Compatibility: Support AnyIO 4.15 and Plotly 7, including the available Plotly map functions. [#1199](https://github.com/widgetti/solara/pull/1199)
- Packaging: `solara-assets` 1.62.0 is unavailable on PyPI because the project has reached its storage limit.
  The latest available asset package is 1.58.2.

## Version 1.61.0

   * Feature: Support ipyvuetify 3 / Vuetify 3 next to ipyvuetify 1, selected by the installed ipyvuetify version (`solara.util.IPYVUETIFY_V3`). ipyvuetify 3 was a prerelease when this version came out. Since ipyvuetify 3.0.0, `pip install solara` installs ipyvuetify 3. [84b45547](https://github.com/widgetti/solara/commit/84b45547)
   * Feature: Run the unit tests and the integration tests on ipyvuetify 3 in CI. [767c539b](https://github.com/widgetti/solara/commit/767c539b)
   * Bug Fix: Keep the configured theme colors in per-kernel themes. [f819327a](https://github.com/widgetti/solara/commit/f819327a)
   * Bug Fix: `solara.Style` could raise while cleaning up its stylesheet; it now finds the stylesheet by a marker instead of an element id, at the cost of scanning the document's style tags on unmount. [efea3911](https://github.com/widgetti/solara/commit/efea3911)
   * Bug Fix: `DataTableWidget.options` accepts `None` again, and Vuetify 2 keeps its own page size. [d5be79df](https://github.com/widgetti/solara/commit/d5be79df)
   * Bug Fix: The documentation sidebar gave list groups and list items the same id, which Vuetify 3 rejects. [5f900425](https://github.com/widgetti/solara/commit/5f900425)
   * Behavior: The warning alerts in the vaex `DataFrame` cards use `solara.Warning`, so they lose the `prominent` style and the explicit `mdi-alert` icon.
   * Behavior: Markdown conversion is memoized, so executable markdown re-runs only when its source or parser changes.
   * Behavior: KaTeX skips `solara-markdown-output` and `jupyter-widgets`, so math inside live markdown output and inside widgets is no longer typeset.
   * Behavior: `assets/theme.js` is loaded before `assets/custom.js` and its default has the nested Vuetify 3 shape (flat overrides keep working); a `custom.js` that assigns `vuetifyThemes` now wins.
   * Behavior: `main-vuetify.js` is embedded in the page instead of served as a cacheable script, needed for the Jupyter ipypopout page.

## Version 1.60.3

   * Bug Fix: Release reactive subscriptions and kernel-scoped state without restart/close races or deadlocks. [db6eaf64](https://github.com/widgetti/solara/commit/db6eaf64)
   * Bug Fix: Filter `comm_info_request` replies by `target_name` so control comms are not exposed to the widget manager. [9a684a82](https://github.com/widgetti/solara/commit/9a684a82)

## Version 1.60.2

   * Bug Fix: Purge per-kernel subscription residue at kernel close (#1189). [5a1cbbfc](https://github.com/widgetti/solara/commit/5a1cbbfc)

## Version 1.60.1

   * Bug Fix: `task.cancel()` / `task.retry()` during kernel close must not raise. [2cc01de6](https://github.com/widgetti/solara/commit/2cc01de6)
   * Refactor: Give `use_task` a component-scoped result store instead of cleanup code. [491b7650](https://github.com/widgetti/solara/commit/491b7650)

## Version 1.60.0

   * Feature: Synchronous websocket frame writing, opt-in via `SOLARA_SERVER_SYNC_WS_WRITE=true`. Skips the event-loop hop when threads push widget updates, at the cost of blocking the sending thread on socket writes. [cceea3d4](https://github.com/widgetti/solara/commit/cceea3d4)
   * Feature: `gc.freeze()` the startup state so GC cost tracks sessions, not total process size. [84e896bc](https://github.com/widgetti/solara/commit/84e896bc)

## Version 1.59.2

   * Bug Fix: `use_task` leaked a task instance and its result per component mount. [fe832b02](https://github.com/widgetti/solara/commit/fe832b02)
   * Bug Fix: Do not pin a kernel context in `ThreadPoolExecutor` worker threads. [e0bb13fc](https://github.com/widgetti/solara/commit/e0bb13fc)
   * Bug Fix: Deliver cross-thread task cancellation via `call_soon_threadsafe`. [22cdd90b](https://github.com/widgetti/solara/commit/22cdd90b)

## Version 1.59.1

   * Bug Fix: Gzip + immutable CDN caching for both server entrypoints. [01561ad9](https://github.com/widgetti/solara/commit/01561ad9)
   * Bug Fix: Free closed virtual kernels promptly instead of leaving them to the GC. [d1b67bec](https://github.com/widgetti/solara/commit/d1b67bec)
   * Bug Fix (solara-assets): Prune dev artifacts to shrink the wheel from 56 MB to 34 MB. [2efeaa88](https://github.com/widgetti/solara/commit/2efeaa88) (Note: `solara-assets` 1.59.1 is not yet on PyPI — the project has hit PyPI's 10 GB per-project storage cap. `pip install solara-assets==1.59.0` still works.)

## Version 1.59.0

   * Feature: Kernel-aware ES module support for ipyvue. [ee243307](https://github.com/widgetti/solara/commit/ee243307)
   * Bug Fix: Do not log an error when a task finishes after its call loop closed. [d5f8d288](https://github.com/widgetti/solara/commit/d5f8d288)
   * Bug Fix: Root causes of flaky CI tests and swallowed failure output. [287e565f](https://github.com/widgetti/solara/commit/287e565f)
   * Bug Fix: Restructure client reconnect into a supersedable state machine. [37223de1](https://github.com/widgetti/solara/commit/37223de1)
   * Bug Fix: Cache-bust the nodeps nbextension bundles. [091e5bb4](https://github.com/widgetti/solara/commit/091e5bb4)

## Version 1.58.2

   * Bug Fix: Purge stale comms on soft-remount and claim backend key on takeover miss (zombie-kernel fencing) to make state persistence robust against orphaned comms/kernels. [5a7e8767](https://github.com/widgetti/solara/commit/5a7e8767)

## Version 1.58.1

   * Bug Fix: Make ES module (`define_module`) hot reload survive in-place app reload. [c5ab5e36](https://github.com/widgetti/solara/commit/c5ab5e36)

## Version 1.58.0

   * Feature: Opt-in reactive state persistence — survive load-balancer failover without the refresh dialog. Enable with `solara.settings.session.persist = True` (or `SOLARA_SESSION_PERSIST=true`). [489c5573](https://github.com/widgetti/solara/commit/489c5573)
   * Bump `@widgetti/solara-vuetify-app` → 10.1.0 and `@widgetti/solara-vuetify3-app` → 5.1.0 (new `clearStateLocal` in the widget-manager for cleaner soft-remount after reconnect to a fresh kernel).

## Version 1.57.6

   * Bug Fix: Scope reactive lazy-init lock per `(variable, kernel)` instead of one global lock, fixing a possible deadlock when initializers themselves access reactive state. [28b80125](https://github.com/widgetti/solara/commit/28b80125)

## Version 1.57.5

   * Bug Fix: Stop the busy indicator animation while hidden. [b882606c](https://github.com/widgetti/solara/commit/b882606c)
   * Bug Fix: Check for `_create_comm` attribute on comm to support newer ipykernel. [4804a0e4](https://github.com/widgetti/solara/commit/4804a0e4)

## Version 1.57.4

   * Bug Fix: Handle Python 3.12+ `get_event_loop` RuntimeError in `VirtualKernelContext`. [437baab0](https://github.com/widgetti/solara/commit/437baab0)
   * Bug Fix: Don't resolve symlinks when navigating up in `FileBrowser`. [fccfcab2](https://github.com/widgetti/solara/commit/fccfcab2)
   * Bug Fix: Use `lifespan` instead of `on_startup`/`on_shutdown` for Starlette 1.0 compatibility. [1a19f8a2](https://github.com/widgetti/solara/commit/1a19f8a2)

## Version 1.57.3

   * Bug Fix: Detect conditional hook usage when hook is used as a decorator. [71e34b8f](https://github.com/widgetti/solara/commit/71e34b8f)

## Version 1.57.2

   * Security Fix: Ensure proper path boundary check in `path_is_child_of` to prevent path traversal (CVE-2026-24008). [a2222216](https://github.com/widgetti/solara/commit/a2222216)
   * Bug Fix: Memory leak in `AutoSubscribeContextManager` and `Context`. [ef99f18a](https://github.com/widgetti/solara/commit/ef99f18a)

## Version 1.57.1

   * Bug Fix: Support Altair 6+ Vega-Lite MIME types in `FigureAltair`. [724c01c8](https://github.com/widgetti/solara/commit/724c01c8)

## Version 1.57.0

   * Feature: Add `watch` option to `FileBrowser` for automatic file change detection. [a0c75202](https://github.com/widgetti/solara/commit/a0c75202)
   * Bug Fix: Prevent `FileBrowser` from using relative paths for directory sync. [7be73e88](https://github.com/widgetti/solara/commit/7be73e88)

## Version 1.56.0

   * Feature: On disconnect and reconnect, force a page reload. [8d6fb2f1](https://github.com/widgetti/solara/commit/8d6fb2f1)
   * Feature: Allow `data` function in `FileDownload` to be a coroutine. [a395f090](https://github.com/widgetti/solara/commit/a395f090)
   * Breaking change: Drop Python 3.7 support. [abd9400d](https://github.com/widgetti/solara/commit/abd9400d)

## Version 1.55.1

   * Bug Fix: False positive for returns in async defs for hook use validation. [67381dc6](https://github.com/widgetti/solara/commit/67381dc6)

## Version 1.55.0

   * Feature: Allows tasks to have their own kernel context. [3a97835a](https://github.com/widgetti/solara/commit/3a97835a)
   * Bug Fix: Python 3.14 compatibility - fix RuntimeError in BaseSettings iteration. [4bf31d5a](https://github.com/widgetti/solara/commit/4bf31d5a)

## Version 1.54.0

   * Feature: Use different port in `pytest-ipywidgets` for different workers in `pytest-xdist`. [7e924e21](https://github.com/widgetti/solara/commit/7e924e21)

## Version 1.53.0

   * Feature: With `--log-level=info` we can see where a reactive variable was set. [771df82f](https://github.com/widgetti/solara/commit/771df82f)
   * Bug Fix: Hash and search were flipped, causing strange URLs/locations. [375fd9ba](https://github.com/widgetti/solara/commit/375fd9ba)

## Version 1.52.0

   * Feature: In Vue template, support both `event_foo` and `foo` to avoid LLM confusion. [3ba93278](https://github.com/widgetti/solara/commit/3ba93278)
   * Feature: Allow custom serializers in Vue components. [cd1beabb](https://github.com/widgetti/solara/commit/cd1beabb)
   * Bug Fix: Exclude breaking ipykernel releases. [9858c013](https://github.com/widgetti/solara/commit/9858c013)
   * Bug Fix: Support modern versions of uvicorn. [ce2abebd](https://github.com/widgetti/solara/commit/ce2abebd)

## Version 1.51.1

   * Bug Fix: Enhance thread init patching to handle latest anyio (4.10.0) which may not populate name field properly. [93f78c6f](https://github.com/widgetti/solara/commit/93f78c6f)

## Version 1.51.0

   * Feature: Configure the initial title before the app runs/loads. [4515a8c3](https://github.com/widgetti/solara/commit/4515a8c3)
   * Bug Fix: Do not crash on `use_close_menu`. [d0032943](https://github.com/widgetti/solara/commit/d0032943)

## Version 1.50.1

   * Bug Fix: `FileBrowser` could go two directories up if ".." was selected. [68e99e58](https://github.com/widgetti/solara/commit/68e99e58)
   * Bug Fix: Tornado async gives no issues with event loops. [6706f6ed](https://github.com/widgetti/solara/commit/6706f6ed)

## Version 1.50.0

   * Feature: Support `Optional[str]` / optional for `InputText`. [814a8a6c](https://github.com/widgetti/solara/commit/814a8a6c)
   * Feature: Give more control over the underlying Vuetify text input. [c5b47a84](https://github.com/widgetti/solara/commit/c5b47a84)
   * Bug Fix: Sanitize infinite values in `/resourcez` JSON response. [6aacbff4](https://github.com/widgetti/solara/commit/6aacbff4)

## Version 1.49.0

   * Feature: Control selected file or directory externally in `FileBrowser`. [73a26dde](https://github.com/widgetti/solara/commit/73a26dde)
   * Feature: Support relative paths in `FileBrowser`. [4b172244](https://github.com/widgetti/solara/commit/4b172244)

## Version 1.48.0

   * Feature: Expose `col_num` and `row_height` options for `GridLayout`. [8f40eeb5](https://github.com/widgetti/solara/commit/8f40eeb5)
   * Feature: Warn if task is being called from a component. [e454b953](https://github.com/widgetti/solara/commit/e454b953)
   * Bug Fix: Decrease `chunk_size` for `FileDrop` to 1MB to avoid Modal max 2MB limit. [fa65d5a1](https://github.com/widgetti/solara/commit/fa65d5a1)
   * Bug Fix: Resolve logger warnings. [#1059](https://github.com/widgetti/solara/pull/1059)
   * Bug Fix: A `use_task` with `dependencies=None` (user called) can have arguments. [da2f8cfe](https://github.com/widgetti/solara/commit/da2f8cfe)

## Version 1.47.0

   * Feature: Add `on_layer_updated` to `GridLayout`. [1163b89d](https://github.com/widgetti/solara/commit/1163b89d)
   * Bug Fix: Classes were not applied to `ColumnsResponsive` when `wrap` was `False`. [ce879dad](https://github.com/widgetti/solara/commit/ce879dad)
   * Bug Fix: Tasks did not have a stable key, causing hot reloads to miss values. [e1567f9d](https://github.com/widgetti/solara/commit/e1567f9d)
   * Bug Fix: Re-run app on hot reload before running `on_kernel_start` callbacks. [cf4f5c1a](https://github.com/widgetti/solara/commit/cf4f5c1a)
   * Bug Fix: Display port in runtime error when server is running. [cafe757c](https://github.com/widgetti/solara/commit/cafe757c)

## Version 1.46.0

   * Feature: When tasks fail to set results, handle it gracefully. [e6c1ce07](https://github.com/widgetti/solara/commit/e6c1ce07)
   * Bug Fix: Follow ASGI spec and also check if text or bytes are `None` (Modal fix). [396c58ac](https://github.com/widgetti/solara/commit/396c58ac)
   * Bug Fix: Make task threads daemon, so the Solara server can stop when tasks are running. [da346063](https://github.com/widgetti/solara/commit/da346063)

## Version 1.45.0

   * Bug Fix: Correctly handle expected websocket errors instead of logging them. [#1013](https://github.com/widgetti/solara/pull/1013)
   * Bug Fix: Ensure component re-renders correctly when a reactive variable is updated from another thread during rendering. [#1030](https://github.com/widgetti/solara/pull/1030)
   * Bug Fix: Allow calling async tasks from within threaded tasks. [#1029](https://github.com/widgetti/solara/pull/1029)
   * Bug Fix: Replace deprecated `use_side_effect` calls with `use_effect`. [#1026](https://github.com/widgetti/solara/pull/1026)
   * Bug Fix(pytest-ipywidgets): Support `pytest-playwright` version 0.7.0. [#1006](https://github.com/widgetti/solara/pull/1006)
   * Docs: Ensure Twitter/OpenGraph meta tags are present on documentation pages. [#998](https://github.com/widgetti/solara/pull/998)
   * Breaking change: Drop support for Python 3.6 due to CI runner deprecation. [#1032](https://github.com/widgetti/solara/pull/1032)

## Version 1.44.0

   * Feature: Separate `disable_send` and `disable_input` to allow typing but not sending or vice versa for the `ChatInput` component. [86fc2ad](https://github.com/widgetti/solara/commit/86fc2ad88a89ffe134eaa6700a8c416bcab036b4).
   * Feature: Support `autofocus` for the `ChatInput` component. [31dad76](https://github.com/widgetti/solara/commit/31dad767c15e3671e610fcba5ae2b124bb0b5220).
   * Feature: Allow websocket messages to be sent from main thread. [#953](https://github.com/widgetti/solara/pull/953).
   * Bug Fix: Typing for `memoize`'s `key` was incorrect. [#959](https://github.com/widgetti/solara/pull/959).
   * Bug Fix: Using `get_ipython` outside Solara's virtual kernels after importing Solara would return `None`. [#990](https://github.com/widgetti/solara/pull/990).
   * Bug Fix: Solara lab components (and perhaps others) didn't work when used in Jupyter contexts. [#981](https://github.com/widgetti/solara/pull/981).
   * Bug Fix: Threaded and async tasks behaving differently when cancelling. [5fe30dc](https://github.com/widgetti/solara/commit/5fe30dc27fe99ee056f3a046c0942386b181d00f).
   * Bug Fix: Fixes to handling context for reactive variable subscription / event handling. [06f1670](https://github.com/widgetti/solara/commit/06f1670bc918231897d4e5dcb00374711fc83464), [4ff39c5](https://github.com/widgetti/solara/commit/4ff39c5647057db53788c925139a710ab045897b).
   * Bug Fix: Running a Solara app under FastAPI / Starlette was broken. [133e2ca](https://github.com/widgetti/solara/commit/133e2cab13efe4277f98305cdba412c08b47936f).
   * Bug Fix: Allow reactive variables to be set from outside kernel context. [#952](https://github.com/widgetti/solara/pull/952).
   * Bug Fix: Do not ignore all errors on websocket disconnect. [1f6d98e](https://github.com/widgetti/solara/commit/1f6d98e2b5233116cc617cf7d9019d2748ba251d).
   * Bug Fix: Enable `dense` option for SelectMultiple. [#939](https://github.com/widgetti/solara/pull/939).

## Version 1.43.0
   * Feature: Time picker component. [#654](https://github.com/widgetti/solara/pull/654).
   * Feature: Make the default container of sibling components configurable. By default the setting remains the same (using `solara.Column`), but will default to `reacton.Fragment` in Solara 2.0 (see [the roadmap](/roadmap)). Can be changed by setting the `SOLARA_DEFAULT_CONTAINER` environmental variable to the name of a component (e.g. `"Column"`). [#928](https://github.com/widgetti/solara/pull/928).
   * Feature: Do not allow reactive to be used in boolean comparisons. This feature is turned off by default, and can be enabled by setting the `SOLARA_ALLOW_REACTIVE_BOOLEAN=1` environmental variable. This feature will be enabled by default starting in Solara 2.0, see [the roadmap](/roadmap). [#846](https://github.com/widgetti/solara/pull/846).
   * Feature: Use index for row names of pandas dataframes. [#613](https://github.com/widgetti/solara/pull/613).
   * Feature: Support setting `http_only` for Solara session cookie. [#876](https://github.com/widgetti/solara/pull/876).
   * Feature: Allow disabling notebook extensions. [#842](https://github.com/widgetti/solara/pull/842).
   * Feature: `custom_exceptions` is now defined in `FakeIPython`. [#839](https://github.com/widgetti/solara/pull/839).
   * Bug Fix: `InputDate` would not accept values if format was changed. [#933](https://github.com/widgetti/solara/pull/933).
   * Bug Fix: Close kernels when ASGI/Starlette server is shut down. [#930](https://github.com/widgetti/solara/pull/930).
   * Bug Fix: Avoid and test for the existence of memory leaks. [#377](https://github.com/widgetti/solara/pull/377).
   * Bug Fix: `send_text` sent bytes instead of string. [637a77f](https://github.com/widgetti/solara/commit/637a77f2539ee68555cf998313aee62cde802579).
   * Bug Fix: Avoid solara run hanging because of PyPI version request. [#855](https://github.com/widgetti/solara/pull/855).
   * Bug Fix: Catch exceptions raised by startlette on websocket send failure. [7e50ee7](https://github.com/widgetti/solara/commit/7e50ee7edb7a36644b02d9d80ae91e1ac292975e).
   * Bug Fix: Numpy scalars were erroneously converted to a string instead of a number. [cffccca](https://github.com/widgetti/solara/commit/cffccca500c36e21357323168b73ddd716071885).
   * Bug Fix: Failing websocket.send calls would suppress all errors. [51cbfa9](https://github.com/widgetti/solara/commit/51cbfa970d42e5ff2c2b25de268e951677013467).

## Version 1.42.0
   * Feature: Mutation detection is now available under the `SOLARA_STORAGE_MUTATION_DETECTION` environmental variable. [#595](https://github.com/widgetti/solara/pull/595).
   * Feature: Autofocusing text inputs is now supported. [#788](https://github.com/widgetti/solara/pull/788).
   * Feature: Custom colours are now supported for the Solara loading spinner. [#858](https://github.com/widgetti/solara/pull/858)
   * Bug Fix: Echarts responsive size is now properly supported. [#273](https://github.com/widgetti/solara/pull/273).
   * Bug Fix: Some version checks would prevent Solara from starting. [#904](https://github.com/widgetti/solara/pull/904).
   * Bug Fix: Solara apps running in qt mode (`--qt`) should now always work correctly. [#856](https://github.com/widgetti/solara/pull/856).
   * Bug Fix: Hot reloading of files outside working directory would crash app. [069a205](https://github.com/widgetti/solara/commit/069a205c88a8cbcb0b0ca23f4d56889c8ad6134a) and [#869](https://github.com/widgetti/solara/pull/869).

## Version 1.41.0
   * Feature: Support automatic resizing of Altair (Vega-Lite) figures. [#833](https://github.com/widgetti/solara/pull/833).
   * Feature (Experimental): Support running Solara applications as standalone QT apps. [#835](https://github.com/widgetti/solara/pull/835).
   * Feature: Add option to hide "This website runs on Solara"-banner. [#836](https://github.com/widgetti/solara/pull/836).
   * Feature: Support navigating to hashes. [#814](https://github.com/widgetti/solara/pull/814).
   * Bug Fix: Chunks and assets in nbextensions would fail to load. [9efe26c](https://github.com/widgetti/solara/commit/9efe26cbe00210163a6e8ef251ebfe50ca87fce2).
   * Bug Fix: Vue widget decorator now always uses absolute paths. [#826](https://github.com/widgetti/solara/pull/826).

## Version 1.40.0
   * Feature: In Jupyter Notebook and Lab, Solara (server) now renders the [ipypopout](https://github.com/widgetti/ipypopout) window instead of Voila [#805](render ipypopout content in jupyter notebook and lab)
   * Feature: Support styling input field of [ChatInput component](https://solara.dev/documentation/components/lab/chat). [#800](https://github.com/widgetti/solara/pull/800).
   * Feature: [InputTextArea component](https://solara.dev/documentation/components/input/input) for multi line text input. [#801](https://github.com/widgetti/solara/pull/801). Contributed by [Alonso Silva](https://github.com/alonsosilvaallende)
   * Bug Fix: Markdown links triggered a JavaScript error. [#765](https://github.com/widgetti/solara/pull/765)

## Version 1.39.0

   * Feature: Add option to start Solara server on a random unused port (using `--port=0`). [#762](https://github.com/widgetti/solara/pull/762)
   * Bug Fix: Extension checking for e.g. ipyleaflet now work correctly on Amazon SageMaker Studio Lab. [#757](https://github.com/widgetti/solara/pull/757)
   * Bug Fix: Various solara components should now work correctly in notebooks viewed on vscode, colab and voila. [#763](https://github.com/widgetti/solara/pull/763)

## Version 1.38.0

   * Feature: We detect and warn when there are possible reverse proxy or uvicorn misconfigurations. [#745](https://github.com/widgetti/solara/pull/745)
   * Bug Fix: Auth redirect did not respect SOLARA_BASE_URL. [#747](https://github.com/widgetti/solara/pull/747)
   * Bug Fix: Support for `websockets >= 13.0` and large cookies. [#751](https://github.com/widgetti/solara/pull/751)
   * Bug Fix: Windows support was broken from version 1.35.0 to 1.37.2. This went undetected due to a CI configuration error. [#712](https://github.com/widgetti/solara/pull/712) [#739](https://github.com/widgetti/solara/pull/739)

## Version 1.37.2

   * Bug Fix: If matplotlib was imported before solara, we did not set the backend, now we do. [#741](https://github.com/widgetti/solara/pull/741)

## Version 1.37.1

   * Bug Fix: The newly introduced hooks validator could emit a warning on certain call syntax. This can fail CI pipelines that do now allow warnings [c7c3b6a](https://github.com/widgetti/solara/commit/c7c3b6ab2929c4da1ffc3ab8e2e423cf0cfa7567).

## Version 1.37.0

   * Feature: We now check if a component follows the rules of hooks https://solara.dev/documentation/advanced/understanding/rules-of-hooks [#706](https://github.com/widgetti/solara/pull/706)

      Use SOLARA_CHECK_HOOKS=off to disable this check in case this gives unexpected issues, [and please open an issue](https://github.com/widgetti/solara/issues/new).
   * Fix: solara-server skips directories when reading extensions which might cause a startup failure otherwise [#715](https://github.com/widgetti/solara/pull/715)

## Version 1.36.0
   * Feature: Provide a jupyter-widgets-popout-container css class on body for doing specific styling in combination with ipypoout [85c1899](https://github.com/widgetti/solara/commit/85c189919a42b2590558d9713fc3a2440f46b7c0)

## Version 1.35.1

   * Bug Fix: Vulnerability which allowed for accessing any file on the system. [CVE-2024-39903](https://nvd.nist.gov/vuln/detail/CVE-2024-39903)
     [391e212](https://github.com/widgetti/solara/commit/391e2124a502622fe7a04321a540af6f252d8d4b).
   * Bug Fix: On windows we now read all text files (like CSS) with utf8 encoding by default [681f69b](https://github.com/widgetti/solara/commit/681f69b7779da2bd3586d6e9fd0b21d36e6fb124)


## Version 1.35.0

   * Feature: On slower systems, pytest-ipywidgets could time out when connecting to the app, `PYTEST_IPYWIDGETS_SOLARA_APP_WAIT_TIMEOUT` can be set to increase the timeout. [c302caf](https://github.com/widgetti/solara/commit/c302caf520b6bd4825f4104ac4d629b1d9543607) and [Our testing docs](https://solara.dev/documentation/advanced/howto/testing).
   * Bug Fix: The sidebar container did not have `height: 100%` set, causing the sidebar to not fill the entire height of the page. [5358f0f](https://github.com/widgetti/solara/commit/5358f0f1b8582422041bfc6553e6d95e103a9aa9)
   * Bug Fix: Vulnerability which allowed for accessing any file on the system. [CVE-2024-39903](https://nvd.nist.gov/vuln/detail/CVE-2024-39903)
     [391e212](https://github.com/widgetti/solara/commit/391e2124a502622fe7a04321a540af6f252d8d4b). A follow up fix was need for this in 1.35.1, we recommend upgrading to that version.
   * Bug Fix: Allow the FileBrowser to navigate to the root on Windows [707](https://github.com/widgetti/solara/pull/707) - Contributed by Jochem Smit.

## Version 1.34.1

   * Bug Fix: Using `SOLARA_ASSETS_PROXY=False` (default on [py.cafe](https://py.cafe)) would break grid layout. [#705](https://github.com/widgetti/solara/pull/705)
   * Bug Fix: Hot reload work in more situations on Linux. [#702](https://github.com/widgetti/solara/pull/702)


## Version 1.34.0

   * Feature: Enhancements for Solara `InputDate` and `InputDateRange` components [#672](https://github.com/widgetti/solara/pull/672):
      * Limiting allowed dates with `min_date` and `max_date` arguments.
      * Monthly granularity with `date_picker_type="month"`.
      * `InputDateRange` selection can be sorted in ascending order with `sort` argument.
   * Bug Fix: Typo in `solara.Tooltip`. [#695](https://github.com/widgetti/solara/pull/695)
   * Bug Fix: `ipywidgets.Accordion` content was not hidden when closed. [#694](https://github.com/widgetti/solara/pull/694)
   * Bug Fix: `solara.Tooltip` would break any functionality in it's children that relied on the `blur`, `keydown`, or `focus` events. [#696](https://github.com/widgetti/solara/pull/696)
   * Bug Fix: Raise an error instead of showing a custom page on 404. Enables custom 404 pages in Solara apps. [#670](https://github.com/widgetti/solara/pull/670)
   * Bug Fix: Prevent broken installation by restricting Numpy version. [#687](https://github.com/widgetti/solara/pull/687) and [`286e196`](https://github.com/widgetti/solara/commit/286e196ee990af814768d0612b98b5138f5ceb51).

## Version 1.33.0

### Details

   * Feature: Add support for `color` argument to `solara.Switch`. [#658](https://github.com/widgetti/solara/pull/658)
   * Bug Fix: Support `define` for ES Modules when running with virtual kernel. [#668](https://github.com/widgetti/solara/pull/668)
   * Bug Fix: Typo in `NameError` message. [#666](https://github.com/widgetti/solara/pull/666)
   * Bug Fix: Show `solara.AppBar` when navigation tabs are the only child. [#656](https://github.com/widgetti/solara/pull/656)
   * Bug Fix: PermissionError for nbextensions on startup in `solara>=1.29`. [#648](https://github.com/widgetti/solara/pull/648)

## Version 1.32.2

### Details

   * Bug Fix: Theme change not behaving correctly for `solara.Markdown` and `ipywidgets`. [#636](https://github.com/widgetti/solara/pull/636)


## Version 1.32.1

### Details

   * Bug Fix: `solara.display` not working when running a solara server in production mode, or when running a Solara app with flask. [#622](https://github.com/widgetti/solara/pull/622)
   * Bug Fix: `solara.Markdown` would raise a `NameError` if `pymdown-extensions` was not installed. [#621](https://github.com/widgetti/solara/pull/621)


## Version 1.32.0

### Details

   * Feature: Support for multiple custom asset locations. [#602](https://github.com/widgetti/solara/pull/602)
   * Refactor: Improve API for working with third-party dataframes. [#600](https://github.com/widgetti/solara/pull/600)
   * Bug Fix: Give task results more unique keys. [#609](https://github.com/widgetti/solara/pull/609)
   * Bug Fix: Avoid closing kernel multiple times. [e5ca67b](https://github.com/widgetti/solara/commit/e5ca67b6be46a8d236cc127cc06068702aa40754)
   * Bug Fix: Make `page_close` beacon thread safe. [2501c83](https://github.com/widgetti/solara/commit/2501c83f135bc342ed9845198f7aff3bdcf09bc0)
   * Bug Fix: Viewing embedded Solara application in fullscreen could cause a Reacton error. [#603](https://github.com/widgetti/solara/pull/603)
   * Bug Fix: Remove fade when navigation is done from a thread/task. [#594](https://github.com/widgetti/solara/pull/594)
   * Bug Fix: Support Pydantic 1 and 2 in reactive variables. [#601](https://github.com/widgetti/solara/pull/601)

## Version 1.31

We changed solara from a single package into multiple packages.

The `solara` package is a meta package that installs all the necessary dependencies to get started with Solara. By default, we install:

  * [`pip install "solara-ui[all]"`](https://pypi.org/project/solara-ui)
  * [`pip install "solara-server[starlette,dev]"`](https://pypi.org/project/solara-ui)

Notebook users can simply install `solara-ui` if they do not need the solara-server. Read our [installation guide](https://solara.dev/documentation/getting_started/installing) for more information.

## Version 1.30.1

### Details

   * Bug Fix: Serialization error from attempt to serialize default event handles in `component_vue`. [793cbb1](https://github.com/widgetti/solara/commit/793cbb19d8c361490b7e0b1e436a3e9ef3acea71)
   * Bug Fix: `on_kernel_start` callback cleanups could have been triggered multiple times. [4b75ca9](https://github.com/widgetti/solara/commit/4b75ca934f4e905a3592911bfca6657e491d1425)
   * Bug Fix: Autorender did not render child routes. [#575](https://github.com/widgetti/solara/pull/575)


## Version 1.30.0

### Details

   * Feature: Multiple file support for `FileDrop`. [#562](https://github.com/widgetti/solara/pull/562)
   * Feature: Solara server is now compatible with Pyodide (threads are combined if they cannot be used). [#569](https://github.com/widgetti/solara/pull/569)
   * Bug Fix: Nested Vuetify apps were not displayed correctly. [#570](https://github.com/widgetti/solara/pull/570)
   * Bug Fix: `on_kernel_start` callbacks were accumulating on hot reload. [#556](https://github.com/widgetti/solara/pull/556)
   * Bug Fix: ES Modules were being loaded multiple times on hot reload. [#559](https://github.com/widgetti/solara/pull/559)
   * Bug Fix: Theme CSS was not loaded when `rootPath` was non-trivial. [829946c](https://github.com/widgetti/solara/commit/829946c4bf47a2ea78d783bb500faaab93b2549b)
   * Fix: `Route.component` is now rendered, instead of the internal `RenderPage` component. [#555](https://github.com/widgetti/solara/pull/555)
   * Fix: `Route.layout` now allows for layouts to be used when defining routes manually. [#554](https://github.com/widgetti/solara/pull/554)
   * Fix: Allow custom command like arguments that can be parsed by the application. [#558](https://github.com/widgetti/solara/pull/558)


## Version 1.29.1

### Details

   * Bug Fix: Solara installation failing when using [pixi](https://pixi.sh/latest/). [#553](https://github.com/widgetti/solara/pull/553)

## Version 1.29.0

<video width="80%" controls>
   <source src="https://solara-assets.s3.us-east-2.amazonaws.com/videos/solara-1.29-drawdata-na.mp4" type="video/mp4" >
</video>


### Highlights

  * Feature: Improved matplotlib support (pylab interface, display support) making it work more similar as in Jupyter. [#540](https://github.com/widgetti/solara/pull/540)
  * Feature: [use_dark_effective](https://solara.dev/api/use_dark_effective) to get the effective dark mode of the app, making it easier to support dark mode on the Python side [#551](https://github.com/widgetti/solara/pull/551).


### Details

   * Feature: [`/resourcez` endpoint](https://solara.dev/docs/understanding/solara-server) to get server resource statistics [#547](https://github.com/widgetti/solara/pull/547).
   * Bug fix: router.push to external links should not use history, allowing navigation to external links [11c6094](https://github.com/widgetti/solara/commit/11c6094f3c47528d40f8be951c1d322e454f98ea).
   * Bug fix: After upgrading widgets, solara server would still use the previous version due to browser cache [#523](https://github.com/widgetti/solara/pull/523).
   * Bug fix: [The example todo app](https://solara.dev/examples/utilities/todo) would not work because Ref(..) did not work in combination with use_reactive [#544](https://github.com/widgetti/solara/pull/544).

## Version 1.28.0

<video width="80%" controls>
   <source src="https://dxhl76zpt6fap.cloudfront.net/videos/solara-theme.mp4"  type="video/mp4" >
</video>

### Highlight

   * Feature: [Theming support](https://solara.dev/api/theming), including dark theme and auto-detection of device preference [#494](https://github.com/widgetti/solara/pull/494).

### Details

   * Feature: Support for [ES modules](https://developer.mozilla.org/en-US/docs/Web/JavaScript/Guide/Modules) using [ipyReact](https://github.com/widgetti/ipyreact)
      [#516](https://github.com/widgetti/solara/pull/516).
   * Feature: Support for [Polars](https://pola.rs/) dataframes in `solara.DataFrame` [#195](https://github.com/widgetti/solara/pull/195)
   * Bug Fix: User reactive variables sometimes taking on the value of a solara builtin one (issue [#510](https://github.com/widgetti/solara/issues/510))
      [#514](https://github.com/widgetti/solara/pull/514)
   * Bug Fix: An extra scrollbar sometimes appearing when no `AppBar` or `SideBar` was present on the page [#477](https://github.com/widgetti/solara/pull/477)
   * Bug Fix: The browser main scrollbar being present on pages with no scrolling enabled [#518](https://github.com/widgetti/solara/pull/518)

## Version 1.27.0


<video width="80%" controls>
   <source src=https://dxhl76zpt6fap.cloudfront.net/videos/solara-tasks.mp4  type="video/mp4" >
</video>

### Highlight

   * Feature: [Task support](https://solara.dev/api/task). Lets you run code in the background, with the UI available to the user. This is useful for long running tasks, like downloading data or processing data [#461](https://github.com/widgetti/solara/pull/461).
   * Feature: Provide access to [cookies and request headers](https://solara.dev/api/cookies_headers) [#501](https://github.com/widgetti/solara/pull/501)
   * Refactor: Replace MathJax with KaTeX for faster math rendering and a lighter package [#483](https://github.com/widgetti/solara/pull/483)

## Version 1.26.0

### Demo of @solara.lab.computed with

<video width="80%" controls>
   <source src="https://github.com/widgetti/solara/assets/5592797/daf21bb0-ce94-4d5e-9ebb-339ea768b3ac" type="video/mp4" >
</video>

### Highlight

   * Feature: [computed reactive variables](https://solara.dev/api/computed) which use the return value of the function. The value will be updated when any of the reactive variables used in the function [#455](https://github.com/widgetti/solara/pull/455).

### Details

   * Feature: on_kernel_start triggers callback on virtual kernel start [#471](https://github.com/widgetti/solara/pull/471).
   * Bug fix: Altair works in VSCode and Google Colab [#488](https://github.com/widgetti/solara/pull/488).
   * Feature: get_kernel_id and get_session_id for custom storage [#452](https://github.com/widgetti/solara/pull/452).
   * Bug fix: Mermaid and Math rendering in Jupyter Lab and VSCode [#480](https://github.com/widgetti/solara/pull/480).

## Version 1.25.1

### Details

* Performance: Removed unnecessary CSS and JS.
* Performance: Quality of Life - JS and CSS resources automatically reloaded on version change.
* Bug fix: overlay disabling navigation for display width < 960px.


## Version 1.25.0


### Demo of a Chat GPT interface with medical 3d visualization

<video width="80%" controls>
   <source src="https://github.com/widgetti/solara/assets/1765949/ca149ab5-0bd3-4eea-9736-08e1e0b06771" type="video/mp4" >
</video>




### Highlight

 * Feature: Chat interface components for chatbots, chatrooms or conversational elements in your dashboards or apps [#384](https://github.com/widgetti/solara/pull/384)

### Details

 * Performance: Under starlette, we throttle sending websocket messages to get better performance, this is experimental and can be enabled by setting the
   environment variable `SOLARA_EXPERIMENTAL_PERFORMANCE=1` [#400](https://github.com/widgetti/solara/pull/400)
 * Performance: Reuse the jinja environment when rendering templates (this also saves memory).

## Version 1.24.0

### Demo of CSS hot reloading

<video width="80%" controls>
   <source src="https://github.com/widgetti/solara/assets/1765949/3a15b8fa-f38e-4376-ad05-330593d98de8" type="video/mp4" >
</video>


### Highlight

 * Feature: Hot reloading of css file used with Style components [#396](https://github.com/widgetti/solara/pull/396)
 * Bug fix: display() did not work in threads [#398](https://github.com/widgetti/solara/pull/398)
 * Bug fix: Support home directory on Windows.


### Details

 * Bug fix: Do not trigger re-render due to unneeded state in context [#386](https://github.com/widgetti/solara/pull/386)
 * Feature: Show number of widgets created and close when using --timing [#387](https://github.com/widgetti/solara/pull/387)


## Version 1.23.0

### Demo app 'TimeTrekker'

<video width="80%" controls>
   <source src="https://github.com/widgetti/solara/assets/1765949/17598728-0678-495b-955a-965ce9283200" type="video/mp4" >
</video>

### Demo app 'Wanderlust'

<video width="80%" controls>
   <source src="https://github.com/widgetti/wanderlust/assets/1765949/fe3db611-4f46-4ca3-b4c2-ace6d2b1493b" type="video/mp4" >
</video>


### Highlights

 * Feature: Solara now has a production mode (enabled by passing in `--production`) which will load optimized CSS and JS and disable hot reloading.
    Our [Solara server](https://solara.dev/documentation/advanced/understanding/solara-server) page contains more information about it. If you used `--reload` or
    `--dev` before you can now use the `-a/--auto-restart` flat. The `--dev` and `--reload` flags are kept for backwards compatibility.
 * Feature: All `Input` components expose the `style` and `classes` arguments for custom styling.
 * Feature: New component: [`InputDate` and `InputDateRange`](https://solara.dev/api/input_date) which use a datepicker in a menu. (#326)
 * Feature: The AppLayout component exposes the `style` and `classes` argument for custom styling: [#367](https://github.com/widgetti/solara/pull/367)
 * Feature: Initial support for ipyvue and ipyvuetify v3: [#364](https://github.com/widgetti/solara/pull/364)
 * Feature: The `InputText` now takes an `update_events` on argument for custom key combination. This also allows to opt-out of the 'blur' event triggering an on_value: [#376](https://github.com/widgetti/solara/pull/376)
 * Bug fix: When using a Sidebar or AppBar we would previously render the main `Page` component twice, this does not happen anymore: [#366](https://github.com/widgetti/solara/pull/366)
 * Documentation: Added a "Jupyter dashboard tutorial" part 1.
 * Documentation: Added documentation for [`use_effect`](https://solara.dev/api/use_effect), [`use_memo`](https://solara.dev/api/use_effect), and improved the documentation of [`use_thread`](https://solara.dev/api/use_thread).
 * Example: Added an [AI tokenizer app example](https://solara.dev/examples/ai/tokenizer)
 * Showcase: Added a reproduction of the [OpenAI Wanderlust app](https://solara.dev/showcase) to our showcases.


### Details

 * Feature: Menu supports use_activator_width argument, which can be set to false to not have the menu popup be the same with as the activator which is useful for fixed width components such as a date picker.
 * Feature:
 * Bug fix: Menu component avoids an extra div around the activator to not interfere with the layout: [#345](https://github.com/widgetti/solara/pull/345)
 * Bug fix: Menu could be closed or opened on a re-render.
 * Bug fix: Solara server failed to start in Docker when $HOME is not set or not writable.
 * Bug fix: Solara server should only try to watch files that exists for hot reloading: [#356](https://github.com/widgetti/solara/pull/356)
 * Bug fix: A ToggleButtons component using Buttons with `value=None` would cast it to a string (i.e. `value="None"`) : [#369](https://github.com/widgetti/solara/pull/369)
 * Bug fix: PyTest based tests using vue_component_registry would fail outside of solara context, tests should run normally now.
 * Bug fix: Our monkeypatched Output widget would raise an exception when `get_ipython` returns None such as in pytest based testing.
 * Bug fix: A custom `Layout` component was ignored when running solara as a module: [#368](https://github.com/widgetti/solara/pull/368)
 * Bug fix: A custom title was ignored when running solara as a script.
 * Bug fix: When a child component would overrwrite a meta tags, it now overwrites it.
 * Bug fix: do not use excessive memory when rendering markdown: [#382](https://github.com/widgetti/solara/pull/382)
