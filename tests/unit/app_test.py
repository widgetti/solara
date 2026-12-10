import logging
import os
import sys
from pathlib import Path
from typing import List

import ipyvuetify as v
import ipywidgets
import pytest
import reacton.core

# import pytest
import solara

# import solara.server.app
from solara.server import reload
from solara.server.app import AppScript

logger = logging.getLogger("solara.server.app_test")


HERE = Path(__file__).parent
reload.reloader.start()


def test_notebook_element(kernel_context, no_kernel_context):
    name = str(HERE / "solara_test_apps" / "notebookapp_element.ipynb")
    app = AppScript(name)
    app.init()
    try:
        with kernel_context:
            el = app.run()
            assert isinstance(el, reacton.core.Element)
            el2 = app.run()
            assert el is el2
    finally:
        app.close()


def test_notebook_component(kernel_context, no_kernel_context):
    name = str(HERE / "solara_test_apps" / "notebookapp_component.ipynb")
    app = AppScript(name)
    app.init()
    try:
        with kernel_context:
            el = app.run()
            assert isinstance(el, reacton.core.Element)
            el2 = app.run()
            assert el is el2
    finally:
        app.close()


def test_notebook_widget(kernel_context, no_kernel_context):
    name = str(HERE / "solara_test_apps" / "notebookapp_widget.ipynb")
    app = AppScript(name)
    app.init()
    try:
        with kernel_context:
            el = app.run()
            root = solara.RoutingProvider(children=[el], routes=app.routes, pathname="/")
            _box, rc = solara.render(root, handle_error=False)
            widget1 = rc.find(ipywidgets.Button, description="Click me").widget
            assert isinstance(widget1, ipywidgets.Button)
            _box, rc = solara.render(root, handle_error=False)
            widget2 = rc.find(ipywidgets.Button, description="Click me").widget
        assert widget1 is not widget2
    finally:
        app.close()


def test_sidebar_single_file_multiple_routes(kernel_context, no_kernel_context):
    name = str(HERE / "solara_test_apps" / "single_file_multiple_routes.py")
    app = AppScript(name)
    app.init()
    try:
        with kernel_context:
            c = app.run()
            root = solara.RoutingProvider(children=[c], routes=app.routes, pathname="/")
            box, rc = solara.render(root, handle_error=False)
            assert rc.find(v.Slider, label="in sidebar")
    finally:
        app.close()


def test_sidebar_single_file(kernel_context, no_kernel_context):
    name = str(HERE / "solara_test_apps" / "single_file.py")
    app = AppScript(name)
    app.init()
    try:
        with kernel_context:
            c = app.run()
            root = solara.RoutingProvider(children=[c], routes=app.routes, pathname="/")
            box, rc = solara.render(root, handle_error=False)
            assert rc.find(v.Slider, label="in sidebar")
    finally:
        app.close()


def test_sidebar_single_file_missing(kernel_context, no_kernel_context):
    name = str(HERE / "solara_test_apps" / "single_file.py:doesnotexist")
    app = AppScript(name)
    app.init()
    try:
        with kernel_context:
            c = app.run()
            root = solara.RoutingProvider(children=[c], routes=app.routes, pathname="/")
            box, rc = solara.render(root, handle_error=False)
            assert "No object with name doesnotexist" in rc.find(v.Alert).widget.children[0]
    finally:
        app.close()


# these make other test fail on CI (vaex is used, which causes a blake3 reload, which fails)
def test_watch_module_reload(tmpdir, kernel_context, extra_include_path, no_kernel_context):
    import ipyvuetify as v

    with extra_include_path(str(tmpdir)):
        py_file = tmpdir / "test.py"
        py_mod_file = tmpdir / "somemod.py"

        logger.info("writing files")
        with open(py_mod_file, "w") as f:
            f.write("import ipyvuetify as v; page = v.Btn.element(children=['first'])\n")
        with open(py_file, "w") as f:
            f.write("import somemod; page=somemod.page\n")

        logger.info("wrote files")

        app = AppScript(f"{py_file}")
        app.init()
        try:
            result = app.run()
            assert "somemod" in sys.modules
            assert "somemod" in reload.reloader.watched_modules
            somemod1 = sys.modules["somemod"]
            root = solara.RoutingProvider(children=[result], routes=app.routes, pathname="/")
            box, rc = solara.render(root, handle_error=False)
            assert rc.find(v.Btn, children=["first"])
            # assert result.component.widget == v.Btn

            # Atomically replace the module file so watchdog cannot observe a transiently
            # 0-byte file between open(..., "w") truncation and write/close, and clear any
            # stale reload_event_next before triggering the reload.
            tmp_mod_file = tmpdir / "somemod.py.tmp"
            with open(tmp_mod_file, "w") as f:
                f.write("import ipyvuetify as v; page = v.Card.element(children=['second'])\n")
            reload.reloader.reload_event_next.clear()
            os.replace(tmp_mod_file, py_mod_file)
            # wait for the event to trigger, with a timeout so a missed event gives a clear
            # failure instead of a pytest-timeout hang
            assert reload.reloader.reload_event_next.wait(timeout=30), "timed out waiting for reload event after modifying somemod.py"
            # assert "somemod" not in sys.modules
            # breakpoint()
            result = app.run()
            somemod2 = sys.modules.get("somemod")
            assert somemod1 is not somemod2
            assert somemod2 is not None
            root = solara.RoutingProvider(children=[result], routes=app.routes, pathname="/")
            box, rc = solara.render(root, handle_error=False)
            assert rc.find(v.Card, children=["second"])
        finally:
            app.close()
            if "somemod" in sys.modules:
                del sys.modules["somemod"]
            reload.reloader.watched_modules.remove("somemod")


def test_watcher_detects_same_mtime_size_change_and_created_event(tmp_path, monkeypatch):
    if reload.NO_WATCHDOG:
        pytest.skip("watchdog not installed")
    import watchdog.events

    target = tmp_path / "mod.py"
    target.write_text("page = 1\n")
    changes: List[str] = []
    # Do not start a background OS observer so only the explicit events below drive the watcher.
    monkeypatch.setattr(reload.WatcherWatchdog, "watch_directory", lambda self, directory: None)
    watcher = reload.WatcherWatchdog([str(target)], changes.append)
    real_target = os.path.abspath(os.path.realpath(str(target)))
    st0 = os.stat(real_target)

    # Duplicate event with identical stat must not trigger a reload.
    watcher._handle_possible_change(real_target)
    assert changes == []

    # Non-atomic truncate-then-write within the same mtime tick (e.g. O_TRUNC to 0 bytes,
    # then write completing in the same filesystem tick): both size transitions must fire.
    target.write_text("")
    os.utime(real_target, ns=(st0.st_atime_ns, st0.st_mtime_ns))
    watcher._handle_possible_change(real_target)
    assert changes == [real_target]

    target.write_text("page = 2222222222\n")
    os.utime(real_target, ns=(st0.st_atime_ns, st0.st_mtime_ns))
    watcher._handle_possible_change(real_target)
    assert changes == [real_target, real_target]

    # Atomic replace reported as FileCreatedEvent (as on macOS FSEvents / Windows)
    # even with the same mtime must also trigger a reload. The new file has the same size,
    # so only the inode tells the two apart.
    replacement = tmp_path / "mod.py.tmp"
    replacement.write_text("page = 3333333333\n")
    os.utime(replacement, ns=(st0.st_atime_ns, st0.st_mtime_ns))
    os.replace(replacement, real_target)
    watcher.on_created(watchdog.events.FileCreatedEvent(real_target))
    assert changes == [real_target, real_target, real_target]


# def test_script_reload_component(tmpdir, kernel_context, extra_include_path, no_kernel_context):
#     import ipyvuetify as v

#     with extra_include_path(str(tmpdir)):
#         py_file = tmpdir / "test.py"

#         logger.info("writing files")
#         with open(py_file, "w") as f:
#             f.write("import reacton.ipyvuetify as v; Page = v.Btn\n")

#         app = AppScript(f"{py_file}")
#         try:
#             result = app.run()
#             assert result().component.widget == v.Btn
#             with open(py_file, "w") as f:
#                 f.write("import reacton.ipyvuetify as v; Page = v.Slider\n")
#             # wait for the event to trigger
#             reload.reloader.reload_event_next.wait()
#             # assert "somemod" not in sys.modules
#             # breakpoint()
#             result = app.run()
#             assert result().component.widget == v.Slider
#         finally:
#             app.close()


# def test_watch_module_import_error(tmpdir, kernel_context, extra_include_path, no_kernel_context):
#     import ipyvuetify as v

#     with extra_include_path(str(tmpdir)):
#         py_file = tmpdir / "test.py"
#         py_mod_file = tmpdir / "somemod2.py"

#         logger.info("writing files")
#         with open(py_mod_file, "w") as f:
#             f.write("import ipyvuetify as v; App = v.Btn.element\n")
#         with open(py_file, "w") as f:
#             f.write("import somemod2; app=somemod2.App\n")

#         logger.info("wrote files")

#         app = AppScript(f"{py_file}")
#         try:
#             result = app.run()
#             assert "somemod2" in sys.modules
#             assert "somemod2" in reload.reloader.watched_modules
#             assert result().component.widget == v.Btn

#             # syntax error
#             with open(py_mod_file, "w") as f:
#                 f.write("import ipyvuetify as v; App !%#$@= v.Card.element\n")
#             reload.reloader.reload_event_next.wait()
#             with pytest.raises(SyntaxError):
#                 result = app.run()

#             with open(py_mod_file, "w") as f:
#                 f.write("import ipyvuetify as v; App = v.Card.element\n")
#             reload.reloader.reload_event_next.wait()
#             result = app.run()
#             assert "somemod2" in sys.modules
#             assert result().component.widget == v.Card
#         finally:
#             app.close()
#             del sys.modules["somemod2"]
#             reload.reloader.watched_modules.remove("somemod2")
