import os
import sys
import threading
import time
import traceback
from typing import List

import pytest

import solara.server.app
import solara.server.kernel_context
from solara.server import kernel, reload
from solara.server.kernel_context import VirtualKernelContext


_exitstatus = 0
_RELOADER_CLOSE_TIMEOUT = 4.0
_RELOADER_OBSERVER_BUDGET = 3.0


def pytest_sessionfinish(session, exitstatus):
    global _exitstatus
    _exitstatus = int(exitstatus)


def pytest_unconfigure(config):
    # Stop and join watchdog observer threads (FSEvents on macOS) before interpreter shutdown
    # so a running C-extension callback thread cannot segfault during Py_FinalizeEx.
    # Run the whole clean-up in a daemon thread with a bounded join because watchdog's
    # unschedule_all() joins emitters without a timeout and could otherwise block exit.
    # All per-observer joins share a 3s deadline so they fit inside the 4s outer join.
    errors: List[BaseException] = []

    def _stop_reloader():
        try:
            deadline = time.monotonic() + _RELOADER_OBSERVER_BUDGET
            reload.reloader.close()
            for observer in getattr(reload.reloader.watcher, "observers", ()):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if observer.is_alive():
                    observer.join(timeout=remaining)
        except BaseException as exc:
            errors.append(exc)

    closer = threading.Thread(target=_stop_reloader, name="solara-reloader-close", daemon=True)
    closer.start()
    closer.join(timeout=_RELOADER_CLOSE_TIMEOUT)

    # a clean-up error must fail the run on every exit path below, also the ones that skip pytest
    status = _exitstatus or (1 if errors else 0)
    for exc in errors:
        sys.stderr.write("ERROR: reloader clean-up raised:\n" + "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))

    if closer.is_alive() or any(o.is_alive() for o in getattr(reload.reloader.watcher, "observers", ())):
        sys.stderr.write(
            f"WARNING: reloader clean-up did not stop watchdog observer thread(s) within {_RELOADER_CLOSE_TIMEOUT:g}s; "
            f"forcing exit with status {status} so the interpreter does not finalize with live watchdog threads.\n"
        )
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(status)

    # On Windows CI, lingering non-daemon threads (from websockets/ipykernel)
    # keep the Python process alive for hours after pytest has reported all
    # tests passed. Force-exit with the correct status so the job completes.
    # This must happen in pytest_unconfigure, not pytest_sessionfinish: sessionfinish hooks run
    # *inside* the terminal reporter's hookwrapper, so exiting there kills pytest before the
    # FAILURES section and summary are printed (which made Windows CI failures undiagnosable).
    if sys.platform == "win32" and os.environ.get("CI"):
        # os._exit skips buffer flushing, and stdout is block-buffered on CI (a pipe)
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(status)

    if errors:
        raise errors[0]


@pytest.fixture(autouse=True)
def kernel_context():
    kernel_shared = kernel.Kernel()
    context = VirtualKernelContext(id="1", kernel=kernel_shared, session_id="session-1")
    try:
        with context:
            yield context
    finally:
        with context:
            context.close()


@pytest.fixture()
def no_kernel_context(kernel_context):
    context = solara.server.kernel_context.get_current_context()
    solara.server.kernel_context.set_current_context(None)
    try:
        yield
    finally:
        solara.server.kernel_context.set_current_context(context)
