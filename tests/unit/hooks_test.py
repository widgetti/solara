import http.server
import json
import socketserver
import sys
import threading
import time
import types
import unittest.mock
from pathlib import Path
from typing import List, Optional

import pytest
from reacton import component
from reacton import ipywidgets as w
from reacton import render_fixed

import solara
from solara.datatypes import FileContentResult
from solara.hooks import use_download, use_fetch, use_json, use_thread

from .common import busy_wait_compare

TEXT_CONTENT = b"solara test file content\n" * 13
JSON_CONTENT = json.dumps([{"name": f"pokemon-{i}"} for i in range(799)]).encode("utf8")
routes = {
    "/file.txt": (TEXT_CONTENT, "text/plain"),
    "/index.json": (JSON_CONTENT, "application/json"),
}


@pytest.fixture(scope="module")
def local_server_url():
    # tests used to fetch from raw.githubusercontent.com, which made them flaky on CI
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path in routes:
                body, content_type = routes[self.path]
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_error(404)

        def log_message(self, format, *args):
            pass

    class _LocalThreadingHTTPServer(http.server.ThreadingHTTPServer):
        def server_bind(self):
            # HTTPServer.server_bind calls socket.getfqdn(host), which stalls ~35s on
            # macOS CI runners waiting for reverse DNS on 127.0.0.1.
            socketserver.TCPServer.server_bind(self)
            self.server_name = str(self.server_address[0])
            self.server_port = self.server_address[1]

    server = _LocalThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        thread.join()


def test_hook_thread():
    done = False

    @component
    def ThreadTest():
        nonlocal done
        a, _ = solara.use_state("a")
        b, _ = solara.use_state("b")
        counter, set_counter = solara.use_state(0)
        other, set_other = solara.use_state(0)
        c, _ = solara.use_state("c")
        if counter % 2 == 0:
            set_other(counter)

        def work(cancelled):
            for i in range(256):
                set_counter(i)
                time.sleep(0.001)

        use_thread(work, [])
        return w.Label(value=f"{a} {b} {c} {counter}")

    label, rc = render_fixed(ThreadTest(), handle_error=False)
    expected = "a b c 255"
    busy_wait_compare(lambda: label.value, expected)
    assert label.value == expected


def test_use_thread_keep_previous():
    def set_x(x):
        pass

    @component
    def Test():
        nonlocal set_x
        x, set_x = solara.use_state(2)

        def work():
            time.sleep(0.1)
            return x**2

        result: solara.Result = use_thread(work, dependencies=[x])
        return w.Label(value=f"{result.value}")

    label, rc = render_fixed(Test(), handle_error=False)
    expected_2 = "4"
    busy_wait_compare(lambda: label.value, expected_2)
    assert label.value == expected_2

    expected_3 = "9"
    set_x(3)
    busy_wait_compare(lambda: label.value, expected_3)
    assert label.value == expected_3


def test_hook_iterator():
    event = threading.Event()
    result = None

    @solara.component
    def Test():
        nonlocal result

        def work():
            yield 1
            event.wait()
            yield 2

        result = use_thread(work)
        return w.Label(value="test")

    label, rc = solara.render_fixed(Test())
    assert result is not None
    assert isinstance(result, solara.Result)
    time.sleep(0.05)
    assert result.value == 1
    event.set()
    time.sleep(0.01)
    assert isinstance(result, solara.Result)
    assert result.value == 2


use_thread_module = sys.modules["solara.hooks.use_thread"]


def patch_thread(threads, before_run):
    """Collect the threads of use_thread, and call before_run(index) in each thread before it does anything."""

    class Thread(threading.Thread):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            threads.append(self)

        def run(self):
            before_run(threads.index(self))
            super().run()

    # a copy of the module, so that other code still gets the normal Thread class
    fake_threading = types.SimpleNamespace(**{**vars(threading), "Thread": Thread})
    return unittest.mock.patch.object(use_thread_module, "threading", fake_threading)


def test_use_thread_new_thread_runs_while_old_one_ends():
    # The new thread finishes just before the old one ends, the old one should not change the state after that.
    threads: List[threading.Thread] = []
    first_render_done = threading.Event()
    old_one_ends = threading.Event()

    def before_run(index):
        if index == 1:
            old_one_ends.wait(5)

    def info(msg, *args):
        if msg == "thread done!" and threading.current_thread() is threads[0]:
            old_one_ends.set()
            threads[1].join(1)

    @component
    def Test():
        x, set_x = solara.use_state(1)

        def work():
            first_render_done.wait(5)
            return x

        result: solara.Result = use_thread(work, dependencies=[x], intrusive_cancel=False)

        def next_x():
            # this runs in the first thread, when it sets the state to FINISHED
            if result.state == solara.ResultState.FINISHED:
                set_x(2)

        solara.use_effect(next_x, [result.state])
        return w.Label(value=f"{x} {result.value} {result.state.name}")

    with patch_thread(threads, before_run), unittest.mock.patch.object(use_thread_module.logger, "info", info):
        label, rc = render_fixed(Test())
        first_render_done.set()
        busy_wait_compare(lambda: len(threads), 2)
        for thread in threads:
            thread.join(5)
    assert old_one_ends.is_set()
    assert label.value == "2 2 FINISHED"
    rc.close()


def test_use_thread_old_thread_begins_after_new_one():
    # The operating system can let a thread begin later than a thread that we started after it.
    threads: List[threading.Thread] = []
    new_one_started = threading.Event()
    set_x = lambda x: None  # noqa: E731

    def before_run(index):
        if index == 1:
            new_one_started.wait(5)
            # the new thread should wait for this one, so it cannot end here
            threads[2].join(1)

    @component
    def Test():
        nonlocal set_x
        x, set_x = solara.use_state(1)
        result: solara.Result = use_thread(lambda: x, dependencies=[x], intrusive_cancel=False)
        return w.Label(value=f"{x} {result.value} {result.state.name}")

    with patch_thread(threads, before_run):
        label, rc = render_fixed(Test())
        threads[0].join(5)
        set_x(2)
        set_x(3)
        new_one_started.set()
        for thread in threads:
            thread.join(5)
    assert len(threads) == 3
    assert label.value == "3 3 FINISHED"
    rc.close()


def test_use_thread_intrusive_cancel():
    result = None
    last_value = 0
    seconds = 4.0

    @solara.component
    def Test():
        nonlocal result
        nonlocal last_value

        def work():
            nonlocal last_value
            for i in range(100):
                last_value = i
                # if not cancelled, might take 4 seconds
                time.sleep(seconds / 100)
            return 2**42

        result = use_thread(work, dependencies=[])
        return w.Label(value="test")

    solara.render_fixed(Test())
    assert result is not None
    assert isinstance(result, solara.Result)
    result.cancel()
    while result.state == solara.ResultState.RUNNING:
        time.sleep(0.1)
    assert result.state == solara.ResultState.CANCELLED
    assert last_value != 99

    # also test retry
    seconds = 0.1
    result.retry()
    while result.state == solara.ResultState.CANCELLED:
        time.sleep(0.1)
    while result.state == solara.ResultState.RUNNING:
        time.sleep(0.1)
    assert last_value == 99


def test_hook_download(tmpdir, local_server_url):
    url = local_server_url + "/file.txt"

    path = tmpdir / "file.txt"

    @component
    def DownloadFile(url=url, expected_size=None):
        result = use_download(path, url, expected_size=expected_size)
        return w.Label(value=f"{result.progress} {result.state} {result.error}")

    label, rc = render_fixed(DownloadFile())
    expected = "1.0 ResultState.FINISHED None"
    # the download thread can be anywhere here: running with no bytes yet, with all bytes in
    # but not yet marked finished (1.0 RUNNING), or done
    assert label.value == expected or label.value.endswith(" ResultState.RUNNING None"), label.value
    busy_wait_compare(lambda: label.value, expected)
    assert label.value == expected

    # if given, content_length, we should render with done immediately
    # there is not reliable way to test this, since it will still start the thread
    # label, rc = render_fixed(DownloadFile(expected_size=content_length), handle_error=False)
    # time.sleep(0.2)
    # assert label.value == expected

    label, rc = render_fixed(DownloadFile(url=url + ".404"))
    expected = "0 ResultState.ERROR HTTP Error 404: Not Found"
    busy_wait_compare(lambda: label.value, expected)
    assert label.value == expected


def test_hook_use_fetch(local_server_url):
    url = local_server_url + "/file.txt"
    content_length = len(TEXT_CONTENT)

    result = None

    @component
    def FetchFile(url=url, expected_size=None):
        nonlocal result
        result = use_fetch(url)
        data = result.value
        if result.error:
            raise result.error
        return w.Label(value=f"{len(data) if data else '-'}")

    label, rc = render_fixed(FetchFile(), handle_error=False)
    expected = f"{content_length}"
    # the local server is fast enough that the fetch thread may already be done here
    assert label.value in ("-", expected)
    busy_wait_compare(lambda: label.value, expected)
    assert label.value == expected


def test_hook_use_json(local_server_url):
    url = local_server_url + "/index.json"
    pokemons = 799

    result = None

    @component
    def FetchJson(url=url, expected_size=None):
        nonlocal result
        result = use_json(url)
        data = result.value
        return w.Label(value=f"{len(data) if data else '-'}")

    label, rc = render_fixed(FetchJson())
    expected = f"{pokemons}"
    # the local server is fast enough that the fetch thread may already be done here
    assert label.value in ("-", expected)
    busy_wait_compare(lambda: label.value, expected)
    assert label.value == expected


def test_use_file_content(tmpdir: Path):
    path = tmpdir / "test.txt"
    path.write_text("Hi", "utf8")

    result: Optional[FileContentResult[bytes]] = None

    @solara.component
    def Test(path):
        nonlocal result
        result = solara.use_file_content(path)
        if result.value is not None:
            assert result.value == b"Hi"
            assert result.exists
        else:
            assert isinstance(result.error, FileNotFoundError)
            assert not result.exists
        # pickle.dumps(result)
        return w.Button()

    box, rc = solara.render(Test(path), handle_error=False)
    path_non_exist = tmpdir / "nonexist"
    rc.render(Test(path_non_exist))
    path_non_exist.write_text("Hi", "utf8")
    assert result is not None
    result.retry()
    assert result.value == b"Hi"


def test_use_state_or_update():
    values = []
    set_value = None

    @solara.component
    def Test(value):
        nonlocal set_value
        value, set_value = solara.use_state_or_update(value)
        values.append(value)
        return w.Button()

    container, rc = solara.render(Test(3))
    assert set_value is not None
    assert values == [3]
    set_value(5)
    assert values == [3, 5]
    rc.render(Test(9))
    assert values == [3, 5, 9, 9]  # we render twice, since we call set_state in or_update
