import os
import subprocess
import sys
import threading
import types
import webbrowser
from pathlib import Path

import pytest
import uvicorn
from uvicorn.main import STARTUP_FAILURE

from solara import __main__ as solara_main
from solara.__main__ import cli
from solara.server import settings, telemetry


@pytest.fixture
def restore_solara_run_state(monkeypatch):
    for name in ("SOLARA_APP", "SERVER_NAME", "SERVER_PORT"):
        if name in os.environ:
            monkeypatch.setenv(name, os.environ[name])
        else:
            monkeypatch.delenv(name, raising=False)
    for obj, names in [
        (settings.main, ("mode", "use_pdb", "tracer", "timing")),
        (settings.theme, ("loader", "variant")),
        (settings.ssg, ("enabled",)),
        (settings.search, ("enabled",)),
        (settings.telemetry, ("mixpanel_enable",)),
        (telemetry, ("_auto_restart_enabled",)),
    ]:
        for name in names:
            monkeypatch.setattr(obj, name, getattr(obj, name))


def test_run_exits_nonzero_when_server_never_started(tmp_path: Path, monkeypatch, restore_solara_run_state):
    opened = []
    crawled = []
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url))
    monkeypatch.setattr(solara_main, "ssg_crawl", lambda url: crawled.append(url))

    started_threads = []

    class TrackingThread(threading.Thread):
        def start(self):
            started_threads.append(self)
            super().start()

    class UnstartedServer:
        def __init__(self, config):
            self.config = config
            self.started = False

        def run(self):
            # Mimics uvicorn < 0.50 returning without raising after lifespan startup failure.
            return None

    monkeypatch.setattr(threading, "Thread", TrackingThread)
    monkeypatch.setattr(uvicorn, "Server", UnstartedServer)

    app = tmp_path / "app.py"
    app.write_text("")

    with pytest.raises(SystemExit) as exc_info:
        cli.main(["run", str(app), "--open", "--ssg", "--port", "0", "--no-check-version"], standalone_mode=False)

    assert exc_info.value.code == STARTUP_FAILURE
    assert opened == []
    assert crawled == []
    assert len(started_threads) == 2
    for thread in started_threads:
        thread.join(timeout=2)
        assert not thread.is_alive(), "background thread did not exit after startup failure"


def test_run_exits_zero_after_clean_shutdown(tmp_path: Path, monkeypatch, restore_solara_run_state):
    class StartedServer:
        def __init__(self, config):
            self.config = config
            self.started = False

        def run(self):
            self.started = True

    monkeypatch.setattr(uvicorn, "Server", StartedServer)

    app = tmp_path / "app.py"
    app.write_text("")

    cli.main(["run", str(app), "--no-open", "--port", "0", "--no-check-version"], standalone_mode=False)


def test_run_auto_restart_does_not_exit_when_parent_server_not_started(tmp_path: Path, monkeypatch, restore_solara_run_state):
    ran = []

    class FakeChangeReload:
        def __init__(self, config, target, sockets):
            self.sockets = sockets

        def run(self):
            ran.append(True)
            for sock in self.sockets:
                sock.close()

    monkeypatch.setattr("uvicorn.supervisors.ChangeReload", FakeChangeReload)
    monkeypatch.chdir(tmp_path)

    app = tmp_path / "app.py"
    app.write_text("")

    cli.main(["run", str(app), "--auto-restart", "--no-open", "--port", "0", "--no-check-version"], standalone_mode=False)
    assert ran == [True]


@pytest.mark.parametrize(
    "server_action,expected_exc,expected_code",
    [
        ("return_unstarted", SystemExit, STARTUP_FAILURE),
        ("exit_port_in_use", SystemExit, 1),
        ("raise_runtime_error", RuntimeError, None),
    ],
)
def test_run_qt_propagates_server_failure(tmp_path: Path, monkeypatch, restore_solara_run_state, server_action, expected_exc, expected_code):
    class FailingServer:
        def __init__(self, config):
            self.config = config
            self.started = False

        def run(self):
            if server_action == "return_unstarted":
                return None
            if server_action == "exit_port_in_use":
                sys.exit(1)
            raise RuntimeError("boom")

    monkeypatch.setattr(uvicorn, "Server", FailingServer)

    app = tmp_path / "app.py"
    app.write_text("")

    qt_called = []
    fake_qt = types.ModuleType("solara.server.qt")
    fake_qt.run_qt = lambda url: qt_called.append(url)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "solara.server.qt", fake_qt)

    with pytest.raises(expected_exc) as exc_info:
        cli.main(["run", str(app), "--qt", "--port", "0", "--no-check-version"], standalone_mode=False)

    assert qt_called == []
    if expected_code is not None:
        assert exc_info.value.code == expected_code


@pytest.mark.parametrize("extra_args", [["--no-open"], ["--qt"]])
def test_run_subprocess_exits_nonzero_on_startup_exception(tmp_path: Path, extra_args):
    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "index.py").write_text('import solara\n\nraise Exception("Error")\n\n@solara.component\ndef Page():\n    solara.Text("Hello World!")\n')

    result = subprocess.run(
        [sys.executable, "-m", "solara", "run", "--port=0", "--no-check-version", *extra_args, str(pages)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=20,
    )

    assert result.returncode == STARTUP_FAILURE
    assert "Exception: Error" in result.stderr
