import asyncio
import gc
import json
import threading
import weakref
from datetime import datetime
from typing import Any, List
from unittest.mock import Mock

import pytest

from solara.server.kernel import SessionWebsocket
import numpy as np


def test_session_datetime():
    # some libraries, such as plotly may put datetime objects in the json content
    class Dummy:
        pass

    websocket = Mock()
    stream = Dummy()
    stream.channel = "iopub"  # type: ignore
    session = SessionWebsocket()
    session.websockets.add(websocket)
    session.send(stream, {"msg_type": "test", "content": {"data": "test"}, "somedate": datetime.now()})  # type: ignore
    websocket.send.assert_called_once()


def test_numpy_scalar():
    class Dummy:
        pass

    websocket = Mock()
    stream = Dummy()
    stream.channel = "iopub"  # type: ignore
    session = SessionWebsocket()
    session.websockets.add(websocket)
    v = np.int64(42)
    session.send(stream, {"msg_type": "test", "content": {"a_numpy_scalar": v}})  # type: ignore
    websocket.send.assert_called_once()
    json_string = websocket.send.call_args[0][0]
    json_data = json.loads(json_string)
    assert json_data["content"]["a_numpy_scalar"] == 42


def test_comm_close_after_kernel_closed(kernel_context, no_kernel_context):
    # A widget can be closed after its kernel closed (__del__ when the garbage
    # collector finds it) or from a thread bound to a different kernel: the
    # context-based get_comm_manager() then resolves to a manager that never
    # registered the comm, and upstream unregister_comm raises KeyError. That
    # noise surfaces as unraisable exceptions burying real errors in teardown
    # output; closing a comm must be safe regardless of the current context.
    import comm

    from solara.server import kernel as kernel_mod
    from solara.server.kernel_context import VirtualKernelContext

    context = VirtualKernelContext(id="comm-close", kernel=kernel_mod.Kernel(), session_id="comm-close-session")
    with context:
        c = comm.create_comm(target_name="test")
    # outside the context now: get_comm_manager() resolves to the global manager,
    # which never saw this comm
    c.close()


def test_comm_info_request_filters_on_target_name():
    # The widget manager's fetchAll (_loadFromKernel) asks for comms with
    # target_name="jupyter.widget" and then sends request_state to every comm id
    # in the reply. The solara.control comm (run/reload/app-status) must therefore
    # never appear in that reply: it does not speak the widget protocol, so each
    # leaked id produces an "Unknown comm method called on solara.control comm:
    # request_state" error on the server (seen in production since the reconnect
    # state machine started calling fetchAll on every hot reconnect).
    from unittest.mock import Mock

    from solara.server import kernel as kernel_mod
    from solara.server.server import process_kernel_messages

    kernel = kernel_mod.Kernel()
    try:
        websocket = Mock()
        kernel.session.websockets.add(websocket)
        kernel.shell_stream = kernel_mod.WebsocketStreamWrapper(websocket, "shell")
        kernel.comm_manager.comms["widget-comm-id"] = Mock(target_name="jupyter.widget")  # type: ignore
        kernel.comm_manager.comms["control-comm-id"] = Mock(target_name="solara.control")  # type: ignore

        msg = kernel.session.msg("comm_info_request", content={"target_name": "jupyter.widget"})
        msg["channel"] = "shell"
        process_kernel_messages(kernel, msg)

        replies = [json.loads(call.args[0]) for call in websocket.send.call_args_list]
        comm_info_replies = [m for m in replies if m["header"]["msg_type"] == "comm_info_reply"]
        assert len(comm_info_replies) == 1
        comms = comm_info_replies[0]["content"]["comms"]
        assert comms == {"widget-comm-id": {"target_name": "jupyter.widget"}}
    finally:
        kernel.comm_manager.comms.clear()  # type: ignore
        kernel.close()


def test_reconnect_moves_the_kernel_to_the_event_loop_of_the_new_connection(no_kernel_context):
    import asyncio

    from solara.server import kernel_context

    def connect_on_its_own_loop():
        # threaded mode: each websocket connection runs on an event loop of its own
        loop = asyncio.new_event_loop()

        async def connect():
            return kernel_context.initialize_virtual_kernel("session-loop", "kernel-loop", Mock())

        return loop.run_until_complete(connect()), loop

    context, first_loop = connect_on_its_own_loop()
    second_loop = None
    try:
        assert context.event_loop is first_loop
        first_loop.close()  # the websocket disconnected, and its loop with it
        reconnected, second_loop = connect_on_its_own_loop()
        assert reconnected is context
        assert context.event_loop is second_loop
    finally:
        if second_loop is not None:
            second_loop.close()
        for live_context in list(kernel_context.contexts.values()):
            live_context.close()


def test_restart_initialization_error_does_not_wedge_close(no_kernel_context):
    from solara.server import kernel as kernel_mod
    from solara.server.kernel_context import VirtualKernelContext

    context = VirtualKernelContext(id="restart-init-error", kernel=kernel_mod.Kernel(), session_id="session")

    def fail():
        raise RuntimeError("restart initialization failed")

    context.__post_init__ = fail  # type: ignore
    with pytest.raises(RuntimeError, match="restart initialization failed"):
        context.restart()

    context.close()
    assert context.closed_event.wait(timeout=5)


def test_reconnect_with_other_session_id_raises_session_id_mismatch(no_kernel_context):
    from solara.server import kernel_context

    kernel_context.initialize_virtual_kernel("session-a", "kernel-mismatch", Mock())
    try:
        websocket = Mock()
        # the session cookie got lost or changed: the reconnect brings a different session id
        with pytest.raises(kernel_context.SessionIdMismatchError):
            kernel_context.initialize_virtual_kernel("session-b", "kernel-mismatch", websocket)
        websocket.send_text.assert_called_once()
        message = websocket.send_text.call_args[0][0]
        assert "please reload the page" in message
        # the client sees this message, so it must not echo the session ids
        assert "session-a" not in message and "session-b" not in message
        # the existing kernel stays with its own session
        assert kernel_context.contexts["kernel-mismatch"].session_id == "session-a"
    finally:
        for live_context in list(kernel_context.contexts.values()):
            live_context.close()


def _open_use_and_close_kernel(id: str) -> None:
    import IPython.display

    from solara.server import kernel as kernel_mod
    from solara.server.kernel_context import VirtualKernelContext

    context = VirtualKernelContext(id=id, kernel=kernel_mod.Kernel(), session_id=f"{id}-session")
    with context:
        # display creates the formatters that are made on first use
        IPython.display.display("text")
        IPython.display.display(IPython.display.HTML("<b>html</b>"))
    with context:
        context.close()


def test_closed_kernel_is_freed_without_gc(no_kernel_context):
    # A closed kernel that is part of a reference cycle waits for the cycle gc, which pauses
    # all threads. Refcounting should free the kernel and its shell as soon as it is closed.
    import gc

    _open_use_and_close_kernel("gc-warmup")  # the first kernel fills module level caches
    gc.collect()
    gc.disable()
    try:
        gc.set_debug(gc.DEBUG_SAVEALL)
        _open_use_and_close_kernel("gc-check")
        gc.collect()
        garbage = sorted(f"{type(obj).__module__}.{type(obj).__qualname__}" for obj in gc.garbage)
    finally:
        gc.set_debug(0)
        gc.garbage.clear()
        gc.enable()
    assert garbage == []


def test_late_display_and_print_after_kernel_close(no_kernel_context):
    # A thread of a kernel can outlive it: it can display or print after the kernel closed,
    # and it unregisters its display hook when it ends.
    import threading

    import IPython.display

    from solara.server import kernel as kernel_mod
    from solara.server.kernel_context import VirtualKernelContext

    context = VirtualKernelContext(id="late-display", kernel=kernel_mod.Kernel(), session_id="late-display-session")
    closed = threading.Event()
    errors: List[BaseException] = []

    def run():
        closed.wait(5)
        try:
            IPython.display.display("late")
            print("late")  # noqa: T201
        except BaseException as e:  # noqa: B036
            errors.append(e)

    thread_errors: List[BaseException] = []
    excepthook_original = threading.excepthook

    def excepthook(args):
        if args.exc_value is not None:
            thread_errors.append(args.exc_value)

    threading.excepthook = excepthook
    try:
        with context:
            thread = threading.Thread(target=run)
            thread.start()
        with context:
            context.close()
        closed.set()
        thread.join(5)
    finally:
        threading.excepthook = excepthook_original
    assert not thread.is_alive()
    assert errors == []
    assert thread_errors == []


def test_kernel_context_tls_coherence_across_threads_and_async(no_kernel_context):
    import solara
    from solara.server import kernel as kernel_mod
    from solara.server import kernel_context

    ctx1 = kernel_context.VirtualKernelContext(id="tls-1", kernel=kernel_mod.Kernel(), session_id="tls-s1")
    ctx2 = kernel_context.VirtualKernelContext(id="tls-2", kernel=kernel_mod.Kernel(), session_id="tls-s2")
    r = solara.reactive(10)

    # Nested sync contexts, without_context, and Reactive.value / peek fast path
    with ctx1:
        assert kernel_context.get_current_context() is ctx1
        assert r.value == 10
        r.value = 11
        assert r.value == 11
        assert r.peek() == 11
        with ctx2:
            assert kernel_context.get_current_context() is ctx2
            assert r.value == 10
            r.value = 22
            assert r.value == 22
        assert kernel_context.get_current_context() is ctx1
        assert r.value == 11
        with kernel_context.without_context():
            assert not kernel_context.has_current_context()
        assert kernel_context.get_current_context() is ctx1

    # Cross-thread set_context_for_thread / clear_context_for_thread invalidation
    seen: List[Any] = []
    ready = threading.Event()
    proceed = threading.Event()

    def worker():
        seen.append(kernel_context.has_current_context())
        ready.set()
        proceed.wait(5)
        seen.append(kernel_context.get_current_context() if kernel_context.has_current_context() else None)

    t = threading.Thread(target=worker)
    t.current_context = None  # type: ignore
    t.start()
    ready.wait(5)
    kernel_context.set_context_for_thread(ctx1, t)
    proceed.set()
    t.join(5)
    kernel_context.clear_context_for_thread(t)
    assert seen == [False, ctx1]

    # Async tasks interleaving `async with ctx` on the same event-loop thread
    async def check_async(first_ctx, second_ctx):
        async def task_fn(ctx, expected):
            async with ctx:
                await asyncio.sleep(0.01)
                assert kernel_context.get_current_context() is ctx
                assert r.value == expected

        await asyncio.gather(task_fn(first_ctx, 11), task_fn(second_ctx, 22))

        # Child task created inside `async with` inherits async_stack and must not see outer sync ctx after parent exits
        ev = asyncio.Event()

        async def child():
            await ev.wait()
            assert not kernel_context.has_current_context()

        async with first_ctx:
            child_task = asyncio.create_task(child())
        with second_ctx:
            assert kernel_context.get_current_context() is second_ctx
            ev.set()
            await child_task

    # Ensure kernel_context_stack is initialized for __aexit__ (pre-existing requirement)
    with ctx1:
        asyncio.run(check_async(ctx1, ctx2))

    # Subclass overriding get() must not be bypassed by Reactive.value fast path
    class DoubleReactive(solara.Reactive[int]):
        def get(self, add_watch=None) -> int:
            return super().get(add_watch=add_watch) * 2

    dr = DoubleReactive(5)
    with ctx1:
        assert dr.value == 10

    # Cached Context on RenderContext must not retain a strong ref to a closed kernel
    rc_dummy = type("DummyRC", (), {})()
    c_cached = solara.toestand._get_or_create_context(rc_dummy, ctx2)
    assert solara.toestand._get_or_create_context(rc_dummy, ctx2) is c_cached
    ctx2_ref = weakref.ref(ctx2)
    with ctx1:
        ctx1.close()
    with ctx2:
        ctx2.close()
    del ctx2
    del c_cached
    gc.collect()
    assert ctx2_ref() is None
