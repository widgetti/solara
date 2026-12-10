import asyncio
import sys
import threading
import time
from unittest.mock import Mock

import pytest

import solara.server.server
import solara.server.settings
import solara.server.websocket
from solara.server import kernel_context

on_windows = sys.platform == "win32"


@pytest.fixture
def short_cull_timeout():
    cull_timeout_previous = solara.server.settings.kernel.cull_timeout
    solara.server.settings.kernel.cull_timeout = "0.2s"
    try:
        yield
    finally:
        solara.server.settings.kernel.cull_timeout = cull_timeout_previous


def test_kernel_max_per_session(monkeypatch):
    # one session cookie may create at most max_per_session live kernels; a different session is
    # unaffected, and reconnecting an existing kernel does not count against the cap. The cap only
    # engages when a state backend is configured (additive: no change without persistence).
    import solara.state

    be = solara.state.MemoryStateBackend()
    monkeypatch.setattr(solara.state, "get_backend", lambda: be)
    monkeypatch.setattr(solara.server.settings.state, "secret_keys", "test-secret-key")
    monkeypatch.setattr(solara.server.settings.kernel, "max_per_session", 3)
    created = []
    try:
        for i in range(3):
            created.append(kernel_context.initialize_virtual_kernel("sess-cap", f"kern-cap-{i}", Mock()))
        with pytest.raises(RuntimeError, match="too many live kernels"):
            kernel_context.initialize_virtual_kernel("sess-cap", "kern-cap-overflow", Mock())
        # reconnect of an existing kernel is fine (reuse, not a new kernel)
        assert kernel_context.initialize_virtual_kernel("sess-cap", "kern-cap-0", Mock()) is created[0]
        # a different session is not blocked
        other = kernel_context.initialize_virtual_kernel("sess-other", "kern-other", Mock())
        created.append(other)
    finally:
        for ctx in list(kernel_context.contexts.values()):
            ctx.close()


@pytest.mark.skipif(on_windows, reason="This test is flaky on Windows")
async def test_kernel_lifecycle_reconnect_simple(short_cull_timeout):
    # a reconnect should be possible within the reconnect window
    # 0.5s gives loaded CI runners headroom so sleep(0.01) cannot outlive the cull window
    solara.server.settings.kernel.cull_timeout = "0.5s"
    websocket = Mock()
    context = kernel_context.initialize_virtual_kernel("session-id-1", "kernel-id-1", websocket)
    connection_1 = context.page_connect("page-id-1")
    cull_task1 = context.page_disconnect("page-id-1", connection_1)
    await asyncio.sleep(0.01)
    connection_2 = context.page_connect("page-id-2")
    # the new connect should cancel the first cull task
    with pytest.raises(asyncio.CancelledError):
        await cull_task1
    assert not context.closed_event.is_set()
    await context.page_disconnect("page-id-2", connection_2)
    assert context.closed_event.is_set()


@pytest.mark.parametrize("hops", [None, 0, 1], ids=["before-scheduled", "before-the-outer-task-step", "before-kernel_cull"])
async def test_kernel_lifecycle_reconnect_before_the_cull_task_runs(short_cull_timeout, hops):
    # page_disconnect schedules the cull on the keep-alive event loop. A reconnect can come
    # before that loop has started the cull, at any step on the way, and must still cancel it.
    # "before-kernel_cull" is where the old code hung: the task existed, but had not started.
    loop = kernel_context.keep_alive_event_loop
    context = kernel_context.initialize_virtual_kernel("session-id-1", "kernel-id-1", Mock())
    blocked, release = threading.Event(), threading.Event()
    held, let_go = threading.Event(), threading.Event()

    def block():
        blocked.set()
        release.wait(5)

    def hold():
        held.set()
        let_go.wait(5)

    def hop(n):
        # each hop goes to the back of the loop's queue, so the steps queued before it run first
        if n == 0:
            block()
        else:
            loop.call_soon(hop, n - 1)

    try:
        connection_1 = context.page_connect("page-id-1")
        if hops is None:
            loop.call_soon_threadsafe(block)
            assert blocked.wait(5)
            cull_task1 = context.page_disconnect("page-id-1", connection_1)
        else:
            # hold the loop, so the scheduled cull and then the hops queue up behind it
            loop.call_soon_threadsafe(hold)
            assert held.wait(5)
            cull_task1 = context.page_disconnect("page-id-1", connection_1)
            loop.call_soon_threadsafe(hop, hops)
            let_go.set()
            assert blocked.wait(5)
        connection_2 = context.page_connect("page-id-1")
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(cull_task1, 5)
        assert not context.closed_event.is_set()
        await asyncio.wait_for(context.page_disconnect("page-id-1", connection_2), 5)
        assert context.closed_event.is_set()
    finally:
        let_go.set()
        release.set()
        if not context.closed_event.is_set():
            context.close()


@pytest.mark.skipif(on_windows, reason="This test is flaky on Windows")
async def test_kernel_lifecycle_double_disconnect(short_cull_timeout):
    # a reconnect should be possible within the reconnect window
    # 1.5s gives loaded CI runners wide headroom so sleep(0.1) cannot outlive the first cull window
    # and the cancellation check below can compare against the full cull window cleanly
    cull_window = 1.5
    solara.server.settings.kernel.cull_timeout = f"{cull_window}s"
    websocket = Mock()
    context = kernel_context.initialize_virtual_kernel("session-id-1", "kernel-id-1", websocket)
    connection_1 = context.page_connect("page-id-1")
    cull_task1 = context.page_disconnect("page-id-1", connection_1)

    # now after 0.1 we disconnect the 2nd time
    await asyncio.sleep(0.1)
    connection_2 = context.page_connect("page-id-2")
    cull_task2 = context.page_disconnect("page-id-2", connection_2)
    t_disconnect_page_2 = time.monotonic()
    t0_disconnect_page_2 = time.monotonic()

    # go over the reconnect window of cull_task1 (with a 0.05 extra to make sure it is really over)
    # await asyncio.sleep(0.1 + 0.05)
    # but the first disconnect should not have closed the kernel context yet
    with pytest.raises(asyncio.CancelledError):
        await cull_task1
    # the CancelledError above is the real proof of cancellation; the time bound only guards
    # against having waited out the 1.5s cull window, so keep a wide margin for loaded CI runners
    assert (time.monotonic() - t_disconnect_page_2) < 1.0, "should be cancelled before the cull window"

    assert not context.closed_event.is_set()
    await cull_task2
    assert context.closed_event.is_set()
    # the context should be closed AFTER the 1.5s cull window; no tight upper bound, a loaded
    # runner can delay the wakeup well beyond the window
    assert 5.0 >= (time.monotonic() - t0_disconnect_page_2) >= cull_window


@pytest.mark.skipif(on_windows, reason="This test is flaky on Windows")
@pytest.mark.parametrize("close_first", [True, False])
async def test_kernel_lifecycle_close_single(close_first, short_cull_timeout):
    # a reconnect should be possible within the reconnect window
    websocket = Mock()
    context = kernel_context.initialize_virtual_kernel("session-id-1", "kernel-id-1", websocket)
    connection = context.page_connect("page-id-1")
    if close_first:
        context.page_close("page-id-1")
        assert context.closed_event.is_set()
        context.page_disconnect("page-id-1", connection)
    else:
        context.page_disconnect("page-id-1", connection)
        assert not context.closed_event.is_set()
        context.page_close("page-id-1")
        assert context.closed_event.is_set()


@pytest.mark.skipif(on_windows, reason="This test is flaky on Windows")
@pytest.mark.parametrize("close_first", [True, False])
async def test_kernel_lifecycle_close_while_disconnected(close_first, short_cull_timeout):
    # a reconnect should be possible within the reconnect window
    # A 2.5s cull timeout gives >1s of slack on both sleeps so a 1s event-loop stall on a loaded
    # runner cannot cause cull_task_1 to expire early or cull_task_2 to fire before the check.
    solara.server.settings.kernel.cull_timeout = "2.5s"
    websocket = Mock()
    context = kernel_context.initialize_virtual_kernel(f"session-id-1-{close_first}", f"kernel-id-1-{close_first}", websocket)
    connection_1 = context.page_connect("page-id-1")
    cull_task_1 = context.page_disconnect("page-id-1", connection_1)
    await asyncio.sleep(1.2)
    # after 1.2s we connect again (1.3s before cull_task_1 expires), but close it directly
    connection_2 = context.page_connect("page-id-2")
    if close_first:
        cull_task_2 = context.page_close("page-id-2")
        await asyncio.sleep(0.05)
        context.page_disconnect("page-id-2", connection_2)
    else:
        context.page_disconnect("page-id-2", connection_2)
        await asyncio.sleep(0.05)
        cull_task_2 = context.page_close("page-id-2")
    assert cull_task_2 is not None
    assert not context.closed_event.is_set()
    # past the first cull's window (1.2 + 0.05 + 1.35 = 2.60s > 2.5s) and >1.1s before the second
    # cull fires (~3.70-3.75s), surviving a 1s event-loop stall on either sleep
    await asyncio.sleep(1.35)
    # but even though we closed, the first page is still in the disconnected state
    with pytest.raises(asyncio.CancelledError):
        await cull_task_1
    assert not context.closed_event.is_set()
    await cull_task_2
    assert context.closed_event.is_set()


@pytest.mark.skipif(on_windows, reason="This test is flaky on Windows")
async def test_kernel_lifecycle_reconnect_before_disconnect(short_cull_timeout):
    # When only the browser's side of a connection is dropped (by a proxy, or the network), the
    # browser reconnects right away, while the server only drops the old websocket once its ping
    # times out. The new websocket of the page then connects before the old one disconnects.
    websocket = Mock()
    context = kernel_context.initialize_virtual_kernel("session-id-1", "kernel-id-1", websocket)
    connection_old = context.page_connect("page-id-1")
    connection_new = context.page_connect("page-id-1")

    await context.page_disconnect("page-id-1", connection_old)
    # the page still has a connection, so it should not be disconnected, and the kernel not culled
    assert context.page_status["page-id-1"] == kernel_context.PageStatus.CONNECTED
    await asyncio.sleep(0.2 + 0.1)
    assert not context.closed_event.is_set()

    # only the last connection disconnects the page
    await context.page_disconnect("page-id-1", connection_new)
    assert context.page_status["page-id-1"] == kernel_context.PageStatus.CLOSED
    assert context.closed_event.is_set()


@pytest.mark.skipif(on_windows, reason="This test is flaky on Windows")
async def test_kernel_lifecycle_stray_disconnect_does_nothing(short_cull_timeout):
    websocket = Mock()
    context = kernel_context.initialize_virtual_kernel("session-id-1", "kernel-id-1", websocket)
    connection = context.page_connect("page-id-1")

    await context.page_disconnect("page-id-1", connection + 100)
    assert context.page_status["page-id-1"] == kernel_context.PageStatus.CONNECTED
    assert not context.closed_event.is_set()

    cull_task = context.page_disconnect("page-id-1", connection)
    context.page_disconnect("page-id-1", connection)
    assert context.page_status["page-id-1"] == kernel_context.PageStatus.DISCONNECTED
    await cull_task
    assert context.page_status["page-id-1"] == kernel_context.PageStatus.CLOSED
    assert context.closed_event.is_set()


@pytest.mark.skipif(on_windows, reason="This test is flaky on Windows")
async def test_kernel_lifecycle_close_beacon_with_two_open_websockets(short_cull_timeout):
    websocket = Mock()
    context = kernel_context.initialize_virtual_kernel("session-id-1", "kernel-id-1", websocket)
    connection_1 = context.page_connect("page-id-1")
    connection_2 = context.page_connect("page-id-1")

    context.page_close("page-id-1")
    assert context.page_status["page-id-1"] == kernel_context.PageStatus.CLOSED
    assert context.closed_event.is_set()

    context.page_disconnect("page-id-1", connection_1)
    context.page_disconnect("page-id-1", connection_2)


@pytest.mark.skipif(on_windows, reason="This test is flaky on Windows")
async def test_kernel_lifecycle_close_beacon_for_unknown_page():
    # A close beacon can name a page this kernel never saw, for instance when the beacon reaches
    # another server process that holds a stale copy of the kernel, or when the tab closes before
    # its websocket connects. That beacon should do nothing, and not raise a KeyError.
    websocket = Mock()
    context = kernel_context.initialize_virtual_kernel("session-id-1", "kernel-id-1", websocket)
    connection = context.page_connect("page-id-1")
    # the default cull timeout is long, so the cull cannot fire during this test
    context.page_disconnect("page-id-1", connection)
    cull_future = context._last_kernel_cull_future
    assert cull_future is not None

    context.page_close("page-id-unknown")
    assert "page-id-unknown" not in context.page_status
    assert context.page_status["page-id-1"] == kernel_context.PageStatus.DISCONNECTED
    # the cull of the disconnected page is not bumped
    assert context._last_kernel_cull_future is cull_future
    assert not context.closed_event.is_set()

    context.page_close("page-id-1")
    assert context.closed_event.is_set()


class WebsocketOpenUntilDropped(solara.server.websocket.WebsocketWrapper):
    def __init__(self):
        self.receiving = asyncio.Event()
        self.dropped = asyncio.Event()

    def send_text(self, data):
        pass

    def send_bytes(self, data):
        pass

    def close(self):
        self.dropped.set()

    async def receive(self):
        self.receiving.set()
        await self.dropped.wait()
        raise solara.server.websocket.WebSocketDisconnect()


@pytest.mark.skipif(on_windows, reason="This test is flaky on Windows")
async def test_app_loop_reconnect_before_disconnect(short_cull_timeout):
    # same as test_kernel_lifecycle_reconnect_before_disconnect, using the websocket handler
    websocket_old = WebsocketOpenUntilDropped()
    websocket_new = WebsocketOpenUntilDropped()

    def app_loop(websocket):
        return solara.server.server.app_loop(websocket, {}, {}, "session-id-1", "kernel-id-1", "page-id-1")

    handler_old = asyncio.create_task(app_loop(websocket_old))
    await websocket_old.receiving.wait()
    handler_new = asyncio.create_task(app_loop(websocket_new))
    await websocket_new.receiving.wait()
    context = kernel_context.contexts["kernel-id-1"]

    websocket_old.dropped.set()
    await handler_old
    assert context.page_status["page-id-1"] == kernel_context.PageStatus.CONNECTED
    await asyncio.sleep(0.2 + 0.1)
    assert not context.closed_event.is_set()
    assert not handler_new.done()

    websocket_new.dropped.set()
    await handler_new
    assert context.page_status["page-id-1"] == kernel_context.PageStatus.DISCONNECTED
    # the kernel is culled after the 0.2s cull window
    for _ in range(100):
        if context.closed_event.is_set():
            break
        await asyncio.sleep(0.02)
    assert context.closed_event.is_set()


def test_kernel_close_tolerates_concurrent_contexts_clear(monkeypatch):
    # Reproduces the TOCTOU race between VirtualKernelContext.close() (e.g. POST /_solara/api/close)
    # and AppScript.close() calling kernel_context.contexts.clear() between `contexts.get(self.id) is self`
    # and `del contexts[self.id]`. Previously, del raised KeyError after self.kernel was already None
    # and before closed_event.set(), so the second close() from AppScript.close() crashed with
    # AttributeError: 'NoneType' object has no attribute 'close'.
    class RacingContexts(dict):
        def __init__(self):
            super().__init__()
            self.cleared_on_get = False

        def get(self, key, default=None):
            value = super().get(key, default)
            if not self.cleared_on_get and key == "kernel-id-race" and value is not None:
                self.cleared_on_get = True
                # Simulate AppScript.close() clearing contexts right after the identity check.
                self.clear()
            return value

    racing = RacingContexts()
    monkeypatch.setattr(kernel_context, "contexts", racing)
    context = kernel_context.initialize_virtual_kernel("session-id-1", "kernel-id-race", Mock())
    assert racing["kernel-id-race"] is context

    # First close hits the simulated contexts.clear() race; must succeed and mark closed_event.
    context.close(reason="page-close")
    assert racing.cleared_on_get
    assert context.closed_event.is_set()
    assert "kernel-id-race" not in racing

    # Second close (as AppScript.close() does for captured context_values) must be a clean no-op.
    context.close()
    assert context.closed_event.is_set()


def test_on_kernel_start_closing_another_context_does_not_deadlock():
    # initialize_virtual_kernel holds _init_lock while constructing VirtualKernelContext,
    # whose __post_init__ invokes on_kernel_start callbacks. Closing another context inside
    # on_kernel_start must not deadlock on _init_lock.
    ctx_old = kernel_context.initialize_virtual_kernel("session-id-1", "kernel-id-deadlock-old", Mock())
    closed_once = False
    started: list = []
    errors: list = []

    def close_old_on_start():
        nonlocal closed_once
        if not closed_once:
            closed_once = True
            ctx_old.close()

    cleanup = solara.lab.on_kernel_start(close_old_on_start)

    def start_new():
        try:
            started.append(kernel_context.initialize_virtual_kernel("session-id-2", "kernel-id-deadlock-new", Mock()))
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=start_new, daemon=True)
    try:
        thread.start()
        thread.join(timeout=2)
        assert not thread.is_alive(), "initialize_virtual_kernel deadlocked when on_kernel_start closed another context"
        assert not errors, f"Unexpected error: {errors}"
        assert len(started) == 1
        assert ctx_old.closed_event.is_set()
    finally:
        cleanup()
        for ctx in started:
            if not ctx.closed_event.is_set():
                ctx.close()
        if not thread.is_alive() and not ctx_old.closed_event.is_set():
            ctx_old.close()


def test_kernel_close_closes_kernel_even_when_on_close_callback_raises(monkeypatch):
    # A failing on_close callback must not prevent later callbacks or self.kernel.close()
    # from running before closed_event.set() (otherwise the kernel leaks forever because
    # subsequent close() calls return early at closed_event.is_set()).
    context = kernel_context.initialize_virtual_kernel("session-id-1", "kernel-id-onclose-raises", Mock())
    ran: list = []
    kernel_closed: list = []
    real_kernel_close = context.kernel.close

    def tracked_kernel_close():
        kernel_closed.append(True)
        real_kernel_close()

    monkeypatch.setattr(context.kernel, "close", tracked_kernel_close)
    context.on_close(lambda: ran.append("ok"))

    def failing_cb():
        raise RuntimeError("boom in on_close")

    context.on_close(failing_cb)

    context.close()
    assert ran == ["ok"]
    assert kernel_closed == [True]
    assert context.kernel is None
    assert context.closed_event.is_set()
    assert "kernel-id-onclose-raises" not in kernel_context.contexts


def test_kernel_close_closes_kernel_when_on_close_callback_is_cancelled(monkeypatch):
    # asyncio.CancelledError is a BaseException: it passes the `except Exception` around each
    # callback. The kernel must still close before close() marks the context as closed.
    context = kernel_context.initialize_virtual_kernel("session-id-1", "kernel-id-onclose-cancelled", Mock())
    kernel_closed: list = []
    real_kernel_close = context.kernel.close

    def tracked_kernel_close():
        kernel_closed.append(True)
        real_kernel_close()

    monkeypatch.setattr(context.kernel, "close", tracked_kernel_close)

    def cancelled_cb():
        raise asyncio.CancelledError()

    context.on_close(cancelled_cb)

    with pytest.raises(asyncio.CancelledError):
        context.close()
    assert kernel_closed == [True]
    assert context.kernel is None
    assert context.closed_event.is_set()
    assert "kernel-id-onclose-cancelled" not in kernel_context.contexts
