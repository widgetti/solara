import asyncio
import logging
import os
import socket
import socketserver
import threading
from http.server import HTTPServer
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import urlparse
from uuid import uuid4

import flask
import simple_websocket
from flask import Blueprint, Flask, abort, g, request, send_from_directory, url_for
from flask_sock import Sock
from wsproto.events import CloseConnection

try:
    import solara_enterprise  # type: ignore

    del solara_enterprise

    has_solara_enterprise = True
except ImportError:
    has_solara_enterprise = False

if has_solara_enterprise:
    from solara_enterprise.auth.flask import allowed  # type: ignore
    from solara_enterprise.auth.flask import (
        authorize,
        get_user,
        init_flask,
        login,
        logout,
    )
else:

    def allowed():
        return True


import solara
import solara.settings
from solara.server.threaded import ServerBase

from . import app as appmod
from . import cdn_helper, kernel_context, request_guard, server, settings, vue_templates, websocket, websocket_origin

os.environ["SERVER_SOFTWARE"] = "solara/" + str(solara.__version__)

logger = logging.getLogger("solara.server.flask")
blueprint = Blueprint("blueprint-solara", __name__)
websocket_extension = Sock()


class WebsocketWrapper(websocket.WebsocketWrapper):
    ws: simple_websocket.Server

    def __init__(self, ws: simple_websocket.Server) -> None:
        self.ws = ws
        self.lock = threading.Lock()

    def close(self):
        with self.lock:
            self.ws.close()

    def send_text(self, data: str) -> None:
        with self.lock:
            try:
                self.ws.send(data)
            except simple_websocket.ws.ConnectionClosed:
                raise websocket.WebSocketDisconnect()

    def send_bytes(self, data: bytes) -> None:
        with self.lock:
            try:
                self.ws.send(data)
            except simple_websocket.ws.ConnectionClosed:
                raise websocket.WebSocketDisconnect()

    async def receive(self):
        from anyio import to_thread

        try:
            return await to_thread.run_sync(lambda: self.ws.receive())  # type: ignore
        except simple_websocket.ws.ConnectionClosed:
            raise websocket.WebSocketDisconnect()


class ServerFlask(ServerBase):
    server: Any
    name = "flask"

    def __init__(self, port: int, host: str = "localhost", flask_app=None, url_prefix="", **kwargs):
        super().__init__(port, host, **kwargs)
        self.app = flask_app or app
        self.url_prefix = url_prefix
        self.server = None
        self._extra_servers: List[HTTPServer] = []

    def has_started(self):
        return server.is_ready(f"http://{self.host}:{self.port}{self.url_prefix}")

    def signal_stop(self):
        if self.server:
            assert isinstance(self.server, HTTPServer)
            self.server.shutdown()  # type: ignore
        for extra in list(self._extra_servers):
            extra.shutdown()

    def serve(self):
        from werkzeug.serving import ThreadedWSGIServer

        class _LoopbackSafeWSGIServer(ThreadedWSGIServer):
            def server_bind(self):
                # Skip HTTPServer.server_bind's socket.getfqdn(host) reverse DNS lookup,
                # which stalls ~35s per bind on macOS for loopback addresses.
                socketserver.TCPServer.server_bind(self)
                if isinstance(self.server_address, tuple):
                    host, port = self.server_address[:2]
                    self.server_name = str(host)
                    self.server_port = port
                else:
                    self.server_name = str(self.server_address)
                    self.server_port = 0

        extra_threads: List[threading.Thread] = []
        if self.host == "localhost":
            # Match ServerStarlette (uvicorn): bind both IPv4 and IPv6 loopback.
            # On Windows, "localhost" resolves to ::1 first, so an IPv4-only Flask
            # server stalls every new client connection for ~2s waiting for ::1 to fail.
            self.server = _LoopbackSafeWSGIServer("127.0.0.1", self.port, self.app)
            try:
                ipv6_server = _LoopbackSafeWSGIServer("::1", self.port, self.app)
            except (OSError, SystemExit):
                # no IPv6 loopback, or the port is taken there: we still serve on IPv4.
                # werkzeug turns a failed bind into SystemExit
                ipv6_server = None
            if ipv6_server is not None:
                assert isinstance(ipv6_server, HTTPServer)
                self._extra_servers.append(ipv6_server)
                thread = threading.Thread(
                    target=ipv6_server.serve_forever,
                    kwargs={"poll_interval": 0.05},
                    name="test-server-thread-ipv6",
                    daemon=True,
                )
                thread.start()
                extra_threads.append(thread)
        else:
            self.server = _LoopbackSafeWSGIServer(self.host, self.port, self.app)

        assert isinstance(self.server, HTTPServer)
        self.started.set()
        try:
            self.server.serve_forever(poll_interval=0.05)  # type: ignore
        finally:
            self.server.server_close()
            for extra in list(self._extra_servers):
                extra.shutdown()
            for thread in extra_threads:
                thread.join(5)
            for extra in list(self._extra_servers):
                extra.server_close()
            self._extra_servers.clear()


def _refuse_guard():
    if request_guard.current is not None:
        raise RuntimeError("solara.server.guard is not supported with Flask, use the Starlette server")


@blueprint.route("/jupyter/api/kernels/<id>")
def kernels(id):
    _refuse_guard()
    if not allowed():
        abort(401)
    return {"name": "lala", "id": "dsa"}


def _resolve_flask_root_path() -> str:
    if settings.main.root_path is not None:
        return settings.main.root_path.rstrip("/")
    raw_root_path = url_for("blueprint-solara.read_root")
    validated = server.validate_root_path(raw_root_path)
    if validated is None:
        logger.warning("ignoring invalid flask root_path %r", server.truncate_log_value(raw_root_path))
        return ""
    return validated


def _resolve_flask_base_url(root_path: str) -> str:
    if settings.main.base_url:
        base_url = settings.main.base_url
        return base_url if base_url.endswith("/") else base_url + "/"
    forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",", 1)[0].strip().lower()
    scheme = "https" if forwarded_proto == "https" else request.scheme
    return f"{scheme}://{request.host}{root_path.rstrip('/')}/"


@websocket_extension.route("/jupyter/api/kernels/<kernel_id>/<name>")
def kernels_connection(ws: simple_websocket.Server, kernel_id: str, name: str):
    # first, before auth: only the app's own pages may open the kernel websocket
    hidden_origin = g.pop("solara_websocket_origin", None)
    if hidden_origin is not None:
        request.environ["HTTP_ORIGIN"] = hidden_origin
    # always check the header itself, so that we never skip the check when hide_websocket_origin did not run
    origin = request.headers.get("Origin")
    host = request.headers.get("Host")
    forwarded_proto = request.headers.get("X-Forwarded-Proto")
    forwarded_host = request.headers.get("X-Forwarded-Host")
    forwarded_port = request.headers.get("X-Forwarded-Port")
    if not websocket_origin.check_origin(
        origin,
        host,
        scheme=request.scheme,
        forwarded_proto=forwarded_proto,
        forwarded_host=forwarded_host,
        forwarded_port=forwarded_port,
    ):
        websocket_origin.log_refusal(logger, origin, host, forwarded_host)
        ws.close(websocket_origin.CLOSE_CODE_POLICY_VIOLATION, "origin not allowed")
        try:
            # send FIN after the close frame and stop werkzeug from writing an HTTP response on the upgraded socket
            ws.sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        return
    if settings.oauth.private and not has_solara_enterprise:
        raise RuntimeError("SOLARA_OAUTH_PRIVATE requires solara-enterprise")
    if has_solara_enterprise:
        user = get_user()
        if user is None and settings.oauth.private:
            logger.error("app is private, requires login")
            ws.close(1008, "app is private, requires login")  # policy violation
            return
    else:
        user = None

    try:
        page_id = request.args["session_id"]
        session_id = server.get_session_id_cookie(request.cookies)
        logger.info("Solara kernel requested for session_id=%s kernel_id=%s", session_id, kernel_id)
        if session_id is None:
            logger.warning("no session cookie")
            session_id = "session-id-cookie-unavailable:" + str(uuid4())
        ws_root_path = _resolve_flask_root_path()
        sess_base_url = ""
        if settings.main.root_path is None and not ws_root_path:
            sess_root_path, sess_base_url = server.get_session_request_urls(session_id)
            if sess_root_path is not None:
                ws_root_path = sess_root_path
        if not settings.main.base_url and sess_base_url:
            ws_base_url = sess_base_url
        else:
            ws_base_url = _resolve_flask_base_url(ws_root_path)
        ws_wrapper = WebsocketWrapper(ws)
        headers_dict: Dict[str, List[str]] = {}
        for k, v in request.headers.__iter__():
            if k not in headers_dict.keys():
                headers_dict[k] = [v]
            else:
                headers_dict[k].append(v)
        asyncio.run(
            server.app_loop(
                ws_wrapper,
                cookies=request.cookies.to_dict(),
                headers=headers_dict,
                session_id=session_id,
                kernel_id=kernel_id,
                page_id=page_id,
                user=user,
                root_path=ws_root_path,
                base_url=ws_base_url,
            )
        )
    except kernel_context.SessionIdMismatchError:
        # close with a dedicated code, so the client stops reconnecting
        try:
            # After we return, flask-sock (werkzeug server) writes an HTTP response on the upgraded socket.
            # The browser parses it as a frame ("Invalid frame header") and reports 1006, not our code.
            # So: send the close frame ourselves (ws.close() would stop the reader thread before the
            # browser answers), let the reader thread finish the closing handshake, then shut the TCP
            # connection down so nothing else reaches the browser. The reader thread's sock.close() does
            # not do that: werkzeug still holds a file object on the same socket.
            ws.sock.send(ws.ws.send(CloseConnection(kernel_context.SESSION_LOST_CLOSE_CODE, "session id mismatch")))
            ws.thread.join(timeout=5)
            try:
                ws.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            logger.info("closed websocket for kernel=%s with session lost code %d", kernel_id, kernel_context.SESSION_LOST_CLOSE_CODE)
        except:  # noqa
            pass
    except:  # noqa
        logger.exception("Error in kernel handler")
        raise


# flask-sock creates this blueprint for its first route, and it only holds the route above
@websocket_extension.bp.before_request
def hide_websocket_origin():
    # here, because flask-sock accepts the websocket before it calls kernels_connection
    _refuse_guard()
    # flask-sock 1.0 does its own origin check before it calls kernels_connection. It does not know our settings
    # and answers 401. It accepts a request without an origin, and kernels_connection then does the check.
    # We do not use SOCK_SERVER_OPTIONS, since that would also change the websockets of the app we are embedded in.
    g.solara_websocket_origin = request.environ.pop("HTTP_ORIGIN", None)


@blueprint.route("/_solara/api/close/<kernel_id>", methods=["GET", "POST"])
def close(kernel_id: str):
    page_id = request.args["session_id"]
    context = kernel_context.contexts.get(kernel_id, None)
    if context is not None:
        context.page_close(page_id)
    return ""


@blueprint.route("/static/public/<path:path>")
def public(path):
    if not allowed():
        abort(401)
    directories = [app.directory.parent / "public" for app in appmod.apps.values()]
    for directory in directories:
        file = directory / path
        if file.exists():
            return send_from_directory(directory, path)
    return flask.Response("not found", status=404)


@blueprint.route("/static/assets/<path:path>")
def assets(path):
    if not allowed():
        abort(401)
    directories = server.asset_directories()
    for directory in directories:
        file = directory / path
        if file.exists():
            return send_from_directory(directory, path)
    return flask.Response("not found", status=404)


@blueprint.route("/jupyter/nbextensions/<dir>/<filename>")
def nbext(dir, filename):
    if not allowed():
        abort(401)
    for directory in server.nbextensions_directories:
        file = directory / dir / filename
        if file.exists():
            return send_from_directory(directory, dir + "/" + filename)
    return flask.Response("not found", status=404)


@blueprint.route("/static/<path:path>")
def serve_static(path):
    if not allowed():
        abort(401)
    return send_from_directory(server.solara_static, path)


if solara.settings.assets.proxy:

    @blueprint.route(f"/{cdn_helper.cdn_url_path}/<path:path>")
    def cdn(path):
        if not allowed():
            return flask.Response("Unauthorized", status=401, content_type="text/plain; charset=utf-8", headers=cdn_helper.get_security_headers())
        cache_directory = settings.assets.proxy_cache_dir
        try:
            content = cdn_helper.get_data(Path(cache_directory), path)
        except Exception:
            return flask.Response("not found", status=404, content_type="text/plain; charset=utf-8", headers=cdn_helper.get_security_headers())
        content_type = cdn_helper.get_content_type(path)
        return flask.Response(content, content_type=content_type, headers=cdn_helper.get_security_headers(content_type))

    @blueprint.after_app_request
    def _add_cdn_security_headers(response):
        # Cover framework-generated responses (such as 405 Method Not Allowed and
        # automatic OPTIONS) that never enter the cdn() view function.
        cdn_prefix = f"/{cdn_helper.cdn_url_path}"
        rel_path = request.path
        try:
            root_prefix = url_for("blueprint-solara.read_root").rstrip("/")
            script_root = request.script_root.rstrip("/")
            if script_root and root_prefix.startswith(script_root):
                root_prefix = root_prefix[len(script_root) :]
        except Exception:
            root_prefix = ""
        if root_prefix and rel_path.startswith(root_prefix):
            rel_path = rel_path[len(root_prefix) :]
        if rel_path == cdn_prefix or rel_path.startswith(cdn_prefix + "/"):
            ct = response.content_type if response.status_code in (200, 206, 304) else None
            for name, value in cdn_helper.get_security_headers(ct).items():
                response.headers[name] = value
        return response


@blueprint.route("/", defaults={"path": ""})
@blueprint.route("/<path:path>")
def read_root(path):
    _refuse_guard()
    root_path = _resolve_flask_root_path()
    base_url = _resolve_flask_base_url(root_path)

    session_id = server.get_session_id_cookie(request.cookies) or str(uuid4())
    server.set_session_request_urls(session_id, root_path=root_path, base_url=base_url)
    if root_path and flask.request.path.startswith(root_path):
        path = flask.request.path[len(root_path) :]
    content = server.read_root(path, root_path=root_path)
    if content is None:
        if not allowed():
            abort(401)
        return flask.Response("not found", status=404)

    if not allowed():
        return login()

    samesite = "lax"
    secure = False
    # we want samesite, so we can set a cookie when embedded in an iframe, such as on huggingface
    # however, samesite=none requires Secure https://developer.mozilla.org/en-US/docs/Web/HTTP/Headers/Set-Cookie/SameSite
    # when hosted on the localhost domain we can always set the Secure flag
    # to allow samesite https://developer.mozilla.org/en-US/docs/Web/HTTP/Cookies#restrict_access_to_cookies
    o = urlparse(request.base_url)
    if request.headers.get("x-forwarded-proto", "http") == "https" or o.hostname == "localhost":
        samesite = "none"
        secure = True

    assert session_id is not None
    response = flask.Response(content, mimetype="text/html")
    response.set_cookie(server.COOKIE_KEY_SESSION_ID, value=session_id, secure=secure, samesite=samesite)
    if request.headers.get("x-forwarded-proto", "http") != "https" and o.scheme != "https" and o.hostname == "localhost":
        response.set_cookie(server.COOKIE_KEY_SESSION_ID_LAX, value=session_id, samesite="lax")
    return response


if has_solara_enterprise:
    blueprint.route("/_solara/auth/authorize")(authorize)
    blueprint.route("/_solara/auth/logout")(logout)
    blueprint.route("/_solara/auth/login")(login)


@blueprint.route("/_solara/vue-template/<path:filename>", methods=["GET", "HEAD"])
def serve_vue_template(filename):
    if not settings.server.vue_templates_http:
        return flask.Response("not found", status=404)
    if settings.oauth.private and not has_solara_enterprise:
        abort(401)
    if not allowed():
        abort(401)
    prepared = vue_templates.prepare_template_response(
        filename,
        request.headers.get("Accept-Encoding", ""),
        request.headers.get("If-None-Match"),
        version=request.args.get("v"),
        sig=request.args.get("sig"),
        strict_gzip_q=True,
    )
    if prepared is None:
        return flask.Response("not found", status=404)
    status, body, headers, pending = prepared
    if status == 304:
        return flask.Response(b"", status=304, headers=headers)
    if pending is not None:
        sha, raw, encoding = pending
        body = vue_templates.compress_and_cache(sha, raw, encoding)
    assert body is not None
    # Werkzeug automatically omits the response body for HEAD while preserving Content-Length.
    return flask.Response(body, status=200, headers=headers)


@blueprint.route("/readyz")
def readyz():
    json, status = server.readyz()
    return flask.Response(json, mimetype="application/json", status=status)


# using the blueprint and websocket blueprint makes it easier to integrate into other applications
websocket_extension.init_app(blueprint)
app = Flask(__name__, static_url_path="/_static")  # do not intervere with out static files
app.register_blueprint(blueprint)
if has_solara_enterprise:
    init_flask(app)

if __name__ == "__main__":
    app.run(debug=False, port=8765)

if settings.server.vue_templates_http:
    vue_templates.warn_if_unsupported()

# we can only call this at the module level, which means that the solara script cannot import this
# module. This is a difference with the asgi standard, which provides a lifecycle hook (see starlette.py)
appmod.ensure_apps_initialized()
