import json
import logging
import pdb
import queue
import re
import struct
import threading
import warnings
import weakref
from binascii import b2a_base64
from datetime import datetime
from typing import Any, FrozenSet, Optional, Set, Union

import ipykernel
import ipykernel.kernelbase
import jupyter_client.session as session
from dateutil.tz import tzlocal  # type: ignore
from ipykernel.comm import CommManager
from zmq.eventloop.zmqstream import ZMQStream

import solara
from solara.server.shell import SolaraInteractiveShell

from . import settings, websocket

logger = logging.getLogger("solara.server.kernel")
ipykernel_major = int(ipykernel.__version__.split(".")[0])

jsonmodule = json


class _NoSuchCommFilter(logging.Filter):
    # A soft-remount tears down the client's old widget manager, which sends comm_close/comm_msg
    # for the previous kernel's comms over the reconnected socket - but that socket now serves a
    # fresh kernel that never knew those comm ids, so the `comm` package logs "No such comm: <id>"
    # once per widget. The kernel already handles this correctly (ignores the message); the log
    # line is pure noise on every failover. Drop only that benign message - keep the meaningful
    # "No such comm target registered" error, which signals a genuinely missing comm target.
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        return not (message.startswith("No such comm: ") and "target" not in message)


# the `comm` package (comm.base_comm) logs on the "Comm" logger; install the filter once at import
logging.getLogger("Comm").addFilter(_NoSuchCommFilter())

DEFAULT_ALLOWED_COMM_TARGETS: FrozenSet[str] = frozenset({"jupyter.widget.control", "solara.control"})
_MAX_LOGGED_CHARS = 200


def _format_log_value(value: object, max_chars: int = _MAX_LOGGED_CHARS) -> str:
    if isinstance(value, str):
        if len(value) > max_chars:
            return repr(value[:max_chars] + "... (truncated)")
        return repr(value)
    if value is None or isinstance(value, bool):
        return repr(value)
    # Numbers (int can have thousands of digits) and containers are logged by type only.
    return f"<{type(value).__name__}>"


def get_allowed_comm_targets() -> FrozenSet[str]:
    extra = settings.main.allowed_comm_target_list()
    if not extra:
        return DEFAULT_ALLOWED_COMM_TARGETS
    return DEFAULT_ALLOWED_COMM_TARGETS | frozenset(extra)


def _widget_control_comm_target(comm, msg):
    # ipywidgets stores the control comm in a single class attribute (Widget._control_comm)
    # shared by all sessions. Keep the handler bound to the comm that opened it so replies
    # always carry that session's comm_id and go to that session's kernel.
    # Local imports avoid a circular import with kernel_context.
    import ipywidgets.widgets.widget as ipywidgets_widget

    from . import kernel_context

    metadata = msg.get("metadata") if isinstance(msg, dict) else None
    version = metadata.get("version", "") if isinstance(metadata, dict) else ""
    expected_major = str(getattr(ipywidgets_widget, "CONTROL_PROTOCOL_VERSION_MAJOR", "1"))
    if not isinstance(version, str) or version.split(".")[0] != expected_major:
        expected_version = getattr(ipywidgets_widget, "__control_protocol_version__", "1.0.0")
        raise ValueError(f"Incompatible widget control protocol versions: received version {_format_log_value(version)}, expected version {expected_version!r}")

    # Bind the lazy kernel trait while this session's context is active.
    _ = getattr(comm, "kernel", None)
    comm_ref = weakref.ref(comm)

    def on_msg(msg):
        active_comm = comm_ref()
        if active_comm is None:
            return
        content = msg.get("content") if isinstance(msg, dict) else None
        data = content.get("data") if isinstance(content, dict) else None
        method = data.get("method") if isinstance(data, dict) else None
        if method == "request_states":
            context = kernel_context.get_current_context()
            full_state = {}
            for widget in list(context.widgets.values()):
                full_state[widget.model_id] = {
                    "model_name": widget._model_name,
                    "model_module": widget._model_module,
                    "model_module_version": widget._model_module_version,
                    "state": widget.get_state(drop_defaults=False),
                }
            full_state, buffer_paths, buffers = ipywidgets_widget._remove_buffers(full_state)
            active_comm.send(
                dict(
                    method="update_states",
                    states=full_state,
                    buffer_paths=buffer_paths,
                ),
                buffers=buffers,
            )
        else:
            raise RuntimeError(f'Unknown front-end to back-end widget control msg with method "{method}"')

    comm.on_msg(on_msg)
    del comm


def register_widget_control_comm_target(kernel: "Kernel") -> None:
    kernel.comm_manager.register_target("jupyter.widget.control", _widget_control_comm_target)


class SolaraCommManager(CommManager):
    def _send_comm_close(self, comm_id: str) -> None:
        if len(comm_id) > _MAX_LOGGED_CHARS:
            return
        kernel = getattr(self, "kernel", None)
        if kernel is None or kernel.session is None or kernel.iopub_socket is None:
            return
        parent = kernel.get_parent("shell") if ipykernel_major >= 6 else kernel.get_parent()
        kernel.session.send(
            kernel.iopub_socket,
            "comm_close",
            {"comm_id": comm_id, "data": {}},
            metadata={},
            parent=parent,
        )

    def comm_open(self, stream, ident, msg):
        content = msg.get("content") if isinstance(msg, dict) else None
        target = content.get("target_name") if isinstance(content, dict) else None
        comm_id = content.get("comm_id") if isinstance(content, dict) else None
        # Client-controlled JSON: target_name and comm_id may be missing, non-string, or unhashable.
        if not isinstance(target, str) or not isinstance(comm_id, str) or target not in get_allowed_comm_targets():
            if logger.isEnabledFor(logging.WARNING):
                model_module = None
                model_name = None
                if isinstance(content, dict):
                    data = content.get("data")
                    if isinstance(data, dict):
                        state = data.get("state")
                        if isinstance(state, dict):
                            raw_module = state.get("_model_module")
                            raw_name = state.get("_model_name")
                            if isinstance(raw_module, str):
                                model_module = raw_module
                            if isinstance(raw_name, str):
                                model_name = raw_name
                logger.warning(
                    "Dropped comm_open for target=%s comm_id=%s model_module=%s model_name=%s",
                    _format_log_value(target),
                    _format_log_value(comm_id),
                    _format_log_value(model_module),
                    _format_log_value(model_name),
                )
            if isinstance(comm_id, str):
                self._send_comm_close(comm_id)
            return
        super().comm_open(stream, ident, msg)


# from jupyter_client/jsonutil.py
def _ensure_tzinfo(dt: datetime) -> datetime:
    """Ensure a datetime object has tzinfo
    If no tzinfo is present, add tzlocal
    """
    if not dt.tzinfo:
        # No more naïve datetime objects!
        warnings.warn(
            "Interpreting naive datetime as local %s. Please add timezone info to timestamps." % dt,
            DeprecationWarning,
            stacklevel=4,
        )
        dt = dt.replace(tzinfo=tzlocal())
    return dt


def json_default(obj):
    """default function for packing objects in JSON."""
    if isinstance(obj, datetime):
        obj = _ensure_tzinfo(obj)
        return obj.isoformat().replace("+00:00", "Z")
    elif isinstance(obj, bytes):
        return b2a_base64(obj).decode("ascii")
    if type(obj).__module__ == "numpy":
        import numpy as np

        if isinstance(obj, np.number):
            return obj.item()
        else:
            raise TypeError("%r is not JSON serializable" % obj)
    else:
        raise TypeError("%r is not JSON serializable" % obj)


def json_dumps(data):
    try:
        return jsonmodule.dumps(data)
    except TypeError:
        logger.warning("Invalid JSON, will try a with a more forgiving json encoder")
    return jsonmodule.dumps(
        data,
        default=json_default,
        ensure_ascii=False,
        allow_nan=False,
    )


ipykernel_version = tuple(map(int, re.split(r"\D+", ipykernel.__version__)[:3]))
if ipykernel_version >= (6, 18, 0):
    import comm.base_comm

    class Comm(comm.base_comm.BaseComm):
        kernel: Union[ipykernel.kernelbase.Kernel, None]

        def __init__(self, **kwargs) -> None:
            if ipykernel.kernelbase.Kernel.initialized():
                self.kernel = ipykernel.kernelbase.Kernel.instance()
            else:
                self.kernel = None
            super().__init__(**kwargs)

        def close(self, *args, **kwargs) -> None:
            try:
                super().close(*args, **kwargs)
            except KeyError:
                # A widget can be closed after its kernel closed (e.g. __del__ when the
                # garbage collector finds it) or from a thread bound to a different kernel.
                # get_comm_manager() is context-based, so it then resolves to a manager that
                # never registered this comm, and upstream unregister_comm pops the comm id
                # non-tolerantly. The comm is dead either way; the KeyError only buries real
                # errors in teardown output as unraisable-exception noise.
                pass

        def publish_msg(self, msg_type, data=None, metadata=None, buffers=None, **keys):
            if self.kernel is None or self.kernel.session is None:
                return
            data = {} if data is None else data
            metadata = {} if metadata is None else metadata
            content = dict(data=data, comm_id=self.comm_id, **keys)
            self.kernel.session.send(
                self.kernel.iopub_socket,
                msg_type,
                content,
                metadata=metadata,
                parent=self.kernel.get_parent("shell"),
                ident=self.topic,
                buffers=buffers,
            )

    comm.create_comm = Comm

    def get_comm_manager():
        from .kernel_context import get_current_context, has_current_context

        if has_current_context():
            return get_current_context().kernel.comm_manager
        else:
            return global_comm_manager

    global_comm_manager = comm.get_comm_manager()
    comm.get_comm_manager = get_comm_manager

# from notebook.base.zmqhandlers import serialize_binary_message
# this saves us a dependency on notebook/jupyter_server when e.g.
# running on pyodide


def _fix_msg(msg):
    # makes sure the msg can be json serializable
    # instead of using a callable like in jupyter_client (i.e. json_default)
    # we replace the keys we know are problematic
    # this allows us to use a faster json serializer in the future
    if "header" in msg and "date" in msg["header"]:
        # this is what jupyter_client.jsonutil.json_default does
        msg["header"]["date"] = msg["header"]["date"].isoformat().replace("+00:00", "Z")
    if "parent_header" in msg and "date" in msg["parent_header"]:
        # date is already a string if it's copied from the header that is not turned into a datetime
        # maybe we should do that in server.py
        date = msg["parent_header"]["date"]
        if isinstance(date, datetime):
            msg["parent_header"]["date"] = date.isoformat().replace("+00:00", "Z")


def serialize_binary_message(msg):
    """serialize a message as a binary blob

    Header:

    4 bytes: number of msg parts (nbufs) as 32b int
    4 * nbufs bytes: offset for each buffer as integer as 32b int

    Offsets are from the start of the buffer, including the header.

    Returns
    -------

    The message serialized to bytes.

    """
    # don't modify msg or buffer list in-place
    msg = msg.copy()
    buffers = list(msg.pop("buffers"))
    bmsg = json_dumps(msg).encode("utf8")
    buffers.insert(0, bmsg)
    nbufs = len(buffers)
    offsets = [4 * (nbufs + 1)]
    for buf in buffers[:-1]:
        offsets.append(offsets[-1] + len(buf))
    offsets_buf = struct.pack("!" + "I" * (nbufs + 1), nbufs, *offsets)
    buffers.insert(0, offsets_buf)
    return b"".join(buffers)


def deserialize_binary_message(bmsg):
    """deserialize a message from a binary blog

    Header:

    4 bytes: number of msg parts (nbufs) as 32b int
    4 * nbufs bytes: offset for each buffer as integer as 32b int

    Offsets are from the start of the buffer, including the header.

    Returns
    -------
    message dictionary
    """
    nbufs = struct.unpack("!i", bmsg[:4])[0]
    offsets = list(struct.unpack("!" + "I" * nbufs, bmsg[4 : 4 * (nbufs + 1)]))
    offsets.append(None)
    bufs = []
    for start, stop in zip(offsets[:-1], offsets[1:]):
        bufs.append(bmsg[start:stop])
    msg = json.loads(bufs[0].decode("utf8"))
    msg["buffers"] = bufs[1:]
    return msg


SESSION_KEY = b"solara"


class WebsocketStream:
    def __init__(self, session, channel: str):
        self.session = session
        self.channel = channel


class WebsocketStreamWrapper(ZMQStream):
    def __init__(self, websocket, channel):
        self.websocket = websocket
        self.channel = channel

    def flush(self, *ignore):
        pass


def send_websockets(websockets: Set[websocket.WebsocketWrapper], binary_msg):
    for ws in list(websockets):
        try:
            ws.send(binary_msg)
        except websocket.WebSocketDisconnect:
            # ignore the exception, we tried to send while websocket closed
            # just remove it from the websocket set
            try:
                # websocket can be modified by another thread
                websockets.remove(ws)
            except KeyError:
                pass  # already removed
        except Exception as e:  # noqa
            logger.exception("Error sending message: %s, closing websocket", e)
            try:
                ws.close()
            except websocket.WebSocketDisconnect:
                pass  # was already closed, which triggered the original exception
            except Exception as e2:  # noqa
                logger.exception("Error closing websocket: %s %s", e, e2)
            try:
                # websocket can be modified by another thread
                websockets.remove(ws)
            except KeyError:
                pass  # already removed


class SessionWebsocket(session.Session):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.websockets: Set[websocket.WebsocketWrapper] = set()  # map from .. msg id to websocket?

    def close(self):
        for ws in list(self.websockets):
            try:
                ws.close()
            except:  # noqa
                pass

    def send(
        self,
        stream,
        msg_or_type,
        content=None,
        parent=None,
        ident=None,
        buffers=None,
        track=False,
        header=None,
        metadata=None,
    ):
        if stream is None:
            return  # can happen when the kernel is closed but someone was still trying to send a message
        try:
            if isinstance(msg_or_type, dict):
                msg = msg_or_type
            else:
                msg = self.msg(
                    msg_or_type,
                    content=content,
                    parent=parent,
                    header=header,
                    metadata=metadata,
                )
            _fix_msg(msg)
            msg["channel"] = stream.channel
            # not using pdb guard for performance reasons
            try:
                if buffers:
                    msg["buffers"] = [memoryview(k).cast("b") for k in buffers]
                    wire_message = serialize_binary_message(msg)
                else:
                    wire_message = json_dumps(msg)
            except Exception:
                logger.exception("Could not serialize message: %r", msg)
                if settings.main.use_pdb:
                    pdb.post_mortem()
                raise
            send_websockets(self.websockets, wire_message)
        except Exception as e:
            logger.exception("Error sending message: %s", e)


class Kernel(ipykernel.kernelbase.Kernel):
    session: SessionWebsocket  # type: ignore
    # Ideally we have `session = Instance(Session, allow_none=True)`, but MyPy does not like it

    implementation = "solara"
    implementation_version = solara.__version__
    banner = "solara"

    def __init__(self):
        super().__init__()
        self.session = SessionWebsocket(parent=self, key=SESSION_KEY)
        self.msg_queue = queue.Queue()  # type: ignore
        self.stream = self.iopub_socket = WebsocketStream(self.session, "iopub")
        # on github action the next line gives a mypy error:
        # solara/server/kernel.py:111: error: "SessionWebsocket" has no attribute "stream"
        # not sure why we cannot reproduce that locally
        self.session.stream = self.iopub_socket  # type: ignore
        if ipykernel_version >= (6, 18, 0):
            # from this version on, ipykernel uses the comm package https://github.com/ipython/ipykernel/pull/973
            self.comm_manager = SolaraCommManager(parent=self, kernel=self)
            import ipywidgets.widgets.widget

            if hasattr(ipywidgets.widgets.widget, "Comm"):
                ipywidgets.widgets.widget.Comm = Comm
                ipywidgets.widgets.widget.Widget.comm.klass = Comm
        else:
            self.comm_manager = SolaraCommManager(parent=self, kernel=self)
        self.log = logging.getLogger("fake")

        comm_msg_types = ["comm_open", "comm_msg", "comm_close"]
        for msg_type in comm_msg_types:
            self.shell_handlers[msg_type] = getattr(self.comm_manager, msg_type)
        # Lazily create SolaraInteractiveShell on first access: most Solara sessions
        # never invoke IPython display/get_ipython, and eager shell creation dominates
        # per-session boot time and idle memory.
        self._shell: Optional[SolaraInteractiveShell] = None
        self._shell_lock = threading.Lock()
        self._last_shell_parent: Optional[Any] = None
        self._closed = False

    @property
    def shell(self) -> SolaraInteractiveShell:
        shell = self._shell
        if shell is not None:
            return shell
        if self._closed:
            return None  # type: ignore[return-value]
        with self._shell_lock:
            shell = self._shell
            if shell is None and not self._closed:
                shell = SolaraInteractiveShell()
                shell.display_pub.session = self.session
                shell.display_pub.pub_socket = self.iopub_socket
                if self._last_shell_parent is not None:
                    shell.set_parent(self._last_shell_parent)
                self._shell = shell
            return self._shell  # type: ignore[return-value]

    @shell.setter
    def shell(self, value: Optional[SolaraInteractiveShell]) -> None:
        with self._shell_lock:
            self._shell = value

    def close(self):
        if self.comm_manager is None:
            raise RuntimeError("Kernel already closed")
        with self._shell_lock:
            self._closed = True
        self.session.close()
        self._cleanup_references()

    def _cleanup_references(self):
        try:
            # all of these reduce the circular references
            # making it easier for the garbage collector to clean up
            self.shell_handlers.clear()
            self.control_handlers.clear()
            for comm_object in list(self.comm_manager.comms.values()):  # type: ignore
                comm_object.close()
            self.comm_manager.targets.clear()  # type: ignore
            # self.comm_manager.kernel points to us, but we cannot set it to None
            # so we remove the circular reference by setting the comm_manager to None
            self.comm_manager = None  # type: ignore
            self.session.parent = None  # type: ignore
            # ipykernel >= 7 makes _parent_ident a LazyDict of lambdas that reference this kernel,
            # a cycle. It is only kept for backward compatibility, ipykernel itself does not read it.
            self._parent_ident = {"shell": b"", "control": b""}

            with self._shell_lock:
                self._closed = True
                shell = self._shell
                self._shell = None
                self._last_shell_parent = None
            if shell is not None:
                shell.display_pub.session = None  # type: ignore
                shell.display_pub.pub_socket = None  # type: ignore
                try:
                    shell._break_reference_cycles()
                except Exception:
                    # the cycle gc will free the shell, continue the cleanup
                    logger.exception("Error breaking reference cycles in the shell, not fatal")
                del shell.__dict__
            self.session.websockets.clear()
            self.session.stream = None  # type: ignore
            self.session = None  # type: ignore
            self.stream.session = None  # type: ignore
            self.stream = None  # type: ignore
            self.iopub_socket = None  # type: ignore
        except Exception:
            logger.exception("Error cleaning up references from kernel, not fatal")

    async def _flush_control_queue(self):
        pass

    # these don't work from non-main thread, and we do not care about them I think
    # TODO: it seems that if post_handler_hook is not override, the flask reload tests fails
    # for unknown reason
    def pre_handler_hook(self, *args):
        pass

    def post_handler_hook(self, *args):
        pass

    def set_parent(self, ident, parent, channel="shell"):
        """Overridden from parent to tell the display hook and output streams
        about the parent message.
        """
        if ipykernel_major < 6:
            # the channel argument was added in 6.0
            super().set_parent(ident, parent)
        else:
            super().set_parent(ident, parent, channel)
        if channel == "shell":
            with self._shell_lock:
                if not self._closed:
                    self._last_shell_parent = parent
                shell = self._shell
            if shell is not None:
                shell.set_parent(parent)
