import asyncio
import concurrent.futures
import copy
from contextlib import asynccontextmanager
import functools
import hashlib
import inspect
import re
import hmac
import json
import logging
import math
import os
import secrets
from pathlib import Path
import sys
import threading
import time
import typing
from typing import Any, Dict, List, Optional, Set, Tuple, Union, cast
from uuid import uuid4
import warnings

import anyio
import anyio.from_thread
import anyio.lowlevel
import anyio.to_thread
import starlette.websockets
import uvicorn.server
import websockets.exceptions

from solara.server.utils import path_is_child_of, redact_id

try:
    import solara_enterprise

    del solara_enterprise
    has_solara_enterprise = True
except ImportError:
    has_solara_enterprise = False
if has_solara_enterprise and sys.version_info[:2] > (3, 6):
    has_auth_support = True
    from solara_enterprise.auth.middleware import MutateDetectSessionMiddleware
    from solara_enterprise.auth.starlette import (
        AuthBackend,
        authorize,
        get_user,
        login,
        logout,
    )
else:
    has_auth_support = False

from starlette.applications import Starlette
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import HTTPConnection, Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from urllib.parse import parse_qs

from starlette.staticfiles import StaticFiles
from starlette.types import Message, Receive, Scope, Send

import solara
import solara.settings
from solara.server.threaded import ServerBase

from . import app as appmod
from . import compress, kernel_context, request_guard, server, settings, telemetry, vue_templates, websocket, websocket_origin
from .cdn_helper import cdn_url_path, get_content_type, get_path, get_security_headers

os.environ["SERVER_SOFTWARE"] = "solara/" + str(solara.__version__)
limiter: Optional[anyio.CapacityLimiter] = None
lock = threading.Lock()


def _ensure_limiter():
    # in older anyios (<4) the limiter can only be created in an async context
    # so we call this in a starlette handler
    global limiter
    if limiter is None:
        with lock:
            if limiter is None:
                limiter = anyio.CapacityLimiter(settings.kernel.max_count if settings.kernel.max_count is not None else math.inf)


logger = logging.getLogger("solara.server.fastapi")
# if we add these to the router, the server_test does not run (404's)
prefix = ""

# The limit for starlette's http traffic should come from h11's DEFAULT_MAX_INCOMPLETE_EVENT_SIZE=16kb
# In practice, testing with 132kb cookies (server_test.py:test_large_cookie) seems to work fine.
# For the websocket, the limit is set to 4kb till 10.4, see
#  * https://github.com/aaugustin/websockets/blob/10.4/src/websockets/legacy/http.py#L14
# Later releases should set this to 8kb. See
#  * https://github.com/aaugustin/websockets/commit/8ce4739b7efed3ac78b287da7fb5e537f78e72aa
#  * https://github.com/aaugustin/websockets/issues/743
# Since starlette seems to accept really large values for http, lets do the same for websockets
# An arbitrarily large value we settled on for now is 32kb
# If we don't do this, users with many cookies will fail to get a websocket connection.
with warnings.catch_warnings():
    # websockets 14 deprecates the legacy module (17 warns on import), but uvicorn can still use it
    warnings.simplefilter("ignore", DeprecationWarning)
    import websockets.legacy.http
ws_major_version = int(websockets.__version__.split(".")[0])
if ws_major_version >= 13:
    websockets.legacy.http.MAX_LINE_LENGTH = int(os.environ.get("WEBSOCKETS_MAX_LINE_LENGTH", str(1024 * 32)))  # type: ignore
else:
    websockets.legacy.http.MAX_LINE = 1024 * 32  # type: ignore
# Since uvicorn 0.54, its default websocket implementation lets the sans-I/O code of websockets parse
# the handshake, and that code has its own copy of the limit.
try:
    import websockets.http11
except ImportError:  # very old websockets has no websockets.http11
    pass
else:
    if ws_major_version >= 13:
        websockets.http11.MAX_LINE_LENGTH = websockets.legacy.http.MAX_LINE_LENGTH  # type: ignore
    else:
        websockets.http11.MAX_LINE = 1024 * 32  # type: ignore


class WebsocketDebugInfo:
    lock = threading.Lock()
    attempts = 0
    connecting = 0
    open = 0
    closed = 0


_DISCONNECTED = object()


async def _disconnect_as_value(func, *args):
    # An exception raised here would cross the thread inside the portal's Future. anyio's call frame
    # holds that Future and the Future holds the exception, so the exception references itself through
    # its traceback. The caller's thread re-raises that same object, which adds the whole calling stack
    # to it: a kernel close sends comm-close messages to a websocket that is gone, so the render context
    # and the kernel context stayed alive until the cycle gc ran, for every closed page.
    try:
        await func(*args)
    except websocket.WebSocketDisconnect:
        return _DISCONNECTED


class WebsocketWrapper(websocket.WebsocketWrapper):
    ws: starlette.websockets.WebSocket

    def __init__(self, ws: starlette.websockets.WebSocket, portal: Optional[anyio.from_thread.BlockingPortal]) -> None:
        self.ws = ws
        self.portal = portal
        self.sync_writer = None
        if settings.server.sync_ws_write:
            from . import sync_ws_write

            # frames are written synchronously from the sending thread; falls
            # back to the default path (None) when unsupported, see the module
            self.sync_writer = sync_ws_write.SyncFrameWriter.try_create(ws)
        self.to_send: List[Union[str, bytes]] = []
        # following https://docs.python.org/3/library/asyncio-task.html#asyncio.create_task
        # we store a strong reference
        self.tasks: Set[asyncio.Task] = set()
        self.event_loop = asyncio.get_event_loop()
        self._thread_id = threading.get_ident()
        if settings.main.experimental_performance:
            self.task = asyncio.ensure_future(self.process_messages_task())

    async def process_messages_task(self):
        while True:
            await asyncio.sleep(0.05)
            while len(self.to_send) > 0:
                first = self.to_send.pop(0)
                if isinstance(first, bytes):
                    await self._send_bytes_exc(first)
                else:
                    await self._send_text_exc(first)

    async def _send_bytes_exc(self, data: bytes):
        # make sures we catch the starlette/websockets specific exception
        # and re-raise it as a websocket.WebSocketDisconnect
        try:
            await self.ws.send_bytes(data)
        except RuntimeError as e:
            # starlette throws a RuntimeError once you call send after the connection is closed
            # or RuntimeError: Unexpected ASGI message 'websocket.send', after sending 'websocket.close' or response already completed.
            # from uvicorn.protocols.websockets.websockets_impl.py
            if "close message" in repr(e) or "websocket.close" in repr(e):
                raise websocket.WebSocketDisconnect() from e
            else:
                raise
        except (websockets.exceptions.ConnectionClosed, starlette.websockets.WebSocketDisconnect, RuntimeError) as e:
            raise websocket.WebSocketDisconnect() from e

    async def _send_text_exc(self, data: str):
        # make sures we catch the starlette/websockets specific exception
        # and re-raise it as a websocket.WebSocketDisconnect
        try:
            await self.ws.send_text(data)
        except RuntimeError as e:
            if "close message" in repr(e) or "websocket.close" in repr(e):
                raise websocket.WebSocketDisconnect() from e
            else:
                raise
        except (websockets.exceptions.ConnectionClosed, starlette.websockets.WebSocketDisconnect, RuntimeError) as e:
            raise websocket.WebSocketDisconnect() from e

    def close(self):
        async def _close_exc():
            try:
                await self.ws.close()
            except RuntimeError as e:
                if "close message" in repr(e) or "websocket.close" in repr(e):
                    raise websocket.WebSocketDisconnect() from e
                else:
                    raise
            except (websockets.exceptions.ConnectionClosed, starlette.websockets.WebSocketDisconnect, RuntimeError) as e:
                raise websocket.WebSocketDisconnect() from e

        if self.portal is None:
            asyncio.ensure_future(_close_exc())
        else:
            self._portal_call(_close_exc)

    def _portal_call(self, func, *args):
        assert self.portal is not None
        try:
            if self.portal.call(_disconnect_as_value, func, *args) is _DISCONNECTED:
                raise websocket.WebSocketDisconnect()
        except RuntimeError as e:
            # The websocket handler stops the portal when it exits. Another thread (e.g. the
            # close beacon shutting down the kernel) can still hold this websocket from a copy of
            # the kernel's websocket set, so treat a stopped portal as a closed websocket.
            # The second message is for a portal that stops between anyio's running check and
            # the start of the task.
            if "portal is not running" in repr(e) or "no new tasks can be started" in repr(e):
                raise websocket.WebSocketDisconnect() from e
            raise
        except concurrent.futures.CancelledError as e:
            # the portal cancelled the call because the websocket handler is stopping
            raise websocket.WebSocketDisconnect() from e

    def send_text(self, data: str) -> None:
        if self.sync_writer is not None:
            try:
                self.sync_writer.send_text(data)
            except OSError as e:
                raise websocket.WebSocketDisconnect() from e
            return
        if self.portal is None:
            task = self.event_loop.create_task(self._send_text_exc(data))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        else:
            if settings.main.experimental_performance:
                self.to_send.append(data)
            else:
                if self._thread_id == threading.get_ident():
                    warnings.warn("""You are triggering a websocket send from the event loop thread.
Support for this is experimental, and to avoid this message, make sure you trigger updates
that trigger this from a different thread, e.g.:

from anyio import to_thread
await to_thread.run_sync(my_update)
""")
                    task = self.event_loop.create_task(self._send_text_exc(data))
                    self.tasks.add(task)
                    task.add_done_callback(self.tasks.discard)
                else:
                    self._portal_call(self._send_text_exc, data)

    def send_bytes(self, data: bytes) -> None:
        if self.sync_writer is not None:
            try:
                self.sync_writer.send_bytes(data)
            except OSError as e:
                raise websocket.WebSocketDisconnect() from e
            return
        if self.portal is None:
            task = self.event_loop.create_task(self._send_bytes_exc(data))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        else:
            if settings.main.experimental_performance:
                self.to_send.append(data)
            else:
                if self._thread_id == threading.get_ident():
                    warnings.warn("""You are triggering a websocket send from the event loop thread.
Support for this is experimental, and to avoid this message, make sure you trigger updates
that trigger this from a different thread, e.g.:

from anyio import to_thread
await to_thread.run_sync(my_update)
""")
                    task = self.event_loop.create_task(self._send_bytes_exc(data))
                    self.tasks.add(task)
                    task.add_done_callback(self.tasks.discard)
                else:
                    self._portal_call(self._send_bytes_exc, data)

    async def receive(self):
        if self.portal is None:
            message = await asyncio.ensure_future(self.ws.receive())
        else:
            if hasattr(self.portal, "start_task_soon"):
                # version 3+
                fut = self.portal.start_task_soon(self.ws.receive)
            else:
                fut = self.portal.spawn_task(self.ws.receive)

            message = await asyncio.wrap_future(fut)
        if message.get("text") is not None:
            return message["text"]
        elif message.get("bytes") is not None:
            return message["bytes"]
        elif message.get("type") == "websocket.disconnect":
            raise websocket.WebSocketDisconnect()
        else:
            raise RuntimeError(f"Unknown message type {message}")


class ServerStarlette(ServerBase):
    server: uvicorn.server.Server
    name = "starlette"

    def __init__(self, port: int, host: str = "localhost", starlette_app=None, **kwargs):
        super().__init__(port, host, **kwargs)
        self.app = starlette_app or app

    def has_started(self):
        return self.server.started

    def signal_stop(self):
        self.server.should_exit = True
        # this cause uvicorn to not wait for background tasks, e.g.:
        # <Task pending name='Task-55'
        #  coro=<WebSocketProtocol.run_asgi() running at
        #  /.../uvicorn/protocols/websockets/websockets_impl.py:184>
        # wait_for=<Future pending cb=[<TaskWakeupMethWrapper object at 0x16896aa00>()]>
        # cb=[WebSocketProtocol.on_task_complete()]>
        self.server.force_exit = True
        self.server.lifespan.should_exit = True

    def serve(self):
        from uvicorn.config import Config
        from uvicorn.server import Server

        if sys.version_info[:2] < (3, 7):
            # make python 3.6 work
            import asyncio

            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

        # uvloop will trigger a: RuntimeError: There is no current event loop in thread 'fastapi-thread'
        config = Config(self.app, host=self.host, port=self.port, **self.kwargs, access_log=False, loop="asyncio")
        self.server = Server(config=config)
        self.started.set()
        self.server.run()


# a separate limit, so that slow guards do not use up the threads that serve files and the sync endpoints of the app
GUARD_MAX_THREADS = 40
# a RunVar, since a limiter belongs to one event loop, and a process can run more than one server
_guard_limiter: "anyio.lowlevel.RunVar[anyio.CapacityLimiter]" = anyio.lowlevel.RunVar("_guard_limiter")


async def _guard_refusal(conn: HTTPConnection) -> Optional[Response]:
    """The response to send instead of what was asked for, or None when the guard allows it (or there is no guard)."""
    # the app script can register the guard, and a mounted app gets no lifespan events that run the script
    appmod.ensure_apps_initialized()
    guard = request_guard.current
    if guard is None:
        return None
    try:
        if inspect.iscoroutinefunction(guard):
            result: Any = await guard(conn)
        else:
            guard_limiter = _guard_limiter.get(None)
            if guard_limiter is None:
                guard_limiter = anyio.CapacityLimiter(GUARD_MAX_THREADS)
                _guard_limiter.set(guard_limiter)
            result = await anyio.to_thread.run_sync(guard, conn, limiter=guard_limiter)
            if inspect.isawaitable(result):
                result = await result
        if result is True:
            return None
        if not isinstance(result, Response):
            raise TypeError(f"The guard should return True or a Starlette response, not {type(result)}")
    except Exception:
        logger.exception("The guard failed, so we refuse the request")
        result = PlainTextResponse("Service unavailable", status_code=503)
    # The app can return the same response object each time, while we add the session cookie of this visitor:
    # give the copy its own headers (_headers is a view on the raw_headers of the original).
    response = copy.copy(result)
    response.raw_headers = list(result.raw_headers)
    response.__dict__.pop("_headers", None)
    response.headers["Cache-Control"] = "no-store"
    return response


async def kernels(request: Request):
    # A browser cannot see why a websocket was refused, so the client asks it here. On a 401 it
    # reloads the page, and on a 503 it tries again later.
    try:
        refusal = await _guard_refusal(request)
    except Exception:
        logger.exception("Could not initialize the app")
        return Response(status_code=503)
    if refusal is not None:
        is_json = isinstance(refusal, JSONResponse)
        # not the status of the guard itself: the client only knows these two
        return Response(
            refusal.body if is_json else b"",
            status_code=503 if refusal.status_code >= 500 else 401,
            headers={"Cache-Control": "no-store"},
            media_type="application/json" if is_json else None,
        )
    return JSONResponse({"name": "lala", "id": "dsa"}, headers={"Cache-Control": "no-store"} if request_guard.current else None)


async def kernel_connection(ws: starlette.websockets.WebSocket):
    _ensure_limiter()
    ws.state.solara_counted_open = False  # set by _kernel_connection, so we lower the right counter below
    try:
        with WebsocketDebugInfo.lock:
            WebsocketDebugInfo.attempts += 1
            WebsocketDebugInfo.connecting += 1
        await _kernel_connection(ws)
    finally:
        with WebsocketDebugInfo.lock:
            WebsocketDebugInfo.closed += 1
            if ws.state.solara_counted_open:
                WebsocketDebugInfo.open -= 1
            else:
                WebsocketDebugInfo.connecting -= 1


async def _kernel_connection(ws: starlette.websockets.WebSocket):
    # first, before auth and accept: only the app's own pages may open the kernel websocket
    origin = ws.headers.get("origin")
    host = ws.headers.get("host")
    forwarded_proto = ws.headers.get("x-forwarded-proto")
    forwarded_host = ws.headers.get("x-forwarded-host")
    forwarded_port = ws.headers.get("x-forwarded-port")
    if not websocket_origin.check_origin(
        origin,
        host,
        scheme=ws.scope.get("scheme"),
        forwarded_proto=forwarded_proto,
        forwarded_host=forwarded_host,
        forwarded_port=forwarded_port,
    ):
        websocket_origin.log_refusal(logger, origin, host, forwarded_host)
        # closing before accept makes uvicorn answer the handshake with HTTP 403
        await ws.close(code=websocket_origin.CLOSE_CODE_POLICY_VIOLATION)
        return
    if await _guard_refusal(ws) is not None:
        logger.info("the guard refused a kernel websocket")
        await ws.close(code=websocket_origin.CLOSE_CODE_POLICY_VIOLATION)
        return
    session_id = server.get_session_id_cookie(ws.cookies)

    if settings.oauth.private and not has_auth_support:
        raise RuntimeError("SOLARA_OAUTH_PRIVATE requires solara-enterprise")
    if has_auth_support and "session" in ws.scope:
        user = get_user(ws)
        if user is None and settings.oauth.private:
            await ws.accept()
            logger.error("app is private, requires login")
            await ws.close(code=1008, reason="app is private, requires login")
            return
    else:
        user = None

    if not session_id:
        logger.warning("no session cookie")
        session_id = "session-id-cookie-unavailable:" + str(uuid4())
    # we use the jupyter session_id query parameter as the key/id
    # for a page scope.
    page_id = ws.query_params.get("session_id")
    if not page_id:
        # the jupyter client always sends it, so this is not a Solara page (e.g. a proxy that drops the query string)
        logger.warning("refused kernel websocket without a session_id query parameter")
        await ws.close()
        return
    kernel_id = ws.path_params["kernel_id"]
    if not kernel_id:
        logger.error("no kernel_id")
        await ws.close()
        return
    # redact both: raw session_id (the cookie) + kernel_id together are a state-theft credential
    # once persistence is on (design §5.6). redact_id is stable so log lines still correlate.
    logger.info("Solara kernel requested for session=%s kernel=%s", redact_id(session_id), redact_id(kernel_id))
    await ws.accept()
    ws.state.solara_counted_open = True
    with WebsocketDebugInfo.lock:
        WebsocketDebugInfo.connecting -= 1
        WebsocketDebugInfo.open += 1

    ws_root_path, varies_by_script_name = _resolve_request_root_path(ws.scope, ws.headers)
    sess_base_url = ""
    if varies_by_script_name and not ws_root_path:
        sess_root_path, sess_base_url = server.get_session_request_urls(session_id)
        if sess_root_path is not None:
            ws_root_path = sess_root_path
    if settings.main.base_url:
        ws_base_url = settings.main.base_url
        if not ws_base_url.endswith("/"):
            ws_base_url += "/"
    elif sess_base_url:
        ws_base_url = sess_base_url
    else:
        ws_scheme = ws.scope.get("scheme", "ws")
        ws_forwarded_proto = (ws.headers.get("x-forwarded-proto") or "").split(",", 1)[0].strip().lower()
        http_scheme = "https" if (ws_scheme in ("wss", "https") or ws_forwarded_proto in ("https", "wss")) else "http"
        ws_host = ws.headers.get("host")
        if not ws_host and ws.scope.get("server"):
            server_host, server_port = ws.scope["server"]
            ws_host = f"{server_host}:{server_port}" if server_port else server_host
        ws_base_url = f"{http_scheme}://{ws_host}{ws_root_path.rstrip('/')}/" if ws_host else ""

    async def run(ws_wrapper: WebsocketWrapper):
        if kernel_context.async_context_id is not None:
            kernel_context.async_context_id.set(uuid4().hex)
        assert session_id is not None
        assert kernel_id is not None
        telemetry.connection_open(session_id)
        headers_dict: Dict[str, List[str]] = {}
        for k, v in ws.headers.items():
            if k not in headers_dict.keys():
                headers_dict[k] = [v]
            else:
                headers_dict[k].append(v)
        await server.app_loop(
            ws_wrapper,
            ws.cookies,
            headers_dict,
            session_id,
            kernel_id,
            page_id,
            user,
            root_path=ws_root_path,
            base_url=ws_base_url,
        )

    def websocket_thread_runner(ws_wrapper: WebsocketWrapper, portal: anyio.from_thread.BlockingPortal):
        async def run_wrapper():
            try:
                await run(ws_wrapper)
            except:  # noqa
                if portal is not None:
                    await portal.stop(cancel_remaining=True)
                raise
            finally:
                telemetry.connection_close(session_id)

        # sometimes throws: RuntimeError: Already running asyncio in this thread
        anyio.run(run_wrapper)  # type: ignore

    # set when the session id does not match the kernel's, so the client stops reconnecting
    close_code: Optional[int] = None
    # this portal allows us to sync call the websocket calls from this current event loop we are in
    # each websocket however, is handled from a separate thread
    try:
        if settings.kernel.threaded:
            async with anyio.from_thread.BlockingPortal() as portal:
                ws_wrapper = WebsocketWrapper(ws, portal)
                thread_return = anyio.to_thread.run_sync(websocket_thread_runner, ws_wrapper, portal, limiter=limiter)  # type: ignore
                # catch it here: at the portal exit anyio wraps it in an ExceptionGroup.
                # Await nothing else in this block, the thread has cancelled the portal.
                try:
                    await thread_return
                except kernel_context.SessionIdMismatchError:
                    close_code = kernel_context.SESSION_LOST_CLOSE_CODE
        else:
            ws_wrapper = WebsocketWrapper(ws, None)
            try:
                await run(ws_wrapper)
            except kernel_context.SessionIdMismatchError:
                close_code = kernel_context.SESSION_LOST_CLOSE_CODE
    finally:
        if settings.main.experimental_performance:
            try:
                ws_wrapper.task.cancel()
            except:  # noqa
                logger.exception("error cancelling websocket task")
        try:
            if close_code is not None:
                await ws.close(code=close_code, reason="session id mismatch")
                logger.info("closed websocket for kernel=%s with session lost code %d", redact_id(kernel_id), close_code)
            else:
                await ws.close()
        except:  # noqa
            pass


def close(request: Request):
    kernel_id = request.path_params["kernel_id"]
    page_id = request.query_params["session_id"]
    context = kernel_context.contexts.get(kernel_id, None)
    if context is not None:
        # ADDITIVE: only tighten this route when a state backend is configured. Without persistence
        # a tab-close deletes no durable state, so the original (unauthenticated) behavior is kept -
        # this route is byte-for-byte unchanged for deployments that do not opt into persistence.
        import solara.state as _solara_state

        if _solara_state.get_backend() is None:
            context.page_close(page_id)
        else:
            # With persistence on, page_close() fenced-DELETEs the persisted state (§5.4), so it must
            # not be an unauthenticated primitive: an attacker who learns a kernel_id + page_id could
            # otherwise erase another session's saved state. A real same-origin unload beacon carries
            # the session cookie; verify it (as the evict route does). On a missing/mismatched cookie,
            # skip the close - the kernel just culls later.
            session_id = server.get_session_id_cookie(request.cookies)
            if session_id and session_id == context.session_id:
                context.page_close(page_id)
            else:
                logger.warning("refused close for kernel %s: session cookie missing or mismatched", redact_id(kernel_id))
    response = HTMLResponse(content="", status_code=200)
    return response


def _eviction_enabled() -> bool:
    # fail-closed (§6.4): only in an explicitly test-enabled, non-production deployment
    return appmod.eviction_enabled()


async def evict(request: Request):
    """Dev/test-only kernel eviction over HTTP (§6.4).

    ``solara.debug.simulateFailover()`` sends evict over the kernel websocket instead (the
    ``solara.control`` comm in app.py) so it reaches the owning instance behind any load
    balancer; this route only serves out-of-band tooling that holds the session cookie but no
    websocket, and only works when it happens to hit the owning instance.

    Removes a kernel context from this process so a subsequent reconnect exercises the REAL restore
    path in a single process (with a shared/memory backend that flushes-and-leaves on close). Fails
    closed: 404 when disabled or the kernel is unknown, 403 on a session-ownership mismatch (unlike
    the unauthenticated close route, this verifies the requester's solara-session-id cookie).
    """
    kernel_id = request.path_params["kernel_id"]
    if not _eviction_enabled():
        return Response(status_code=404)
    context = kernel_context.contexts.get(kernel_id, None)
    if context is None:
        return Response(status_code=404)
    session_id = server.get_session_id_cookie(request.cookies)
    if not session_id or session_id != context.session_id:
        return Response(status_code=403)
    if settings.kernel.threaded:
        # close() waits for context.lock, and a kernel thread can hold that lock while its
        # websocket send waits for this event loop, so close on a worker thread
        await anyio.to_thread.run_sync(lambda: context.close(reason="evicted"))
    else:
        # without kernel threads no send waits for the loop, and closing a websocket needs it
        context.close(reason="evicted")
    return Response(status_code=200)


async def vue_template(request: Request) -> Response:
    if not settings.server.vue_templates_http:
        return Response(status_code=404)
    if settings.oauth.private and (not has_auth_support or not request.user.is_authenticated):
        raise HTTPException(status_code=401, detail="Unauthorized")
    filename = request.path_params["filename"]
    version = request.query_params.get("v")
    sig = request.query_params.get("sig")
    if not vue_templates.verify_template_signature(filename, version, sig):
        return Response(status_code=404)
    accept_encoding = request.headers.get("accept-encoding", "")
    if_none_match = request.headers.get("if-none-match")
    prepared = vue_templates.prepare_cached_template_response(
        filename,
        accept_encoding,
        if_none_match,
        version=version,
        sig=sig,
        _verified=True,
    )
    if prepared is None:
        prepared = await anyio.to_thread.run_sync(
            functools.partial(
                vue_templates.prepare_template_response,
                filename,
                accept_encoding,
                if_none_match,
                version=version,
                sig=sig,
                _verified=True,
            )
        )
    if prepared is None:
        return Response(status_code=404)
    status, body, headers, pending = prepared
    if status == 304:
        return Response(status_code=304, headers=headers)
    if pending is not None:
        sha, raw, encoding = pending
        body = await anyio.to_thread.run_sync(vue_templates.compress_and_cache, sha, raw, encoding)
    assert body is not None
    if request.method == "HEAD":
        headers["Content-Length"] = str(len(body))
        return Response(content=b"", status_code=200, headers=headers)
    return Response(content=body, status_code=200, headers=headers)


def _resolve_request_root_path(scope: Scope, headers: Headers) -> Tuple[str, bool]:
    """Resolve root_path for a Starlette HTTP or WebSocket request.

    Returns ``(root_path, varies_by_script_name)``. Never writes process-global
    state; callers keep the resolved root_path scoped to the request or kernel
    session.
    """
    configured_root_path = settings.main.root_path
    if configured_root_path is not None:
        return configured_root_path.rstrip("/"), False
    root_path_asgi = scope.get("route_root_path", scope.get("root_path", ""))
    if root_path_asgi:
        # Explicit ASGI root_path (e.g. uvicorn --root-path or Starlette Mount) takes precedence over headers.
        normalized_asgi = root_path_asgi.rstrip("/")
        logger.debug("root_path from asgi: %s", normalized_asgi)
        return normalized_asgi, False
    header_name = None
    script_name = headers.get("x-script-name")
    if script_name:
        header_name = "x-script-name"
    else:
        script_name = headers.get("script-name")
        if script_name:
            header_name = "script-name"
    if script_name:
        validated = server.validate_root_path(script_name)
        if validated is not None:
            logger.debug("using %s header as per-request root_path: %s", header_name, validated)
            return validated, True
        logger.warning("ignoring invalid %s header value %r", header_name, server.truncate_log_value(script_name))
    return "", True


def _resolve_request_base_url(request: Request, root_path: str) -> str:
    if settings.main.base_url:
        base_url = settings.main.base_url
        return base_url if base_url.endswith("/") else base_url + "/"
    normalized_root = root_path.rstrip("/")
    return f"{request.url.scheme}://{request.url.netloc}{normalized_root}/"


async def root(request: Request, fullpath: str = ""):
    forwarded_host = request.headers.get("x-forwarded-host")
    forwarded_proto = request.headers.get("x-forwarded-proto")
    host = request.headers.get("host")
    if forwarded_proto and forwarded_proto != request.scope["scheme"]:
        warnings.warn(f"""Header x-forwarded-proto={forwarded_proto!r} does not match scheme={request.scope["scheme"]!r} as given by the asgi framework (probably uvicorn)

This might be a configuration mismatch behind a reverse proxy and can cause issues with redirect urls, and auth.

Most likely, you need to trust your reverse proxy server, see:
    https://solara.dev/documentation/getting_started/deploying/self-hosted

If you use uvicorn (the default when you use `solara run`), make sure you
configure the following environment variables for uvicorn correctly:
UVICORN_PROXY_HEADERS=1  # only needed for uvicorn < 0.10, since it is the default after 0.10
FORWARDED_ALLOW_IPS="127.0.0.1"  # 127.0.0.1 is the default, replace this by the ip of the proxy server

Make sure you replace the IP with the correct IP of the reverse proxy server (instead of 127.0.0.1).

If you are sure that only the reverse proxy can reach the solara server, you can consider setting:
FORWARDED_ALLOW_IPS="*" # This can be a security risk, only use when you know what you are doing
""")
    if settings.oauth.private and not has_auth_support:
        raise RuntimeError("SOLARA_OAUTH_PRIVATE requires solara-enterprise")
    configured_root_path = settings.main.root_path
    scope = request.scope
    root_path_asgi = scope.get("route_root_path", scope.get("root_path", ""))
    root_path, varies_by_script_name = _resolve_request_root_path(scope, request.headers)
    # Never write request-derived base_url into process-global settings.main.base_url.
    request_base_url = settings.main.base_url or str(request.base_url)
    session_base_url = _resolve_request_base_url(request, root_path)

    # lets be flexible about the trailing slash
    # TODO: maybe we should be more strict about the trailing slash
    naked_root_path = root_path.rstrip("/")
    naked_base_url = request_base_url.rstrip("/")
    if not naked_base_url.endswith(naked_root_path):
        msg = f"""base url {naked_base_url!r} does not end with root path {naked_root_path!r}

This could be a configuration mismatch behind a reverse proxy and can cause issues with redirect urls, and auth.

See also https://solara.dev/documentation/getting_started/deploying/self-hosted
"""
        if "script-name" in request.headers:
            msg += f"""It looks like the reverse proxy sets the script-name header to {server.truncate_log_value(request.headers["script-name"])!r}
"""
        if "x-script-name" in request.headers:
            msg += f"""It looks like the reverse proxy sets the x-script-name header to {server.truncate_log_value(request.headers["x-script-name"])!r}
"""
        if configured_root_path:
            msg += f"""It looks like the root path was configured to {configured_root_path!r} in the settings
"""
        if root_path_asgi:
            msg += f"""It looks like the root path set by the asgi framework was configured to {root_path_asgi!r}
"""
        warnings.warn(msg)
    if host and forwarded_host and forwarded_proto:
        port = request.base_url.port
        ports = {"http": 80, "https": 443}
        expected_origin = f"{forwarded_proto}://{forwarded_host}"
        if port and port != ports.get(forwarded_proto):
            expected_origin += f":{port}"
        starlette_origin = request_base_url
        # strip off trailing / because we compare to the naked root path
        starlette_origin = starlette_origin.rstrip("/")
        if naked_root_path:
            # take off the root path
            starlette_origin = starlette_origin[: -len(naked_root_path)]
        if starlette_origin != expected_origin:
            warnings.warn(f"""Origin as determined by starlette ({starlette_origin!r}) does not match expected origin ({expected_origin!r}) based on x-forwarded-proto ({forwarded_proto!r}) and x-forwarded-host ({forwarded_host!r}) headers.

This might be a configuration mismatch behind a reverse proxy and can cause issues with redirect urls, and auth.
Most likely your proxy server sets the host header incorrectly (value for this request was {host!r})

See also https://solara.dev/documentation/getting_started/deploying/self-hosted
""")

    refusal = await _guard_refusal(request)
    if isinstance(refusal, JSONResponse):
        if settings.oauth.private:
            # the files of the solara page need the OAuth login as well
            raise RuntimeError("A guard cannot return a JSONResponse with SOLARA_OAUTH_PRIVATE, return another response")
        # the solara page shows the json (see templates/guard.html), and starts no kernel
        html = server.read_root("/", root_path, refusal={"data": json.loads(refusal.body)})
        page = HTMLResponse(html, status_code=refusal.status_code, background=refusal.background)
        page.raw_headers += [(name, value) for name, value in refusal.raw_headers if name not in (b"content-length", b"content-type")]
        refusal = page
        if varies_by_script_name:
            refusal.headers.add_vary_header("Script-Name")
            refusal.headers.add_vary_header("X-Script-Name")
    if refusal is not None:
        # also without the app: an app can store its login under the id of the solara session
        _set_session_cookie(request, refusal, root_path, session_base_url)
        return refusal

    request_path = request.url.path
    if request_path.startswith(root_path):
        request_path = request_path[len(root_path) :]
    if request_path in server._redirects.keys():
        return RedirectResponse(server._redirects[request_path])

    content = server.read_root(request_path, root_path)
    if content is None:
        if settings.oauth.private and not request.user.is_authenticated:
            raise HTTPException(status_code=401, detail="Unauthorized")
        raise HTTPException(status_code=404, detail="Page not found by Solara router")

    if settings.oauth.private and not request.user.is_authenticated:
        from solara_enterprise.auth.starlette import login

        return await login(request)

    response = HTMLResponse(content=content)
    if varies_by_script_name:
        response.headers.add_vary_header("Script-Name")
        response.headers.add_vary_header("X-Script-Name")
    if request_guard.current is not None:
        # a cache would skip the guard
        response.headers["Cache-Control"] = "no-store"
    _set_session_cookie(request, response, root_path, session_base_url)
    return response


def _set_session_cookie(request: Request, response: Response, root_path: str, session_base_url: str) -> None:
    session_id = server.get_session_id_cookie(request.cookies) or str(uuid4())
    server.set_session_request_urls(session_id, root_path=root_path, base_url=session_base_url)
    if request_guard.current is not None and server.get_session_id_cookie(request.cookies):
        # This response can arrive after a login that called renew_session: do not put the old session back.
        return
    _write_session_cookie(request, response, session_id)


def renew_session(request: Request, response: Response) -> str:
    """Give the browser a new Solara session, and return its id. Call this in the endpoint that logs a user in.

    Otherwise, when two users share a browser, an old tab of the first user continues after the second user logs in.
    """
    session_id = str(uuid4())
    old_session_id = server.get_session_id_cookie(request.cookies)
    if old_session_id:
        root_path, base_url = server.get_session_request_urls(old_session_id)
        if root_path is not None:
            server.set_session_request_urls(session_id, root_path=root_path, base_url=base_url)
    _write_session_cookie(request, response, session_id)
    return session_id


def _write_session_cookie(request: Request, response: Response, session_id: str) -> None:
    samesite = "lax"
    secure = False
    httponly = settings.session.http_only
    # we want samesite, so we can set a cookie when embedded in an iframe, such as on huggingface
    # however, samesite=none requires Secure https://developer.mozilla.org/en-US/docs/Web/HTTP/Headers/Set-Cookie/SameSite
    # when hosted on the localhost domain we can always set the Secure flag
    # to allow samesite https://developer.mozilla.org/en-US/docs/Web/HTTP/Cookies#restrict_access_to_cookies
    if request.scope["scheme"] == "https" or request.headers.get("x-forwarded-proto", "http") == "https" or request.base_url.hostname == "localhost":
        samesite = "none"
        secure = True
    elif request.base_url.hostname != "localhost":
        warnings.warn(f"""Cookies with samesite=none require https, but according to the asgi framework, the scheme is {request.scope["scheme"]!r}
and the x-forwarded-proto header is {request.headers.get("x-forwarded-proto", "http")!r}. We will fallback to samesite=lax.

If you embed solara in an iframe, make sure you forward the x-forwarded-proto header correctly so that the session cookie can be set.

See https://developer.mozilla.org/en-US/docs/Web/HTTP/Headers/Set-Cookie/SameSite for more information on samesite cookies.

Also check out the following Solara documentation:
 * https://solara.dev/documentation/getting_started/deploying/self-hosted
 * https://solara.dev/documentation/advanced/howto/embed
""")
    response.set_cookie(
        server.COOKIE_KEY_SESSION_ID,
        value=session_id,
        expires="Fri, 01 Jan 2038 00:00:00 GMT",
        samesite=samesite,  # type: ignore
        secure=secure,  # type: ignore
        httponly=httponly,  # type: ignore
    )  # type: ignore
    if request.scope["scheme"] != "https" and request.headers.get("x-forwarded-proto", "http") != "https" and request.base_url.hostname == "localhost":
        response.set_cookie(
            server.COOKIE_KEY_SESSION_ID_LAX,
            value=session_id,
            expires="Fri, 01 Jan 2038 00:00:00 GMT",
            samesite="lax",
            httponly=httponly,
        )


MAX_VERSIONED_FILE_SIZE = 32 * 1024 * 1024


def immutable_cache_control() -> str:
    # With SOLARA_OAUTH_PRIVATE the static files require a login, which a shared cache
    # (a CDN in front of the server) would skip: only let the browser keep them then.
    visibility = "private" if settings.oauth.private else "public"
    return f"{visibility}, max-age=31536000, immutable"


class StaticFilesOptionalAuth(StaticFiles):
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        conn = HTTPConnection(scope)
        if settings.oauth.private and not has_auth_support:
            raise RuntimeError("SOLARA_OAUTH_PRIVATE requires solara-enterprise")
        if has_auth_support and settings.oauth.private and not conn.user.is_authenticated:
            raise HTTPException(status_code=401, detail="Unauthorized")
        await super().__call__(scope, receive, send)

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        # compressed once per file, instead of on every request by the GZip middleware
        # (which sends the compressed response as it is, see SolaraGZipMiddleware)
        return await compress.compress_file_response(response, scope)

    def is_not_modified(self, response_headers: Headers, request_headers: Headers) -> bool:
        # A compressed response has a weak ETag (see compress.py), and a browser sends it back as it
        # got it. Starlette before 0.35 compares If-None-Match exactly, so we match that one weak
        # tag here, without parsing a list; everything else is up to Starlette.
        etag = response_headers.get("etag")
        if_none_match = request_headers.get("if-none-match", "").strip()
        if etag and if_none_match.startswith("W/") and if_none_match[2:] == etag:
            return True
        return super().is_not_modified(response_headers, request_headers)

    def file_response(self, full_path, stat_result: os.stat_result, scope: Scope, status_code: int = 200) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        # a 304 carries the ETag and Vary of the 200, which get_response may compress
        compress.update_not_modified(response, str(full_path), stat_result, scope)
        # A url that carries the hash of the file's content (?v=..., see include_js,
        # include_css and versioned_url in server.py) can never serve other content:
        # a change to the file changes the url, so browsers and proxies may keep it
        # forever. How the hash is checked depends on the mode (see file_content_hash):
        # once per file in production, where files do not change on disk, and against
        # the current file on every request in development, where they do.
        version = self.url_version(scope)
        if version:
            if self.version_matches(version, Path(full_path), stat_result):
                response.headers["Cache-Control"] = immutable_cache_control()
            else:
                # The file does not match the requested version: a page rendered before
                # a deploy, or a server on the other version during a rolling deploy.
                # No cache may keep this content under that url.
                response.headers["Cache-Control"] = "no-store"
        return response

    def url_version(self, scope: Scope) -> Optional[str]:
        return parse_qs(scope.get("query_string", b"").decode()).get("v", [None])[0]

    def version_matches(self, version: str, full_path: Path, stat_result: os.stat_result) -> bool:
        # Hashing reads the whole file into memory, and any request can add ?v= to
        # any url (a video in the public directory, say): skip large files.
        if stat_result.st_size > MAX_VERSIONED_FILE_SIZE:
            return False
        digest = server.file_content_hash(full_path)
        # include_js/include_css use the full md5, versioned_url the first 12 characters
        return version in (digest, digest[:12])


class StaticNbFiles(StaticFilesOptionalAuth):
    def get_directories(
        self,
        directory: Union[str, "os.PathLike[str]", None] = None,
        packages=None,  # type: ignore
    ) -> List[Union[str, "os.PathLike[str]"]]:
        return cast(List[Union[str, "os.PathLike[str]"]], server.nbextensions_directories)

    # follow symlinks
    # from https://github.com/encode/starlette/pull/1377/files
    def lookup_path(self, path: str) -> typing.Tuple[str, typing.Optional[os.stat_result]]:
        for directory in self.all_directories:
            directory = os.path.realpath(directory)
            original_path = os.path.join(directory, path)
            full_path = os.path.realpath(original_path)
            # return early if someone tries to access a file outside of the directory
            if not path_is_child_of(Path(original_path), Path(directory)):
                return "", None
            try:
                return full_path, os.stat(full_path)
            except (FileNotFoundError, NotADirectoryError):
                continue
        return "", None

    def url_version(self, scope: Scope) -> Optional[str]:
        # requirejs' urlArgs appends the bare extension hash (?<hash>), see solara.html.j2
        return scope.get("query_string", b"").decode() or None

    def version_matches(self, version: str, full_path: Path, stat_result: os.stat_result) -> bool:
        # An extension's hash covers the folder it owns (see nbextension_hash). Compare
        # with the hash of the extension that owns the served file; a file outside every
        # hashed folder (another nbextensions directory, a symlink pointing elsewhere)
        # is not covered by any hash. full_path is already resolved (see lookup_path).
        for name in server.get_nbextension_names():
            root = server.nbextension_root(name)
            if root is not None and (full_path == root or root in full_path.parents):
                return server.nbextension_hash(name) == version
        return False


class StaticPublic(StaticFilesOptionalAuth):
    def lookup_path(self, *args, **kwargs):
        self.all_directories = self.get_directories(None, None)
        return super().lookup_path(*args, **kwargs)

    def get_directories(
        self,
        directory: Union[str, "os.PathLike[str]", None] = None,
        packages=None,  # type: ignore
    ) -> List[Union[str, "os.PathLike[str]"]]:
        # we only know the .directory at runtime (after startup)
        # which means we cannot pass the directory to the StaticFiles constructor
        return cast(List[Union[str, "os.PathLike[str]"]], [app.directory.parent / "public" for app in appmod.apps.values()])


class StaticAssets(StaticFilesOptionalAuth):
    def lookup_path(self, *args, **kwargs):
        self.all_directories = self.get_directories(None, None)
        return super().lookup_path(*args, **kwargs)

    def get_directories(
        self,
        directory: Union[str, "os.PathLike[str]", None] = None,
        packages=None,  # type: ignore
    ) -> List[Union[str, "os.PathLike[str]"]]:
        # we only know the .directory at runtime (after startup)
        # which means we cannot pass the directory to the StaticFiles constructor
        directories = server.asset_directories()
        return cast(List[Union[str, "os.PathLike[str]"]], directories)


class _PinnedFileResponse(FileResponse):
    """FileResponse that opens the file descriptor before sending HTTP response headers.

    Prevents a concurrent cache eviction between stat() and open() from causing a
    truncated 200 response: if the file vanished before open(), FileNotFoundError is
    raised before http.response.start so StaticCdn can retry cleanly.
    """

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        send_header_only = scope["type"] == "http" and scope["method"].upper() == "HEAD"
        file = await anyio.open_file(self.path, mode="rb")
        try:
            stat_result = os.fstat(file.wrapped.fileno())
            self.set_stat_headers(stat_result)
            self.headers["content-length"] = str(stat_result.st_size)
            request_headers = Headers(scope=scope)
            http_range = request_headers.get("range")
            http_if_range = request_headers.get("if-range")

            if (
                self.status_code == 200
                and http_range is not None
                and scope["type"] == "http"
                and scope["method"].upper() in ("GET", "HEAD")
                and hasattr(self, "_parse_range_header")
                and hasattr(self, "_should_use_range")
                and (http_if_range is None or self._should_use_range(http_if_range))
            ):
                try:
                    ranges = self._parse_range_header(http_range, stat_result.st_size)
                except Exception as exc:
                    if hasattr(exc, "max_size"):
                        err_resp = PlainTextResponse(status_code=416, headers={"Content-Range": f"bytes */{exc.max_size}"})
                    else:
                        err_resp = PlainTextResponse(getattr(exc, "content", "Invalid Range"), status_code=400)
                    await err_resp(scope, receive, send)
                    return

                if len(ranges) == 1:
                    start, end = ranges[0]
                    headers = MutableHeaders(raw=list(self.raw_headers))
                    headers["content-range"] = f"bytes {start}-{end - 1}/{stat_result.st_size}"
                    headers["content-length"] = str(end - start)
                    await send({"type": "http.response.start", "status": 206, "headers": headers.raw})
                    if send_header_only:
                        await send({"type": "http.response.body", "body": b"", "more_body": False})
                    else:
                        await file.seek(start)
                        remaining = end - start
                        while remaining > 0:
                            chunk = await file.read(min(self.chunk_size, remaining))
                            if not chunk:
                                break
                            remaining -= len(chunk)
                            await send({"type": "http.response.body", "body": chunk, "more_body": remaining > 0})
                        if remaining > 0:
                            await send({"type": "http.response.body", "body": b"", "more_body": False})
                    return
                elif len(ranges) > 1:
                    # Multi-range: compute total length without reading body bytes, and stream parts in chunks.
                    content_type_val = Headers(raw=self.raw_headers).get("content-type", "application/octet-stream")
                    boundary = secrets.token_hex(13)
                    part_headers = [
                        (f"--{boundary}\r\nContent-Type: {content_type_val}\r\nContent-Range: bytes {start}-{end - 1}/{stat_result.st_size}\r\n\r\n").encode(
                            "latin-1"
                        )
                        for start, end in ranges
                    ]
                    closing = f"--{boundary}--\r\n".encode("latin-1")
                    total_length = sum(len(hdr) + (end - start) + 2 for hdr, (start, end) in zip(part_headers, ranges)) + len(closing)
                    headers = MutableHeaders(raw=list(self.raw_headers))
                    headers["content-type"] = f"multipart/byteranges; boundary={boundary}"
                    headers["content-length"] = str(total_length)
                    await send({"type": "http.response.start", "status": 206, "headers": headers.raw})
                    if send_header_only:
                        await send({"type": "http.response.body", "body": b"", "more_body": False})
                    else:
                        for hdr, (start, end) in zip(part_headers, ranges):
                            await send({"type": "http.response.body", "body": hdr, "more_body": True})
                            await file.seek(start)
                            remaining = end - start
                            while remaining > 0:
                                chunk = await file.read(min(self.chunk_size, remaining))
                                if not chunk:
                                    break
                                remaining -= len(chunk)
                                await send({"type": "http.response.body", "body": chunk, "more_body": True})
                            await send({"type": "http.response.body", "body": b"\r\n", "more_body": True})
                        await send({"type": "http.response.body", "body": closing, "more_body": False})
                    return

            await send({"type": "http.response.start", "status": self.status_code, "headers": self.raw_headers})
            if send_header_only:
                await send({"type": "http.response.body", "body": b"", "more_body": False})
            else:
                more_body = True
                while more_body:
                    chunk = await file.read(self.chunk_size)
                    more_body = len(chunk) == self.chunk_size
                    await send({"type": "http.response.body", "body": chunk, "more_body": more_body})
        finally:
            with anyio.CancelScope(shield=True):
                await file.aclose()
        if self.background is not None:
            await self.background()


class StaticCdn(StaticFilesOptionalAuth):
    def __init__(self, *args, check_dir: bool = False, **kwargs) -> None:
        super().__init__(*args, check_dir=check_dir, **kwargs)

    async def check_config(self) -> None:
        # StaticCdn resolves files from both proxy_cache_dir and preinstalled_dir at request time,
        # so proxy_cache_dir does not need to exist (e.g. local-only mode on a read-only filesystem).
        return

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        response_started = False
        req_content_type = get_content_type(self.get_path(scope)) if scope["type"] == "http" else None

        async def guarded_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                status = message.get("status", 500)
                # Enforce security headers on every outgoing proxy response, including
                # framework-generated 400/416 Range errors and 401/404/405 responses.
                headers = MutableHeaders(raw=list(message.get("headers", [])))
                ct = req_content_type if status in (200, 206, 304) else None
                for name, value in get_security_headers(ct).items():
                    headers[name] = value
                message = {**message, "headers": headers.raw}
            await send(message)

        try:
            try:
                await super().__call__(scope, receive, guarded_send)
            except FileNotFoundError:
                # A concurrent eviction may unlink a cached file between lookup_path and open().
                if response_started:
                    raise
                try:
                    await super().__call__(scope, receive, guarded_send)
                except FileNotFoundError:
                    if response_started:
                        raise
                    raise HTTPException(status_code=404)
        except HTTPException as exc:
            if response_started:
                raise
            headers = {**(exc.headers or {}), **get_security_headers()}
            response = PlainTextResponse(exc.detail or "", status_code=exc.status_code, headers=headers)
            await response(scope, receive, guarded_send)

    def lookup_path(self, path: str) -> typing.Tuple[str, typing.Optional[os.stat_result]]:
        try:
            full_path = str(get_path(settings.assets.proxy_cache_dir, path))
            return full_path, os.stat(full_path)
        except Exception:
            return "", None

    def file_response(self, full_path, stat_result: os.stat_result, scope: Scope, status_code: int = 200) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        content_type = get_content_type(self.get_path(scope))
        if isinstance(response, FileResponse):
            # Upgrade to _PinnedFileResponse so open() happens before headers are sent.
            pinned = _PinnedFileResponse(full_path, status_code=response.status_code, stat_result=stat_result, media_type=content_type)
            for k, v in response.headers.items():
                if k.lower() != "content-type":
                    pinned.headers[k] = v
            response = pinned
            response.headers["content-type"] = content_type
        elif response.status_code != 304:
            response.media_type = content_type
            response.headers["content-type"] = content_type
        for name, value in get_security_headers(content_type).items():
            response.headers[name] = value
        return response

    # exact npm version in the path (e.g. @10.1.1/ or @2.3.6/): npm forbids
    # republishing a version, so the content behind such a url can never change
    _exact_version = re.compile(r"@\d+\.\d+\.\d+(?:[-+][\w.]+)?/")

    async def get_response(self, path: str, scope):
        try:
            response = await super().get_response(path, scope)
        except FileNotFoundError:
            # Concurrent eviction between stat and compression read: resolve once more.
            response = await super().get_response(path, scope)
        # All urls solara itself puts through this proxy pin an exact version
        # (@widgetti/solara-vuetify-app@10.1.1/..., requirejs@2.3.6/...), so a
        # solara upgrade changes the url and busts the cache by construction.
        # Without this header, browsers re-download multi-MB bundles on every
        # cold visit (and behind proxies that add a Set-Cookie, e.g. Cloud Run
        # session affinity, the response is even marked private).
        # Semver-RANGE urls (user-constructed, e.g. pkg@^1/...) are resolved by
        # the cdn at fetch time and can change content under the same url, so
        # they are deliberately not marked immutable.
        if response.status_code in (200, 304) and self._exact_version.search(path):
            response.headers["Cache-Control"] = immutable_cache_control()
        content_type = get_content_type(path) if response.status_code in (200, 304) else None
        for name, value in get_security_headers(content_type).items():
            response.headers[name] = value
        return response


def on_startup():
    if settings.server.vue_templates_http:
        vue_templates.warn_if_unsupported()
    appmod.ensure_apps_initialized()
    # fail fast on a misconfigured state-persistence deployment (secrets/pickle gate; §5.6)
    try:
        import solara.state as solara_state

        solara_state.validate_state_settings()
    except Exception:
        logger.exception("invalid state-persistence configuration")
        raise
    # the dev/test-only kernel-eviction route must never be live in production (§6.4, fail-closed)
    if settings.state.test_eviction and settings.main.mode == "production":
        logger.error("SOLARA_STATE_TEST_EVICTION is enabled but mode is 'production': the kernel-eviction route stays DISABLED. Never enable it in production.")
    # TODO: configure and set max number of threads
    # see https://github.com/encode/starlette/issues/1724
    telemetry.server_start()


def _drain_state_workers(deadline_seconds: float = 5.0) -> None:
    """One bounded, batched, parallel pass draining every kernel's flush worker (§5.3).

    On SIGTERM uvicorn's lifespan teardown closes every context; doing N serial timeout-bounded
    final flushes would blow any grace window under a correlated Redis brownout. So flush all
    workers in parallel under one global deadline first; the subsequent per-context close loop
    then finds persistence already drained and skips the I/O.
    """
    import solara.state as solara_state

    if solara_state.get_backend() is None:
        return
    workers = [c.state_flush_worker for c in list(kernel_context.contexts.values()) if getattr(c, "state_flush_worker", None) is not None]
    if not workers:
        return
    deadline = time.monotonic() + deadline_seconds
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=min(32, len(workers)), thread_name_prefix="solara-state-shutdown")

    def _close_worker(worker):
        remaining = max(0.0, deadline - time.monotonic())
        try:
            worker.close(timeout=remaining)
        except Exception:  # noqa
            logger.exception("error draining state flush worker on shutdown")

    try:
        futures = [pool.submit(_close_worker, worker) for worker in workers]
        for future in futures:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                future.result(timeout=remaining)
            except Exception:  # noqa - hard cap: never let shutdown hang
                pass
    finally:
        # wait=False: do not block past the deadline on a hung worker (Python 3.8: no cancel_futures)
        pool.shutdown(wait=False)


def on_shutdown():
    # bounded, batched final flush BEFORE the close loop, so the closes below skip backend I/O.
    # TODO: uvicorn waits for websocket connections indefinitely by default, so this lifespan
    # teardown may not run until Kubernetes SIGKILLs. Ship deployments with uvicorn's
    # timeout_graceful_shutdown set (documented against terminationGracePeriodSeconds). It is not
    # currently exposed as a solara CLI flag; pass it via a custom uvicorn Config / gunicorn worker.
    try:
        _drain_state_workers()
    except Exception:  # noqa
        logger.exception("error draining state workers on shutdown")
    # shutdown all kernels
    for context in list(kernel_context.contexts.values()):
        try:
            context.close(reason="server-shutdown")
        except:  # noqa
            logger.exception("error closing kernel on shutdown")
    telemetry.server_stop()


@asynccontextmanager
async def lifespan(app):
    """Lifespan context manager for Starlette (replaces on_startup/on_shutdown)."""
    on_startup()
    yield
    on_shutdown()


def readyz(request: Request):
    json, status = server.readyz()
    return JSONResponse(json, status_code=status)


def _sanitize_for_json(value):
    """Convert infinite values to None for JSON serialization."""
    if isinstance(value, (int, float)) and math.isinf(value):
        return None
    return value


# Per-process salt for redacting persist key labels on /resourcez: stable across scrapes of THIS
# process (a hot key correlates over time) but not reversible and not guessable. Deliberately not
# the state secret - resourcez must not couple to the crypto module, and cross-instance label
# correlation is not a goal (scrapers hit one instance at a time).
_RESOURCEZ_LABEL_SALT = secrets.token_bytes(16)


def _resourcez_full_detail_allowed(request: Request) -> bool:
    """Whether this caller may see the identifier-bearing /resourcez breakdowns.

    Non-production (dev on localhost): always. Production: only with a valid bearer token when
    SOLARA_RESOURCEZ_TOKEN is configured; otherwise the caller gets aggregates + hashed labels.
    A missing/wrong token degrades to the redacted view (never an error) so a misconfigured
    scraper loses detail rather than breaking. /readyz is never gated (liveness probe).
    """
    if settings.main.mode != "production":
        return True
    token = settings.main.resourcez_token
    if not token:
        return False
    header = request.headers.get("authorization", "")
    scheme, _, presented = header.partition(" ")
    if scheme.lower() != "bearer" or not presented:
        return False
    return hmac.compare_digest(presented, token)


def _redact_sync_labels(state_stats: Dict[str, Any]) -> Dict[str, Any]:
    """Replace persist key names in the sync_by_key table with a salted hash.

    Persist keys can embed identifiers (the recommended pattern is ``key=f"user:{id}:..."``), so
    the raw label is PII on an ops endpoint. The numbers (syncs/bytes) are kept - a runaway key is
    still visible as a hot hash. Kernel ids are already truncated upstream and left as-is.
    """
    rows = state_stats.get("sync_by_key")
    if not rows:
        return state_stats
    redacted = dict(state_stats)
    redacted["sync_by_key"] = [
        {**row, "key": "sha256:" + hashlib.sha256(_RESOURCEZ_LABEL_SALT + str(row.get("key", "")).encode("utf-8")).hexdigest()[:12]} for row in rows
    ]
    return redacted


async def resourcez(request: Request):
    _ensure_limiter()
    assert limiter is not None
    data: Dict[str, Any] = {}
    verbose = request.query_params.get("verbose", None) is not None
    data["websockets"] = {
        "attempts": WebsocketDebugInfo.attempts,
        "connecting": WebsocketDebugInfo.connecting,
        "open": WebsocketDebugInfo.open,
        "closed": WebsocketDebugInfo.closed,
    }
    from . import patch

    data["threads"] = {
        "created": patch.ThreadDebugInfo.created,
        "running": patch.ThreadDebugInfo.running,
        "stopped": patch.ThreadDebugInfo.stopped,
        "active": threading.active_count(),
    }
    contexts = list(kernel_context.contexts.values())
    data["kernels"] = {
        "total": len(contexts),
        "has_connected": len([k for k in contexts if kernel_context.PageStatus.CONNECTED in k.page_status.values()]),
        "has_disconnected": len([k for k in contexts if kernel_context.PageStatus.DISCONNECTED in k.page_status.values()]),
        "has_closed": len([k for k in contexts if kernel_context.PageStatus.CLOSED in k.page_status.values()]),
        "limiter": {
            "total_tokens": _sanitize_for_json(limiter.total_tokens),
            "borrowed_tokens": _sanitize_for_json(limiter.borrowed_tokens),
            "available_tokens": _sanitize_for_json(limiter.available_tokens),
        },
    }
    default_limiter = anyio.to_thread.current_default_thread_limiter()
    data["anyio.to_thread.limiter"] = {
        "total_tokens": _sanitize_for_json(default_limiter.total_tokens),
        "borrowed_tokens": _sanitize_for_json(default_limiter.borrowed_tokens),
        "available_tokens": _sanitize_for_json(default_limiter.available_tokens),
    }
    # state-persistence health (§7a): cheap, no backend I/O - "is the feature on right now?"
    import solara.state as solara_state

    # verbose widens the sync tables (top 10 -> top 100 keys/kernels by bytes)
    state_stats = solara_state.stats().as_dict(verbose=verbose)
    # The aggregate counters are safe to expose everywhere; only the per-key breakdown carries
    # identifiers. In production without a bearer token, hash the key labels (keep the numbers).
    if not _resourcez_full_detail_allowed(request):
        state_stats = _redact_sync_labels(state_stats)
    if solara_state.get_backend() is None:
        data["state"] = {"status": "off", "circuit_breaker": "closed", **state_stats}
    else:
        breaker_state = solara_state.get_breaker().state
        degraded = breaker_state != "closed" or state_stats.get("backend_last_error") is not None
        data["state"] = {"status": "degraded" if degraded else "healthy", "circuit_breaker": breaker_state, **state_stats}
    if verbose:
        try:
            import psutil

            def expand(named_tuple):
                return {key: getattr(named_tuple, key) for key in named_tuple._fields}

            data["cpu"] = {}
            try:
                data["cpu"]["percent"] = psutil.cpu_percent()
            except Exception as e:
                data["cpu"]["percent"] = str(e)
            try:
                data["cpu"]["count"] = psutil.cpu_count()
            except Exception as e:
                data["cpu"]["count"] = str(e)
            try:
                data["cpu"]["times"] = expand(psutil.cpu_times())
                data["cpu"]["times"]["per_cpu"] = [expand(x) for x in psutil.cpu_times(percpu=True)]
            except Exception as e:
                data["cpu"]["times"] = str(e)
            try:
                data["cpu"]["times_percent"] = expand(psutil.cpu_times_percent())
                data["cpu"]["times_percent"]["per_cpu"] = [expand(x) for x in psutil.cpu_times_percent(percpu=True)]
            except Exception as e:
                data["cpu"]["times_percent"] = str(e)
            try:
                memory = psutil.virtual_memory()
            except Exception as e:
                data["memory"] = str(e)
            else:
                data["memory"] = {
                    "bytes": expand(memory),
                    "GB": {key: getattr(memory, key) / 1024**3 for key in memory._fields},
                }

        except ModuleNotFoundError:
            pass

    json_string = json.dumps(data, indent=2)
    return Response(content=json_string, media_type="application/json")


class SolaraGZipMiddleware(GZipMiddleware):
    """GZipMiddleware that sends a response that already has a Content-Encoding as it is.

    The static mounts compress each file once (see StaticFilesOptionalAuth.get_response), and older
    starlette versions would gzip such a response again. Other responses, also static files that
    compress.py leaves alone (an unlisted suffix, a large file), get gzip as before.
    """

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        app = self.app

        async def app_skipping_encoded(scope: Scope, receive: Receive, gzip_send: Send) -> None:
            target = gzip_send

            async def app_send(message: Message) -> None:
                nonlocal target
                if message["type"] == "http.response.start" and "content-encoding" in Headers(raw=message["headers"]):
                    target = send
                await target(message)

            await app(scope, receive, app_send)

        # a copy per request, so the gzip responder of this request wraps our app
        middleware = copy.copy(self)
        middleware.app = app_skipping_encoded
        await GZipMiddleware.__call__(middleware, scope, receive, send)


middleware = [
    # SOLARA_SERVER_HTTP_GZIP=false to disable, e.g. when a fronting proxy
    # (nginx/caddy) does the compressing
    *([Middleware(SolaraGZipMiddleware, minimum_size=1000)] if settings.server.http_gzip else []),
]

if has_auth_support:
    middleware = [
        *middleware,
        Middleware(
            MutateDetectSessionMiddleware,
            secret_key=settings.session.secret_key,  # type: ignore
            session_cookie="solara-session",  # type: ignore
            https_only=settings.session.https_only,  # type: ignore
            same_site=settings.session.same_site,  # type: ignore
        ),
        Middleware(AuthenticationMiddleware, backend=AuthBackend()),
    ]

routes_auth = []
if has_auth_support:
    routes_auth = [
        Route("/_solara/auth/authorize", endpoint=authorize),  #
        Route("/_solara/auth/logout", endpoint=logout),
        Route("/_solara/auth/login", endpoint=login),
    ]
routes = [
    Route("/readyz", endpoint=readyz),
    Route("/resourcez", endpoint=resourcez),
    *routes_auth,
    Route("/jupyter/api/kernels/{id}", endpoint=kernels),
    WebSocketRoute("/jupyter/api/kernels/{kernel_id}/{name}", endpoint=kernel_connection),
    Route("/", endpoint=root),
    Route("/{fullpath}", endpoint=root),
    Route("/_solara/api/close/{kernel_id}", endpoint=close, methods=["POST"]),
    # dev/test-only, fail-closed (§6.4): the handler returns 404 unless explicitly enabled
    Route("/_solara/api/evict/{kernel_id}", endpoint=evict, methods=["POST"]),
    Route("/_solara/vue-template/{filename:path}", endpoint=vue_template, methods=["GET", "HEAD"]),
    # only enable when the proxy is turned on, otherwise if the directory does not exists we will get an exception
    *([Mount(f"/{cdn_url_path}", app=StaticCdn(directory=settings.assets.proxy_cache_dir))] if solara.settings.assets.proxy else []),
    Mount(f"{prefix}/static/public", app=StaticPublic()),
    Mount(f"{prefix}/static/assets", app=StaticAssets()),
    Mount(f"{prefix}/jupyter/nbextensions", app=StaticNbFiles()),
    Mount(f"{prefix}/static", app=StaticFilesOptionalAuth(directory=server.solara_static)),
    Route("/{fullpath:path}", endpoint=root),
]

app = Starlette(routes=routes, lifespan=lifespan, middleware=middleware)

# Uncomment the lines below to test solara mouted under a subpath
# def myroot(request: Request):
#     return JSONResponse({"framework": "solara"})

# routes_test_sub = [Route("/", endpoint=myroot), Mount("/foo/", routes=routes)]
# app = Starlette(routes=routes_test_sub, on_startup=[on_startup], on_shutdown=[on_shutdown], middleware=middleware)
