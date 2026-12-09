from unittest.mock import Mock

import IPython.display

from solara.server import kernel, kernel_context


def test_shell(no_kernel_context):
    ws1 = Mock()
    ws2 = Mock()
    kernel1 = kernel.Kernel()
    kernel2 = kernel.Kernel()
    kernel1.session.websockets.add(ws1)
    kernel2.session.websockets.add(ws2)
    context1 = kernel_context.VirtualKernelContext(id="1", kernel=kernel1, session_id="session-1")
    context2 = kernel_context.VirtualKernelContext(id="2", kernel=kernel2, session_id="session-2")

    with context1:
        IPython.display.display("test1")
        assert ws1.send.call_count == 1
        assert ws2.send.call_count == 0
    with context2:
        IPython.display.display("test1")
        assert ws1.send.call_count == 1
        assert ws2.send.call_count == 1


def test_shell_history_manager_makes_no_cyclic_garbage():
    import gc

    from solara.server.shell import NoHistoryManager, SolaraInteractiveShell

    shell = SolaraInteractiveShell()
    history_manager = shell.history_manager  # type: ignore[has-type]
    assert isinstance(history_manager, NoHistoryManager)
    gc.collect()
    gc.disable()
    try:
        gc.set_debug(gc.DEBUG_SAVEALL)
        # what IPython does with it when it resets, stores a cell and looks back
        history_manager.reset(new_session=False)
        history_manager.store_inputs(1, "x = 1")
        history_manager.store_output(1)
        assert list(history_manager.get_tail(10)) == []
        assert list(history_manager.get_range_by_str("1-2")) == []
        history_manager.end_session()
        del history_manager
        gc.collect()
        garbage = sorted(type(obj).__name__ for obj in gc.garbage)
    finally:
        gc.set_debug(0)
        gc.garbage.clear()
        gc.enable()
    assert garbage == []


def test_shell_creation_leaves_no_cyclic_garbage():
    import gc

    from solara.server.shell import SolaraInteractiveShell

    SolaraInteractiveShell()  # the first shell fills module level caches
    gc.collect()
    gc.disable()
    try:
        gc.set_debug(gc.DEBUG_SAVEALL)
        shell = SolaraInteractiveShell()
        gc.collect()
        garbage = sorted(type(obj).__name__ for obj in gc.garbage)
    finally:
        gc.set_debug(0)
        gc.garbage.clear()
        gc.enable()
    assert garbage == []
    magics_manager = shell.magics_manager
    assert magics_manager is not None
    assert magics_manager.registry["ScriptMagics"].script_magics == []
    assert "script" in magics_manager.magics["cell"]


def test_kernel_shell_is_lazy_and_closes_cleanly():
    k = kernel.Kernel()
    assert k._shell is None
    k.close()
    assert k._shell is None
    assert k.shell is None


def test_kernel_lazy_shell_forwards_buffered_set_parent():
    k = kernel.Kernel()
    try:
        parent = {"header": {"msg_id": "parent-123"}}
        k.set_parent(b"", parent, channel="shell")
        assert k._shell is None
        shell = k.shell
        assert shell is not None
        assert shell.display_pub.session is k.session
        assert shell.display_pub.pub_socket is k.iopub_socket
        assert shell.display_pub.parent_header["msg_id"] == "parent-123"
    finally:
        k.close()
    assert k.shell is None


def test_kernel_lazy_shell_concurrent_init_creates_one_shell():
    import threading

    k = kernel.Kernel()
    try:
        barrier = threading.Barrier(4)
        results = []

        def worker():
            barrier.wait()
            results.append(k.shell)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(results) == 4
        assert all(r is results[0] and r is not None for r in results)
    finally:
        k.close()


def test_thread_spawn_and_fake_ipython_keep_shell_lazy(no_kernel_context):
    import threading

    from IPython import get_ipython

    ws = Mock()
    k = kernel.Kernel()
    k.session.websockets.add(ws)
    ctx = kernel_context.VirtualKernelContext(id="lazy-thread", kernel=k, session_id="s-lazy")
    try:
        with ctx:
            ip = get_ipython()
            assert ip is not None
            assert k._shell is None

            ran = threading.Event()
            t = threading.Thread(target=ran.set)
            t.start()
            t.join(timeout=5)
            assert ran.is_set()
            assert k._shell is None

            # A worker thread that does call display() still gets display_in_reacton_hook automatically.
            hook_present = []

            def display_worker():
                IPython.display.display("from-worker")
                hook_present.append(k.shell.display_in_reacton_hook in k.shell.display_pub._hooks)

            t2 = threading.Thread(target=display_worker)
            t2.start()
            t2.join(timeout=5)
            assert hook_present == [True]
            assert ws.send.call_count == 1
            # _thread_local must already be materialized on display_pub before threads share the shell
            assert k.shell.display_pub.trait_has_value("_thread_local")
    finally:
        ctx.close()
