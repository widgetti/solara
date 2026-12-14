import contextlib
import inspect
import json
import logging
import os
import shlex
import subprocess
import sys
import textwrap
import threading
import typing
import tempfile
import urllib.parse
import uuid
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Dict, Generator, List, Union, cast

import ipywidgets as widgets
import pytest
import requests
from IPython.display import display

import solara.server.app
import solara.server.kernel_context
import solara.server.server
import solara.server.settings
from solara.server import reload
from solara.server.starlette import ServerStarlette
from solara.server.threaded import SERVER_START_TIMEOUT, ServerBase

if typing.TYPE_CHECKING:
    import playwright.sync_api


logger = logging.getLogger("solara.pytest_plugin")


# support for pytest-xdist
worker = os.environ.get("PYTEST_XDIST_WORKER", "gw0")
# +100 so we do not interfere with the solara integration tests, and 10 ports per worker id, since
# each worker can run a solara, jupyter and voila server (+1 spacing would make workers collide)
TEST_PORT_START = int(os.environ.get("PORT", "18765")) + int(worker[2:]) * 10 + 100

TEST_HOST = solara.server.settings.main.host
TIMEOUT = float(os.environ.get("SOLARA_PW_TIMEOUT", "18"))
PYTEST_IPYWIDGETS_SOLARA_APP_WAIT_TIMEOUT = int(os.environ.get("PYTEST_IPYWIDGETS_SOLARA_APP_WAIT_TIMEOUT", "10"))
runners = os.environ.get("SOLARA_TEST_RUNNERS", "solara,voila,jupyter_lab,jupyter_notebook").split(",")


@pytest.fixture(scope="session")
def solara_server(pytestconfig: Any, request):
    port = pytestconfig.getoption("--solara-port")
    host = pytestconfig.getoption("--solara-host")
    webserver = ServerStarlette(port, host)

    try:
        webserver.serve_threaded()
        webserver.wait_until_serving()
        yield webserver
    finally:
        webserver.stop_serving()


try:
    from pytest_playwright.pytest_playwright import connect_options  # noqa

    has_pytest_070 = True
except ImportError:
    has_pytest_070 = False


if has_pytest_070:
    # pytest-playwright >= 0.7.0
    from pytest_playwright.pytest_playwright import Browser, CreateContextCallback, BrowserContext, Playwright, ArtifactsRecorder, _truncate_file_name
    from slugify import slugify

    @pytest.fixture(scope="session")
    def output_path_session(pytestconfig: Any, request: pytest.FixtureRequest) -> str:
        output_dir = Path(pytestconfig.getoption("--output")).absolute()
        return os.path.join(output_dir, _truncate_file_name(slugify(request.node.nodeid)))

    @pytest.fixture(scope="session")
    def _artifacts_recorder_session(
        request: pytest.FixtureRequest,
        output_path_session: str,
        playwright: Playwright,
        pytestconfig: Any,
        _pw_artifacts_folder: tempfile.TemporaryDirectory,
    ) -> Generator["ArtifactsRecorder", None, None]:
        artifacts_recorder = ArtifactsRecorder(pytestconfig, request, output_path_session, playwright, _pw_artifacts_folder)
        yield artifacts_recorder
        # If request.node is missing rep_call, then some error happened during execution
        # that prevented teardown, but should still be counted as a failure
        failed = request.node.rep_call.failed if hasattr(request.node, "rep_call") else True
        artifacts_recorder.did_finish_test(failed)

    @pytest.fixture(scope="session")
    def new_context_session(
        browser: Browser,
        browser_context_args: Dict,
        _artifacts_recorder_session: "ArtifactsRecorder",
        request: pytest.FixtureRequest,
    ) -> Generator[CreateContextCallback, None, None]:
        browser_context_args = browser_context_args.copy()
        context_args_marker = next(request.node.iter_markers("browser_context_args"), None)
        additional_context_args = context_args_marker.kwargs if context_args_marker else {}
        browser_context_args.update(additional_context_args)
        contexts: List[BrowserContext] = []

        def _new_context(**kwargs: Any) -> BrowserContext:
            context = browser.new_context(**browser_context_args, **kwargs)
            original_close = context.close

            def _close_wrapper(*args: Any, **kwargs: Any) -> None:
                contexts.remove(context)
                _artifacts_recorder_session.on_will_close_browser_context(context)
                original_close(*args, **kwargs)

            context.close = _close_wrapper
            contexts.append(context)
            _artifacts_recorder_session.on_did_create_browser_context(context)
            return context

        yield cast(CreateContextCallback, _new_context)
        for context in contexts.copy():
            context.close()

    @pytest.fixture(scope="session")
    def context_session(new_context_session):
        return new_context_session()
else:

    @pytest.fixture(scope="session")
    def context_session(
        browser: "playwright.sync_api.Browser",
        browser_context_args: Dict,
        pytestconfig: Any,
        request: pytest.FixtureRequest,
    ) -> Generator["playwright.sync_api.BrowserContext", None, None]:
        from playwright.sync_api import Error, Page
        from pytest_playwright.pytest_playwright import _build_artifact_test_folder
        from slugify import slugify  # type: ignore

        pages: List[Page] = []
        context = browser.new_context(**browser_context_args)
        context.on("page", lambda page: pages.append(page))

        tracing_option = pytestconfig.getoption("--tracing")
        capture_trace = tracing_option in ["on", "retain-on-failure"]
        if capture_trace:
            context.tracing.start(
                title=slugify(request.node.nodeid),
                screenshots=True,
                snapshots=True,
                sources=True,
            )

        # decrease timeout from 30s to 10s
        context.set_default_timeout(TIMEOUT * 1000)
        yield context

        # If request.node is missing rep_call, then some error happened during execution
        # that prevented teardown, but should still be counted as a failure
        failed = request.node.rep_call.failed if hasattr(request.node, "rep_call") else True

        if capture_trace:
            retain_trace = tracing_option == "on" or (failed and tracing_option == "retain-on-failure")
            if retain_trace:
                trace_path = _build_artifact_test_folder(pytestconfig, request, "trace.zip")
                context.tracing.stop(path=trace_path)
            else:
                context.tracing.stop()

        screenshot_option = pytestconfig.getoption("--screenshot")
        capture_screenshot = screenshot_option == "on" or (failed and screenshot_option == "only-on-failure")
        if capture_screenshot:
            for index, page in enumerate(pages):
                human_readable_status = "failed" if failed else "finished"
                screenshot_path = _build_artifact_test_folder(pytestconfig, request, f"test-{human_readable_status}-{index + 1}.png")
                try:
                    page.screenshot(timeout=5000, path=screenshot_path)
                except Error:
                    pass

        context.close()

        video_option = pytestconfig.getoption("--video")
        preserve_video = video_option == "on" or (failed and video_option == "retain-on-failure")
        if preserve_video:
            for page in pages:
                video = page.video
                if not video:
                    continue
                try:
                    video_path = video.path()
                    file_name = os.path.basename(video_path)
                    video.save_as(path=_build_artifact_test_folder(pytestconfig, request, file_name))
                except Error:
                    # Silent catch empty videos.
                    pass


# page fixture that keeps open all the time, is faster
@pytest.fixture(scope="session")
def page_session(context_session: "playwright.sync_api.BrowserContext"):
    page = context_session.new_page()

    def log(msg):
        print("BROWSER LOG:", msg.text)  # noqa
        logger.debug("PAGE LOG: %s", msg.text)

    page.on("console", log)
    yield page
    page.close()


@pytest.fixture()
def solara_app(solara_server):
    used_app = None

    @contextlib.contextmanager
    def run(app: Union[solara.server.app.AppScript, str], init=True):
        nonlocal used_app
        if "__default__" in solara.server.app.apps:
            solara.server.app.apps["__default__"].close()
        if isinstance(app, str):
            app = solara.server.app.AppScript(app)
            if init:
                try:
                    app.init()
                except BaseException:
                    # detach the reloader, or every later test fails with "Previous reloader
                    # still had a on_change attached" instead of only this one
                    app.close()
                    raise
        used_app = app
        solara.server.app.apps["__default__"] = app
        try:
            yield
        finally:
            if app.type == solara.server.app.AppType.MODULE:
                if app.name in sys.modules and app.name.startswith("tests.integration.testapp"):
                    del sys.modules[app.name]
                if app.name in reload.reloader.watched_modules:
                    reload.reloader.watched_modules.remove(app.name)

    yield run
    if used_app:
        used_app.close()


run_events: Dict[str, threading.Event] = {}
used_contexts: Dict[str, solara.server.kernel_context.VirtualKernelContext] = {}


@solara.component
def SyncWrapper():
    global run_calls
    router = solara.use_router()
    values = urllib.parse.parse_qs(router.search, keep_blank_values=True)
    id = values.get("id", [None])[0]  # type: ignore
    if id is None:
        solara.Error("No id found in url")
    else:
        import reacton.ipywidgets as w

        used_contexts[id] = solara.server.kernel_context.get_current_context()
        run_events[id].set()

        return w.VBox(children=[w.HTML(value="Test in solara"), w.VBox()])


@contextlib.contextmanager
def _solara_test(solara_server, solara_app, page_session: "playwright.sync_api.Page", require_vuetify_warmup: bool):
    # Leave the previous test's page first. Once its kernel is closed (by the previous test's
    # solara_app teardown, or by solara_app below), that page reloads itself in development
    # mode about 3 seconds later, and when the page below takes longer to load (slow CI
    # runners), that reload aborts it with net::ERR_ABORTED.
    page_session.goto("about:blank")
    with solara_app("solara.test.pytest_plugin:SyncWrapper"):
        id = str(uuid.uuid4())
        run_events[id] = run_event = threading.Event()
        page_session.goto(solara_server.base_url + f"?id={id}")
        try:
            assert run_event.wait(PYTEST_IPYWIDGETS_SOLARA_APP_WAIT_TIMEOUT)
            context = used_contexts[id]
            with context:
                test_output_warmup = widgets.Output()
                test_output = widgets.Output()
                try:
                    page_session.locator("text=Test in solara").wait_for()
                    assert context.container
                    context.container.children[0].children[1].children[1].children = [test_output_warmup]  # type: ignore
                    with test_output_warmup:
                        page_session.add_style_tag(
                            content="""
                            .solara-content-main {
                                animation-duration: 0s !important;
                            }
                        """
                        )
                        if require_vuetify_warmup:
                            warmup()
                            button = page_session.locator(".solara-warmup-widget")
                            button.wait_for()
                            page_session.evaluate("document.fonts.ready")
                            button.click()
                            button.wait_for(state="detached")
                            page_session.evaluate("document.fonts.ready")
                    context.container.children[0].children[1].children[1].children = [test_output]  # type: ignore
                    with test_output:
                        yield
                finally:
                    test_output.close()
                    test_output_warmup.close()
        finally:
            del run_events[id]
            page_session.goto("about:blank")
            if id in used_contexts:
                # handle when run_event.wait(10) fails
                del used_contexts[id]
                # the page-close beacon from the browser is best-effort: the about:blank
                # navigation can abort it (seen on loaded windows CI runners), and then the
                # kernel context lingers until the cull timeout. Close it server-side instead
                # of failing the teardown.
                if not context.closed_event.wait(10):
                    context.close(reason="page-close")
                assert context.closed_event.wait(10)


@pytest.fixture()
def solara_test(solara_server, solara_app, page_session: "playwright.sync_api.Page", pytestconfig: Any):
    require_vuetify_warmup = pytestconfig.getoption("solara_vuetify_warmup")
    with _solara_test(solara_server, solara_app, page_session, require_vuetify_warmup):
        yield


# Jupyter Lab and Voila start as subprocesses that load many extensions, which took more
# than the default 30 seconds on a busy Windows CI runner (the server was up 1.7 s too late).
# A larger SOLARA_TEST_SERVER_START_TIMEOUT still wins.
SUBPROCESS_SERVER_START_TIMEOUT = max(SERVER_START_TIMEOUT, 120.0)


class ServerVoila(ServerBase):
    popen = None

    def __init__(self, notebook_path, port: int, host: str = "localhost", **kwargs):
        self.notebook_path = notebook_path
        super().__init__(port, host)

    def has_started(self):
        # the thread only spawns the subprocess, so self.error cannot catch a dying server:
        # fail fast with the real cause instead of waiting for the full startup timeout
        if self.popen is not None and self.popen.poll() is not None:
            raise RuntimeError(f"voila server process exited with return code {self.popen.returncode}")
        try:
            # a timeout per probe, so one hanging probe cannot outlast wait_until_serving's budget
            return requests.get(self.base_url, timeout=5).status_code // 100 in [2, 3]
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
            return False

    def signal_stop(self):
        if self.popen is None:
            return
        self.popen.terminate()
        self.popen.kill()

    def serve(self):
        if self.has_started():
            raise RuntimeError(f"Jupyter server already running, use lsof -i :{self.port} to find the process and kill it")
        cmd = (
            "voila --no-browser --VoilaTest.log_level=DEBUG --Voila.port_retries=0 --VoilaExecutor.timeout=240"
            f' --Voila.port={self.port} --show_tracebacks=True "{self.notebook_path}" --enable_nbextensions=True'
        )
        logger.info(f"Starting Voila server at {self.base_url} with command {cmd}")
        if sys.platform == "win32":
            args = cmd
        else:
            args = shlex.split(cmd)
        self.popen = subprocess.Popen(args, shell=False, stdout=sys.stdout, stderr=sys.stderr, stdin=None)
        self.started.set()


class ServerJupyter(ServerBase):
    popen = None

    def __init__(self, notebook_path, port: int, host: str = "localhost", **kwargs):
        self.notebook_path = notebook_path
        super().__init__(port, host)

    def has_started(self):
        # the thread only spawns the subprocess, so self.error cannot catch a dying server:
        # fail fast with the real cause instead of waiting for the full startup timeout
        if self.popen is not None and self.popen.poll() is not None:
            raise RuntimeError(f"jupyter server process exited with return code {self.popen.returncode}")
        try:
            # a timeout per probe, so one hanging probe cannot outlast wait_until_serving's budget
            return requests.get(self.base_url, timeout=5).status_code // 100 in [2, 3]
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
            return False

    def signal_stop(self):
        if self.popen is None:
            return
        self.popen.terminate()
        self.popen.kill()

    def serve(self):
        if self.has_started():
            raise RuntimeError(f"Jupyter server already running, use lsof -i :{self.port} to find the process and kill it")
        cmd = f'jupyter lab --port={self.port} --no-browser --ServerApp.token="" --port-retries=0 "{self.notebook_path}"'
        logger.info(f"Starting Jupyter (lab) server at {self.base_url} with command {cmd}")
        if sys.platform == "win32":
            args = cmd
        else:
            args = shlex.split(cmd)
        self.popen = subprocess.Popen(args, shell=False, stdout=sys.stdout, stderr=sys.stderr, stdin=None)
        self.started.set()


@pytest.fixture(scope="session")
def voila_server(pytestconfig: Any, notebook_path):
    if "voila" not in runners:
        yield None
        return
    port = pytestconfig.getoption("--voila-port")
    host = pytestconfig.getoption("--solara-host")
    write_notebook(["print('hello')"], notebook_path)
    server = ServerVoila(notebook_path, port, host)
    try:
        server.serve_threaded()
        server.wait_until_serving(SUBPROCESS_SERVER_START_TIMEOUT)
        yield server
    finally:
        server.stop_serving()


@pytest.fixture(scope="session")
def jupyter_server(pytestconfig: Any, notebook_path):
    if "jupyter_lab" not in runners and "jupyter_notebook" not in runners:
        yield None
        return
    port = pytestconfig.getoption("--jupyter-port")
    host = pytestconfig.getoption("--solara-host")
    write_notebook(["print('hello')"], notebook_path)
    server = ServerJupyter(notebook_path, port, host)
    try:
        server.serve_threaded()
        server.wait_until_serving(SUBPROCESS_SERVER_START_TIMEOUT)
        yield server
    finally:
        server.stop_serving()


def code_from_function(f) -> str:
    lines = inspect.getsourcelines(f)[0]
    lines = lines[1:]
    return textwrap.dedent("".join(lines))


def write_notebook(codes: List[str], path: str):
    notebook = {
        "cells": [{"cell_type": "code", "execution_count": None, "id": "df77670d", "metadata": {}, "outputs": [], "source": [code]} for code in codes],
        "metadata": {
            "kernelspec": {"display_name": "Python 3 (ipykernel)", "language": "python", "name": "python3"},
            "language_info": {
                "codemirror_mode": {"name": "ipython", "version": 3},
                "file_extension": ".py",
                "mimetype": "text/x-python",
                "name": "python",
                "nbconvert_exporter": "python",
                "pygments_lexer": "ipython3",
                "version": "3.9.16",
            },
        },
        "nbformat": 4,
        "nbformat_minor": 5,
    }

    with open(path, "w") as file:
        json.dump(notebook, file)


@pytest.fixture(scope="session")
def notebook_path(tmp_path_factory):
    path = tmp_path_factory.mktemp("notebooks") / "notebook.ipynb"
    yield str(path)


def warmup():
    import ipyvuetify as v

    # give it a scope so we do not collide with the user's code
    def scoped():
        button = v.Btn(children=["Warmup js/css/fonts", v.Icon(children=["mdi-check"])], class_="solara-warmup-widget")
        container = v.Container(
            children=[button],
            class_="ma-2 snapshot-container",
        )

        def remove_button(*ignore):
            container.children = []
            container.style_ = "display: none"

        button.on_event("click", remove_button)
        return container

    display(scoped())


def create_runner_voila(voila_server, notebook_path, page_session: "playwright.sync_api.Page", require_vuetify_warmup: bool):
    count = 0
    base_url = voila_server.base_url

    def run(f: Callable, locals={}):
        nonlocal count
        path = Path(f.__code__.co_filename)
        cwd = str(path.parent)
        code_setup = f"""
import os
os.chdir({cwd!r})
        \n"""
        for name, value in locals.items():
            code_setup += f"{name} = {value!r}\n"
        if require_vuetify_warmup:
            write_notebook([code_setup, code_from_function(warmup), code_from_function(f)], notebook_path)
        else:
            write_notebook([code_setup, code_from_function(f)], notebook_path)
        page_session.goto(base_url + f"?v={count}")
        if require_vuetify_warmup:
            button = page_session.locator(".solara-warmup-widget")
            button.wait_for()
            page_session.evaluate("document.fonts.ready")
            button.click()
            button.wait_for(state="detached")
            page_session.evaluate("document.fonts.ready")
        count += 1

    return run


def create_runner_jupyter_lab(jupyter_server, notebook_path, page_session: "playwright.sync_api.Page", require_vuetify_warmup: bool):
    count = 0
    base_url = jupyter_server.base_url

    def run(f: Callable, locals={}):
        nonlocal count
        path = Path(f.__code__.co_filename)
        cwd = str(path.parent)
        code_setup = f"""
import os
os.chdir({cwd!r})
        \n"""
        if require_vuetify_warmup:
            code_setup += """
import ipyvuetify as v;
display(v.Btn(children=['Warmup js/css/fonts', v.Icon(children=["mdi-check"])], class_="solara-warmup-widget"))
        \n"""
        for name, value in locals.items():
            code_setup += f"{name} = {value!r}\n"

        write_notebook([code_setup, code_from_function(f)], notebook_path)
        page_session.goto(base_url + f"/lab/workspaces/solara-test/tree/notebook.ipynb?reset&v={count}")
        page_session.locator('css=[data-command="runmenu:run"]').wait_for()
        # close the file browser tab, it does not give a consistent width each time
        # which leads to fractional pixel x, which causes the screenshot to be different
        # by 1 pixel
        # first make sure the page is loaded
        page_session.locator('css=[data-id="filebrowser"]').wait_for()
        page_session.locator('css=[data-command="filebrowser:create-main-launcher"]').wait_for()
        # close
        page_session.locator('css=[data-id="filebrowser"]').click()
        # make sure it is closed
        page_session.locator('css=[data-command="filebrowser:create-main-launcher"]').wait_for(state="hidden")

        page_session.locator('button:has-text("No Kernel")').wait_for(state="detached")
        page_session.locator('css=[data-status="idle"]').wait_for()
        page_session.locator('css=[data-command="runmenu:run"]').click()
        if require_vuetify_warmup:
            page_session.locator(".solara-warmup-widget").wait_for()
            page_session.evaluate("document.fonts.ready")
        page_session.locator('css=[data-command="runmenu:run"]').click()
        count += 1

    return run


def create_runner_jupyter_notebook(jupyter_server, notebook_path, page_session: "playwright.sync_api.Page", require_vuetify_warmup: bool):
    count = 0
    base_url = jupyter_server.base_url

    def run(f: Callable, locals={}):
        nonlocal count
        path = Path(f.__code__.co_filename)
        cwd = str(path.parent)
        code_setup = f"""
import os
os.chdir({cwd!r})
"""
        if require_vuetify_warmup:
            code_setup += """
import ipyvuetify as v;
display(v.Btn(children=['Warmup js/css/fonts', v.Icon(children=["mdi-check"])], class_="solara-warmup-widget"))
        \n"""
        for name, value in locals.items():
            code_setup += f"{name} = {value!r}\n"
        write_notebook([code_setup, code_from_function(f)], notebook_path)
        page_session.goto(base_url + f"/notebooks/notebook.ipynb?v={count}")
        page_session.locator(".prompt_container >> nth=0").wait_for()
        page_session.locator("text=Kernel starting, please wait...").wait_for(state="detached")
        page_session.wait_for_function("() => window.Jupyter?.notebook?.kernel?.is_connected()")
        page_session.locator('css=[data-jupyter-action="jupyter-notebook:run-cell-and-select-next"]').click()
        if require_vuetify_warmup:
            page_session.locator(".solara-warmup-widget").wait_for()
            page_session.evaluate("document.fonts.ready")
        page_session.locator('css=[data-jupyter-action="jupyter-notebook:run-cell-and-select-next"]').click()
        count += 1

    return run


@contextlib.contextmanager
def create_runner_solara(solara_server, solara_app, page_session: "playwright.sync_api.Page", require_vuetify_warmup: bool):
    count = 0

    def run(f: Callable, locals={}):
        nonlocal count
        from IPython.display import clear_output

        path = Path(f.__code__.co_filename)
        cwd = str(path.parent)
        current_dir = os.getcwd()
        os.chdir(cwd)
        import sys

        sys.path.append(cwd)
        try:
            clear_output()
            f()
        finally:
            os.chdir(current_dir)
            sys.path.remove(cwd)
        count += 1

    with _solara_test(solara_server, solara_app, page_session, require_vuetify_warmup):
        yield run


@pytest.fixture(params=runners)
def ipywidgets_runner(
    solara_server,
    solara_app,
    voila_server,
    jupyter_server,
    notebook_path,
    page_session: "playwright.sync_api.Page",
    request,
    pytestconfig: Any,
):
    runner = request.param
    require_vuetify_warmup = pytestconfig.getoption("solara_vuetify_warmup")
    if runner == "solara":
        with create_runner_solara(solara_server, solara_app, page_session, require_vuetify_warmup) as runner:
            yield runner
    elif runner == "voila":
        yield create_runner_voila(voila_server, notebook_path, page_session, require_vuetify_warmup)
    elif runner == "jupyter_lab":
        yield create_runner_jupyter_lab(jupyter_server, notebook_path, page_session, require_vuetify_warmup)
    elif runner == "jupyter_notebook":
        yield create_runner_jupyter_notebook(jupyter_server, notebook_path, page_session, require_vuetify_warmup)
    else:
        raise RuntimeError(f"Unknown runner {runner}")


@pytest.fixture(scope="session")
def solara_snapshots_directory(request: Any) -> Path:
    path = Path(request.config.rootpath) / "tests" / "ui" / "snapshots"
    if not path.exists():
        path.mkdir(exist_ok=True, parents=True)
    return path


def compare_default(reference, result, threshold=0.1):
    from PIL import Image
    from pixelmatch.contrib.PIL import pixelmatch

    # pixelmatch 0.4 writes RGBA data into the diff image, older versions accept RGBA too
    difference = Image.new("RGBA", reference.size)
    diff = pixelmatch(reference, result, difference, threshold=threshold)
    # return RGB as before, so the diff can still be saved in formats without alpha, like JPEG
    return diff, difference.convert("RGB")


@pytest.fixture
def assert_solara_snapshot(pytestconfig: Any, request: Any, browser_name: str, solara_snapshots_directory) -> Callable:
    from PIL import Image

    testname = f"{str(Path(request.node.name))}".replace("[", "-").replace("]", "").replace(" ", "-").replace(",", "-")
    directory = solara_snapshots_directory / request.node.location[0]
    output_dir = Path(pytestconfig.getoption("--output")) / request.node.location[0]
    if not directory.exists():
        directory.mkdir(exist_ok=True, parents=True)
    if not output_dir.exists():
        output_dir.mkdir(exist_ok=True, parents=True)

    def assert_implementation(
        image: bytes,
        compare: Callable = compare_default,
        testname=testname,
        format="{prefix}{testname}-{platform}{postfix}-{type}.png",
        prefix="",
        postfix="",
    ):
        update_snapshot = pytestconfig.getoption("--solara-update-snapshots")
        format_kwargs = dict(testname=testname, platform=sys.platform, browser=browser_name, prefix=prefix, postfix=postfix)
        path_reference = directory / format.format(**format_kwargs, type="reference").format(**format_kwargs)
        path_reference_output = output_dir / format.format(**format_kwargs, type="reference").format(**format_kwargs)
        path_previous = output_dir / format.format(**format_kwargs, type="previous").format(**format_kwargs)
        path_diff = output_dir / format.format(**format_kwargs, type="diff").format(**format_kwargs)
        if not path_reference.exists():
            if update_snapshot:
                path_reference.write_bytes(image)
            else:
                # CI run, store the reference, but fail
                path_reference_output.write_bytes(image)
                raise AssertionError(
                    f'Snapshot {path_reference} did not exist, file written. Run `cp "{path_reference_output}" "{path_reference}"` '
                    "Commit this file and rerun the CI. Or run with --solara-update-snapshots to update it."
                )
        else:
            if update_snapshot:
                path_reference.write_bytes(image)
            else:
                reference = Image.open(path_reference)
                result = Image.open(BytesIO(image))
                difference = None

                def write():
                    if update_snapshot:
                        path_reference.write_bytes(image)
                    else:
                        # CI run, update the reference in the output dir, and store the previous run next to it
                        path_reference_output.write_bytes(image)
                        reference.save(path_previous)
                        if difference is not None:
                            difference.save(path_diff)

                # the error msg of the default compare is not very helpful
                if reference.size != result.size:
                    write()
                    raise AssertionError(
                        f"Snapshot {path_reference} has a different size than the result {reference.size} != {result.size}."
                        f'Run `cp "{path_reference_output}" "{path_reference}"` Commit this file and rerun the CI. '
                        "Or run with --solara-update-snapshots to update it."
                    )
                diff, difference = compare(reference, result)
                if diff > 0:
                    write()
                    raise AssertionError(
                        f'Snapshot {path_reference} does not match, Run `cp "{path_reference_output}" "{path_reference}"` Commit this file and rerun the CI. '
                        "Or run with --solara-update-snapshots to update it."
                    )

    return assert_implementation


def pytest_addoption(parser: Any) -> None:
    group = parser.getgroup("solara", "Solara")
    group.addoption(
        "--solara-update-snapshots",
        action="store_true",
        default=False,
        help="Do not compare, but store the snapshots.",
    )
    group.addoption(
        "--solara-update-snapshots-ci",
        action="store_true",
        default=False,
        help="On compare failure, store to the reference image. Useful for running in CI and downloading the snapshots.",
    )
    group.addoption(
        "--solara-host",
        default=TEST_HOST,
        help="Host or IP all servers will bind to (solara, jupyter, voila)",
    )
    group.addoption(
        "--solara-port",
        type=int,
        default=TEST_PORT_START + 0,
        help="Port the solara server is running on for the test",
    )
    group.addoption(
        "--jupyter-port",
        type=int,
        default=TEST_PORT_START + 1,
        help="Port the jupyter server is running on for the test (for classic notebook and juptyer lab)",
    )
    group.addoption(
        "--voila-port",
        type=int,
        default=TEST_PORT_START + 2,
        help="Port the voila server is running on for the test (for classic notebook and juptyer lab)",
    )
    vuetify_warmup = os.environ.get("SOLARA_TEST_VUETIFY_WARMUP", "true") in ["true", "True", "1", "on", "On"]
    help = (
        "Load/not load the vuetify fonts and css before running the test, leading to more stable screenshots. If (ipy)vuetify is not used this can be disabled."
    )
    if vuetify_warmup:
        group.addoption(
            "--no-solara-vuetify-warmup",
            action="store_false",
            default=vuetify_warmup,
            help=help,
            dest="solara_vuetify_warmup",
        )
    else:
        group.addoption(
            "--solara-vuetify-warmup",
            action="store_false",
            default=vuetify_warmup,
            help=help,
            dest="solara_vuetify_warmup",
        )
