import socket
import urllib.request

import pytest

flask = pytest.importorskip("flask")


def test_server_flask_serves_on_ipv4_when_the_ipv6_port_is_taken():
    import solara.server.flask

    blocker = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    try:
        blocker.bind(("::1", 0))
    except OSError:
        blocker.close()
        pytest.skip("this host has no IPv6 loopback")
    blocker.listen()
    port = blocker.getsockname()[1]

    app = flask.Flask(__name__)

    @app.route("/")
    def index():
        return "ok"

    # host="localhost" makes the server bind 127.0.0.1 and ::1; the bind on ::1 fails here
    server = solara.server.flask.ServerFlask(port=port, flask_app=app)
    try:
        server.serve_threaded()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as response:
            assert response.read() == b"ok"
    finally:
        server.stop_serving()
        blocker.close()
    assert server.stopped.wait(10)


def test_server_flask_does_not_call_getfqdn_on_bind(monkeypatch):
    import solara.server.flask

    calls = []

    def fake_getfqdn(name=""):
        calls.append(name)
        return name or "localhost"

    monkeypatch.setattr(socket, "getfqdn", fake_getfqdn)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    app = flask.Flask(__name__)

    @app.route("/")
    def index():
        return "ok"

    server = solara.server.flask.ServerFlask(port=port, flask_app=app)
    try:
        server.serve_threaded()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as response:
            assert response.read() == b"ok"
    finally:
        server.stop_serving()
    assert server.stopped.wait(10)
    assert calls == []
