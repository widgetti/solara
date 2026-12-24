import os
import threading
import webbrowser

import pytest

from solara.__main__ import cli
from solara.server import settings, telemetry


@pytest.mark.parametrize("host", ["localhost", "0.0.0.0"])
def test_run_auto_restart_opens_browser(tmp_path, monkeypatch, host):
    opened = threading.Event()
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.set())

    class ChangeReload:
        def __init__(self, config, target, sockets):
            self.sock = sockets[0]

        def run(self):
            # the real server runs in a child process, which starts listening on the shared socket
            try:
                assert not opened.wait(0.5), "browser opened before the server was listening"
                self.sock.listen()
                assert opened.wait(10), "browser was not opened"
            finally:
                self.sock.close()

    monkeypatch.setattr("uvicorn.supervisors.ChangeReload", ChangeReload)
    # `solara run` changes global state, restore it after the test
    for name in ["SOLARA_APP", "SERVER_NAME", "SERVER_PORT"]:
        monkeypatch.setenv(name, os.environ.get(name, ""))
    for obj, names in [
        (settings.main, ["mode", "use_pdb", "tracer", "timing"]),
        (settings.theme, ["loader", "variant"]),
        (settings.ssg, ["enabled"]),
        (settings.search, ["enabled"]),
        (settings.telemetry, ["mixpanel_enable"]),
        (telemetry, ["_auto_restart_enabled"]),
    ]:
        for name in names:
            monkeypatch.setattr(obj, name, getattr(obj, name))

    monkeypatch.chdir(tmp_path)
    app = tmp_path / "app.py"
    app.write_text("")
    cli.main(["run", str(app), "--auto-restart", "--host", host, "--port", "0", "--no-check-version"], standalone_mode=False)
