"""Opt-in lightweight dict-backed widgets and render-pass frame batching.

Enabled with ``SOLARA_SERVER_WIDGET_BACKEND=fast`` (``settings.server.widget_backend``).
Replaces eligible pure-Python ``ipyvue`` widgets (``VueWidget``, ``VueTemplate``,
``Template``, ``VueComponent``) with ``__slots__`` ``DictWidget`` proxies that skip
``traitlets.HasTraits`` construction overhead and pre-serialize class default JSON
tails once per widget class.

When ``SOLARA_SERVER_WIDGET_BATCH=true`` (``settings.server.widget_batch``) is also
enabled and a single websocket is attached, render passes coalesce widget creates,
updates, closes, and interleaved stock iopub messages into one ``solara_batch``
websocket frame with class defaults sent once per connection.
When ``widget_batch`` is false (the default), when multiple websockets are attached
(for example, a popout window), or outside a render pass, standard Jupyter
``comm_open`` / ``comm_msg`` / ``comm_close`` messages are sent.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import inspect
import json
import logging
import math
import os
import sys
import threading
import time
import types
import weakref
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

import ipyvue
import ipywidgets
import ipywidgets.widgets.widget as _iw
import reacton.core as _rcore
import traitlets

from . import kernel as _skernel
from . import kernel_context as _kc
from . import settings as _settings
from . import vue_templates as _vue_templates

logger = logging.getLogger("solara.server.fast_widget")

_fl_mod = sys.modules["ipyvue.ForceLoad"]
_tpl_mod = sys.modules["ipyvue.Template"]
_vcr_mod = sys.modules["ipyvue.VueComponentRegistry"]
_vtw_mod = sys.modules["ipyvue.VueTemplateWidget"]
_vw_mod = sys.modules["ipyvue.VueWidget"]

_FORCE_LOAD = _fl_mod.force_load_instance
_STOCK_WIDGET_TO_JSON = _iw._widget_to_json
_MISSING = object()
_JSON_ENCODE = json.JSONEncoder(separators=(",", ":"), ensure_ascii=False, default=_skernel.json_default).encode
_STRICT_JSON_ENCODE = json.JSONEncoder(separators=(",", ":"), ensure_ascii=False, allow_nan=False, default=_skernel.json_default).encode
_STOCK_STRICT_JSON_ENCODE = json.JSONEncoder(allow_nan=False).encode

_SAFE_INITS = frozenset(
    {
        _iw.Widget.__init__,
        ipywidgets.DOMWidget.__init__,
        _vw_mod.VueWidget.__init__,
        _vtw_mod.VueTemplate.__init__,
        _tpl_mod.Template.__init__,
        _vcr_mod.VueComponent.__init__,
    }
)
_ALWAYS_KEEP_TRIM = frozenset(
    {
        "_model_name",
        "_model_module",
        "_model_module_version",
        "_view_name",
        "_view_module",
        "_view_module_version",
        "_jupyter_vue",
        "children",
        "layout",
        "_events",
        "v_model",
        "v_slots",
        "events",
        "template",
        "scoped_css_support",
        "name",
        "component",
        "components",
        "tag",
    }
)
# Properties that the JS base models default to these exact values; only trim
# when the Python class default equals the JS default.
_JS_BASE_DEFAULTS: dict[str, Any] = {
    "slot": None,
    "style_": None,
    "class_": None,
    "attributes": None,
    "v_on": None,
    "_dom_classes": [],
    "_view_count": None,
    "tabbable": None,
    "tooltip": None,
    "css": None,
    "methods": None,
    "data": None,
    "_component_instances": [],
    "source_url": None,
}
_BINARY_TRAIT_TYPES = tuple(t for t in (getattr(traitlets, "Bytes", None), getattr(traitlets, "CBytes", None)) if t is not None)

_SCHEMA_CACHE: weakref.WeakKeyDictionary[Any, FastWidgetSchema] = weakref.WeakKeyDictionary()
_ELIGIBLE_CACHE: weakref.WeakKeyDictionary[Any, bool] = weakref.WeakKeyDictionary()
_ESCAPED_STR_CACHE: dict[str, str] = {}
_SEQ_LOCK = threading.Lock()
_WIDGET_SEQ = 0
_MSG_SEQ = 0
_NEXT_SCHEMA_ID = 0
_INSTALLED = False


def _next_widget_id() -> str:
    global _WIDGET_SEQ
    with _SEQ_LOCK:
        _WIDGET_SEQ += 1
        return f"dw{_WIDGET_SEQ}"


def _next_msg_id(prefix: str = "pm") -> str:
    global _MSG_SEQ
    with _SEQ_LOCK:
        _MSG_SEQ += 1
        return f"{prefix}{_MSG_SEQ}"


def _values_equal(a: Any, b: Any) -> bool:
    if a is b:
        return True
    if a is _MISSING or b is _MISSING:
        return False
    try:
        return bool(a == b)
    except Exception:
        return False


def _escape_str_cached(s: str) -> str:
    hit = _ESCAPED_STR_CACHE.get(s)
    if hit is not None:
        return hit
    enc = _JSON_ENCODE(s)
    if len(_ESCAPED_STR_CACHE) < 1024:
        _ESCAPED_STR_CACHE[s] = enc
    return enc


def _fast_to_json(x: Any, manager: Any) -> Any:
    if type(x) is DictWidget:
        return f"IPY_MODEL_{x._model_id}"
    if isinstance(x, list):
        return [_fast_to_json(i, manager) for i in x]
    if isinstance(x, tuple):
        return [_fast_to_json(i, manager) for i in x]
    if isinstance(x, dict):
        return {k: _fast_to_json(v, manager) for k, v in x.items()}
    return _STOCK_WIDGET_TO_JSON(x, manager)


def _contains_bytes(val: Any) -> bool:
    if isinstance(val, (bytes, bytearray, memoryview)):
        return True
    if isinstance(val, (list, tuple, set)):
        return any(_contains_bytes(item) for item in val)
    if isinstance(val, dict):
        return any(_contains_bytes(v) for v in val.values())
    return False


def _has_binary_default(trait: Any) -> bool:
    if _BINARY_TRAIT_TYPES and isinstance(trait, _BINARY_TRAIT_TYPES):
        return True
    for sub in getattr(trait, "trait_types", ()):
        if _has_binary_default(sub):
            return True
    inner = getattr(trait, "_trait", None)
    if inner is not None and _has_binary_default(inner):
        return True
    val_trait = getattr(trait, "_value_trait", None)
    if val_trait is not None and _has_binary_default(val_trait):
        return True
    dv = trait.default_value
    if dv is traitlets.Undefined:
        try:
            dv = trait.make_dynamic_default()
        except Exception:
            dv = None
    return _contains_bytes(dv)


def is_eligible(cls: Any) -> bool:
    """Return True when ``cls`` can be safely represented by a ``DictWidget``."""
    if not isinstance(cls, type):
        return False
    hit = _ELIGIBLE_CACHE.get(cls)
    if hit is not None:
        return hit
    cls_any: Any = cls
    # Computed dynamically so patch.patch() wrapping Widget.close and ipyvue 1.13+
    # base close() (which only clears event handlers, as DictWidget.close does) stay eligible.
    safe_closes = (
        _iw.Widget.close,
        ipywidgets.DOMWidget.close,
        _vw_mod.VueWidget.close,
        _vtw_mod.VueTemplate.close,
        _tpl_mod.Template.close,
        _vcr_mod.VueComponent.close,
    )
    fast_prepare = cls.__dict__.get("_fast_widget_prepare")
    has_fast_hook = isinstance(fast_prepare, (classmethod, staticmethod)) or callable(fast_prepare)
    ok = (
        issubclass(cls, (_vw_mod.VueWidget, _vtw_mod.VueTemplate, _tpl_mod.Template, _vcr_mod.VueComponent))
        and (has_fast_hook or (cls_any.__init__ in _SAFE_INITS and cls_any.close in safe_closes))
        and not any("sync_ref" in t.metadata for t in cls_any.class_traits().values())
    )
    if ok:
        all_gens = getattr(cls, "_all_trait_default_generators", {})
        for name, trait in cls_any.class_traits(sync=True).items():
            if _has_binary_default(trait):
                ok = False
                break
            gen = all_gens.get(name)
            if gen is not None and gen != trait.default and name != "scoped_css_support":
                ok = False
                break
        # VueTemplate subclasses with dynamic `components` rely on ipyvue's create_widget/update_ref/destroy_widget messages.
        if ok and issubclass(cls, _vtw_mod.VueTemplate):
            comp_trait = cls_any.class_traits().get("components")
            if comp_trait is not None:
                dv = comp_trait.make_dynamic_default() if comp_trait.default_value is traitlets.Undefined else comp_trait.default_value
                if dv:
                    ok = False
    if ok:
        handler_types = (traitlets.traitlets.ObserveHandler, traitlets.traitlets.ValidateHandler)
        for base in cls.__mro__:
            if base is _iw.Widget:
                break
            for val in base.__dict__.values():
                if isinstance(val, handler_types):
                    ok = False
                    break
            if not ok:
                break
    _ELIGIBLE_CACHE[cls] = ok
    return ok


class FastWidgetSchema:
    __slots__ = (
        "_cls_ref",
        "cls_id",
        "sync_names",
        "sync_set",
        "all_names",
        "defaults",
        "kv_json",
        "tail_cache",
        "trim_names",
        "trim_tail_cache",
        "custom_to_json",
        "custom_from_json",
        "is_vue_template",
        "is_vue_widget",
        "vue_methods",
        "vue_events",
        "large_str_props",
        "template_abs_path",
        "_tpl_content",
        "has_fast_prepare",
        "nonfinite_trim_names",
        "compact_schema_valid",
    )

    def __init__(self, cls: Any) -> None:
        global _NEXT_SCHEMA_ID
        with _SEQ_LOCK:
            _NEXT_SCHEMA_ID += 1
            self.cls_id = f"c{_NEXT_SCHEMA_ID}"
        # Weak ref avoids keeping the WeakKeyDictionary key alive in _SCHEMA_CACHE.
        self._cls_ref = weakref.ref(cls)
        self.is_vue_template = issubclass(cls, _vtw_mod.VueTemplate)
        self.is_vue_widget = issubclass(cls, _vw_mod.VueWidget)
        # Store only a bool here: a bound classmethod would retain cls strongly and defeat _SCHEMA_CACHE.
        self.has_fast_prepare: bool = "_fast_widget_prepare" in cls.__dict__
        all_traits = cls.class_traits()
        sync_traits = cls.class_traits(sync=True)
        self.all_names = frozenset(all_traits)
        self.sync_names = tuple(sync_traits)
        self.sync_set = frozenset(self.sync_names)

        self.vue_methods: dict[str, Callable] = {}
        if self.is_vue_template:
            for attr_name in dir(cls):
                if attr_name.startswith("vue_"):
                    fn = getattr(cls, attr_name)
                    if callable(fn):
                        self.vue_methods[attr_name[4:]] = fn
        self.vue_events = tuple(self.vue_methods)

        self.template_abs_path: str | None = None
        self._tpl_content: str | None = None
        if self.is_vue_template:
            tf = getattr(cls, "template_file", None)
            if isinstance(tf, str):
                self.template_abs_path = os.path.normpath(os.path.abspath(tf))
            elif isinstance(tf, tuple):
                self.template_abs_path = os.path.normpath(os.path.join(os.path.dirname(tf[0]), tf[1]))

        if issubclass(cls, _tpl_mod.Template):
            self.large_str_props = frozenset({"template"})
        elif issubclass(cls, _vcr_mod.VueComponent):
            self.large_str_props = frozenset({"component"})
        else:
            self.large_str_props = frozenset()

        defaults: dict[str, Any] = {}
        for name, trait in all_traits.items():
            if name in sync_traits:
                continue
            dv = trait.default_value
            if dv is traitlets.Undefined:
                try:
                    val_ns = trait.make_dynamic_default()
                except Exception:
                    val_ns = None
            else:
                val_ns = dv
            defaults[name] = val_ns

        kv_json: dict[str, str] = {}
        custom_to_json: dict[str, Callable] = {}
        custom_from_json: dict[str, Callable] = {}
        trim_names: list[str] = []
        nonfinite_trim_names: list[str] = []
        for name, trait in sync_traits.items():
            if name == "layout":
                val: Any = None
            elif name == "_jupyter_vue":
                val = _FORCE_LOAD
            elif name == "scoped_css_support" and self.is_vue_template:
                val = getattr(ipyvue, "scoped_css_support", False)
            elif name == "events" and self.is_vue_template:
                val = list(self.vue_events)
            elif name == "template" and self.is_vue_template:
                if self.template_abs_path is not None:
                    val = ""
                else:
                    dv = trait.default_value
                    val = "" if dv is traitlets.Undefined else dv
            else:
                dv = trait.default_value
                val = trait.make_dynamic_default() if dv is traitlets.Undefined else dv
            defaults[name] = val
            tj = trait.metadata.get("to_json")
            fj = trait.metadata.get("from_json")
            if fj is not None:
                custom_from_json[name] = fj
            if tj is not None and tj is not _STOCK_WIDGET_TO_JSON and tj is not _fast_to_json:
                custom_to_json[name] = tj
                if val is None:
                    sval: Any = None
                else:
                    try:
                        sval = tj(val, None)
                    except Exception:
                        sval = None
            else:
                sval = _fast_to_json(val, None)
            encoded_default, default_strict = _encode_json_strict(sval)
            kv_json[name] = f'"{name}":{encoded_default}'
            matches_js_base = name in _JS_BASE_DEFAULTS and _values_equal(val, _JS_BASE_DEFAULTS[name])
            if name in _ALWAYS_KEEP_TRIM or (not matches_js_base and (val is not None or isinstance(trait, (traitlets.Union, traitlets.Any)))):
                trim_names.append(name)
                if not default_strict:
                    nonfinite_trim_names.append(name)

        self.defaults = defaults
        self.kv_json = kv_json
        self.custom_to_json = custom_to_json or None
        self.custom_from_json = custom_from_json or None
        self.trim_names = tuple(trim_names)
        self.nonfinite_trim_names = frozenset(nonfinite_trim_names)
        self.compact_schema_valid = not self.nonfinite_trim_names
        self.tail_cache: dict[frozenset, str] = {frozenset(): ",".join(kv_json[k] for k in self.sync_names)}
        self.trim_tail_cache: dict[frozenset, str] = {frozenset(): ",".join(kv_json[k] for k in self.trim_names)}

    @property
    def cls(self) -> Any:
        return self._cls_ref()

    def get_tail(self, passed: frozenset, trimmed: bool = True) -> str:
        cache = self.trim_tail_cache if trimmed else self.tail_cache
        hit = cache.get(passed)
        if hit is not None:
            return hit
        names = self.trim_names if trimmed else self.sync_names
        tail = ",".join(self.kv_json[k] for k in names if k not in passed)
        if len(cache) < 256:
            cache[passed] = tail
        return tail


def get_schema(cls: Any) -> FastWidgetSchema:
    schema = _SCHEMA_CACHE.get(cls)
    if schema is None:
        schema = FastWidgetSchema(cls)
        _SCHEMA_CACHE[cls] = schema
    return schema


def _env_prefix(kernel: Any) -> str:
    now = int(time.time())
    if getattr(kernel, "_solara_env_sec", -1) == now:
        return kernel._solara_env_prefix
    date_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    sid = getattr(kernel.session, "session", "solara") if kernel.session else "solara"
    user = getattr(kernel.session, "username", "solara") if kernel.session else "solara"
    pref = f'"username":{json.dumps(user)},"session":{json.dumps(sid)},"date":"{date_iso}","version":"5.3"'
    kernel._solara_env_sec = now
    kernel._solara_env_prefix = pref
    return pref


def _serialize_prop_value(schema: FastWidgetSchema, name: str, value: Any, widget: Any) -> Any:
    if schema.custom_to_json and name in schema.custom_to_json:
        return schema.custom_to_json[name](value, widget)
    return _fast_to_json(value, None)


def _encode_json_strict(value: Any) -> tuple[str, bool]:
    try:
        return _STRICT_JSON_ENCODE(value), True
    except ValueError:
        return _JSON_ENCODE(value), False


def _encode_val_with_strict(schema: FastWidgetSchema, name: str, value: Any, widget: Any) -> tuple[str, bool]:
    if name in schema.large_str_props and type(value) is str:
        return _escape_str_cached(value), True
    if schema.custom_to_json and name in schema.custom_to_json:
        value = schema.custom_to_json[name](value, widget)
    else:
        tv = type(value)
        if tv is DictWidget:
            return f'"IPY_MODEL_{value._model_id}"', True
        if tv is str:
            return _JSON_ENCODE(value), True
        if tv is bool:
            return ("true" if value else "false"), True
        if tv is int:
            return str(value), True
        if tv is float:
            return _JSON_ENCODE(value), math.isfinite(value)
        if value is None:
            return "null", True
        value = _fast_to_json(value, None)
    return _encode_json_strict(value)


def _encode_val(schema: FastWidgetSchema, name: str, value: Any, widget: Any) -> str:
    return _encode_val_with_strict(schema, name, value, widget)[0]


class _BatchState:
    __slots__ = ("cond", "depth", "ops", "pending_schemas", "sent_schemas", "active_ws_ref", "outbox", "outbox_seq", "drained_seq", "draining")

    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.depth = 0
        self.ops: list[str] = []
        self.pending_schemas: list[str] = []
        self.sent_schemas: set[str] = set()
        self.active_ws_ref: weakref.ref | None = None
        self.outbox: collections.deque[tuple[Any, Any, Any, int]] = collections.deque()
        self.outbox_seq = 0
        self.drained_seq = 0
        self.draining = False


def _in_running_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def _get_batch_state(kernel: Any) -> _BatchState:
    state = getattr(kernel, "_solara_batch_state", None)
    if state is not None:
        return state
    with _SEQ_LOCK:
        state = getattr(kernel, "_solara_batch_state", None)
        if state is None:
            state = _BatchState()
            kernel._solara_batch_state = state
        return state


def _batching_enabled() -> bool:
    return _settings.server.widget_backend == "fast" and _settings.server.widget_batch


def _can_use_compact_batch(kernel: Any) -> bool:
    session = getattr(kernel, "session", None)
    return session is not None and len(session.websockets) == 1


def _bind_single_ws_locked(kernel: Any, state: _BatchState, ws: Any) -> bool:
    """Track the active single websocket; enqueue flush and reset schemas on reconnect."""
    prev = state.active_ws_ref() if state.active_ws_ref is not None else None
    if prev is ws:
        return True
    _enqueue_flush_locked(kernel, state)
    state.sent_schemas.clear()
    state.pending_schemas.clear()
    try:
        state.active_ws_ref = weakref.ref(ws)
    except TypeError:
        state.active_ws_ref = None
        return False
    return True


def _build_batch_frame(kernel: Any, ops: list[str], schemas: list[str]) -> str:
    mid = _next_msg_id("sb")
    sp = (',"schemas":{' + ",".join(schemas) + "}") if schemas else ""
    return (
        f'{{"header":{{"msg_id":"{mid}","msg_type":"solara_batch",{_env_prefix(kernel)}}},'
        f'"msg_id":"{mid}","msg_type":"solara_batch","parent_header":{{}},'
        f'"metadata":{{}},"channel":"iopub","content":{{"ops":[{",".join(ops)}]{sp}}}}}'
    )


def _enqueue_outbox_locked(state: _BatchState, target_ws: Any, evict_ws: Any, payload: str | bytes) -> int:
    state.outbox_seq += 1
    seq = state.outbox_seq
    state.outbox.append((target_ws, evict_ws, payload, seq))
    return seq


def _enqueue_flush_locked(kernel: Any, state: _BatchState) -> int:
    """Move queued compact ops onto ``state.outbox`` targeted exclusively at ``active_ws``."""
    if not state.ops:
        return 0
    ops = state.ops
    schemas = state.pending_schemas
    state.ops = []
    state.pending_schemas = []
    session = getattr(kernel, "session", None)
    if session is None or not session.websockets:
        return 0
    active_ws = state.active_ws_ref() if state.active_ws_ref is not None else None
    if active_ws is None or active_ws not in session.websockets:
        return 0
    if len(ops) == 1 and not schemas and ops[0].startswith('["r",'):
        payload = ops[0][5:-1]
    else:
        payload = _build_batch_frame(kernel, ops, schemas)
    # Fixed single-socket set prevents a concurrently attaching popout from receiving
    # this socket's batch without schemas; evict from session.websockets on failure.
    return _enqueue_outbox_locked(state, {active_ws}, active_ws, payload)


def _drain_outbox(kernel: Any, state: _BatchState, wait_seq: int = 0) -> None:
    """Drain ``state.outbox`` in FIFO order without holding ``state.cond`` across I/O.

    If another thread is already draining, event-loop callers return immediately so
    they never deadlock on a worker's ``portal.call``, while worker threads wait until
    their own ``wait_seq`` has been sent (preserving backpressure and bounding the queue).
    """
    on_event_loop = _in_running_event_loop()
    with state.cond:
        while state.draining:
            if on_event_loop or not wait_seq or state.drained_seq >= wait_seq:
                return
            state.cond.wait()
        if not state.outbox or (wait_seq and state.drained_seq >= wait_seq):
            return
        state.draining = True
    try:
        while True:
            with state.cond:
                if not state.outbox:
                    state.draining = False
                    state.cond.notify_all()
                    return
                target_ws, evict_ws, payload, seq = state.outbox.popleft()
            _skernel.send_websockets(target_ws, payload)
            if evict_ws is not None and not target_ws:
                session = getattr(kernel, "session", None)
                if session is not None:
                    session.websockets.discard(evict_ws)
            with state.cond:
                state.drained_seq = seq
                state.cond.notify_all()
    except BaseException:
        with state.cond:
            state.draining = False
            state.cond.notify_all()
        raise


def _send_framed(
    kernel: Any,
    make_compact: Callable[[], str],
    make_standard: Callable[[], str],
    *,
    schema_entry: tuple[str, str] | None = None,
) -> None:
    """Atomically snapshot attached sockets, queue compact op during render, or send standard."""
    session = getattr(kernel, "session", None)
    if session is None or not session.websockets:
        return
    state = getattr(kernel, "_solara_batch_state", None)
    if state is None and not _settings.server.widget_batch:
        _skernel.send_websockets(session.websockets, make_standard())
        return
    if state is None:
        state = _get_batch_state(kernel)
    with state.cond:
        websockets = tuple(session.websockets)
        if not websockets:
            return
        if state.depth > 0 and _batching_enabled() and len(websockets) == 1 and _bind_single_ws_locked(kernel, state, websockets[0]):
            op = make_compact()
            if schema_entry is not None:
                cls_id, schema_json = schema_entry
                if cls_id not in state.sent_schemas:
                    state.sent_schemas.add(cls_id)
                    state.pending_schemas.append(f'"{cls_id}":{{{schema_json}}}')
            state.ops.append(op)
            return
        # Outside a render pass or with multiple websockets attached: flush prior
        # compact batch to the original socket first so wire order is never inverted.
        _enqueue_flush_locked(kernel, state)
        seq = _enqueue_outbox_locked(state, session.websockets, None, make_standard())
    _drain_outbox(kernel, state, seq)


def _send_ws_op(kernel: Any, payload: str, *, batchable: bool = True) -> None:
    """Queue a raw Jupyter iopub JSON message in the active batch, or send directly."""
    session = getattr(kernel, "session", None)
    if session is None or not session.websockets:
        return
    state = getattr(kernel, "_solara_batch_state", None)
    if state is None and not _settings.server.widget_batch:
        _skernel.send_websockets(session.websockets, payload)
        return
    if state is None:
        state = _get_batch_state(kernel)
    with state.cond:
        websockets = tuple(session.websockets)
        if not websockets:
            return
        if batchable and state.depth > 0 and _batching_enabled() and len(websockets) == 1 and _bind_single_ws_locked(kernel, state, websockets[0]):
            state.ops.append('["r",' + payload + "]")
            return
        _enqueue_flush_locked(kernel, state)
        seq = _enqueue_outbox_locked(state, session.websockets, None, payload)
    _drain_outbox(kernel, state, seq)


def _invoke_event_callback(cb: Callable, widget: DictWidget, event: str, data: Any, buffers: Any) -> None:
    if buffers:
        try:
            n_params = len(inspect.signature(cb).parameters)
        except (TypeError, ValueError):
            n_params = 3
        if n_params >= 4:
            cb(widget, event, data, buffers)
            return
    cb(widget, event, data)


class DictWidget:
    """Lightweight ``__slots__`` proxy for eligible ``ipyvue`` widgets."""

    __slots__ = (
        "_schema",
        "_model_id",
        "_state",
        "_kernel",
        "_ctx_ref",
        "_rc",
        "_observers",
        "_events_map",
        "_hold_sync",
        "_pending",
        "_closed",
        "_react_meta",
        "_on_close",
        "__weakref__",
    )
    _schema: FastWidgetSchema
    _model_id: str
    _state: dict[str, Any]
    _kernel: Any
    _ctx_ref: Any
    _rc: Any
    _observers: dict[Any, list[Callable]] | None
    _events_map: dict[str, list[Callable]] | None
    _hold_sync: int
    _pending: set[str] | None
    _closed: bool
    _react_meta: dict[str, Any] | None
    _on_close: Callable[[], None] | None
    target_name = "jupyter.widget"
    target_module = None
    _cross_validation_lock = False
    cross_validation_lock = contextlib.nullcontext()
    _trait_validators: tuple[Any, ...] = ()

    def __init__(self, schema: FastWidgetSchema, model_id: str, state: dict[str, Any], kernel: Any, ctx: Any = None, rc: Any = None) -> None:
        object.__setattr__(self, "_schema", schema)
        object.__setattr__(self, "_model_id", model_id)
        object.__setattr__(self, "_state", state)
        object.__setattr__(self, "_kernel", kernel)
        object.__setattr__(self, "_ctx_ref", weakref.ref(ctx) if ctx is not None else None)
        object.__setattr__(self, "_rc", rc)
        object.__setattr__(self, "_observers", None)
        object.__setattr__(self, "_events_map", None)
        object.__setattr__(self, "_hold_sync", 0)
        object.__setattr__(self, "_pending", None)
        object.__setattr__(self, "_closed", False)
        object.__setattr__(self, "_react_meta", None)
        object.__setattr__(self, "_on_close", None)

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def comm_id(self) -> str:
        return self._model_id

    @property
    def comm(self) -> DictWidget | None:
        return None if self._closed else self

    @property
    def kernel(self) -> Any:
        return self._kernel

    @property
    def class_list(self) -> Any:
        return _vw_mod.ClassList(self)

    def has_trait(self, name: str) -> bool:
        return name in self._schema.all_names

    def class_trait_names(self) -> list[str]:
        return list(self._schema.all_names)

    def get_state(self, key: str | None = None, drop_defaults: bool = False) -> dict[str, Any]:
        sc = self._schema
        st = self._state
        keys: Iterable[str] = (key,) if key is not None else sc.sync_names
        out: dict[str, Any] = {}
        for name in keys:
            if name not in sc.sync_set:
                continue
            if name in st:
                val = st[name]
            elif drop_defaults:
                continue
            else:
                val = sc.defaults.get(name)
            out[name] = _serialize_prop_value(sc, name, val, self)
        return out

    def _get_embed_state(self, drop_defaults: bool = False) -> dict[str, Any]:
        sc = self._schema
        return {
            "model_name": sc.defaults.get("_model_name"),
            "model_module": sc.defaults.get("_model_module"),
            "model_module_version": sc.defaults.get("_model_module_version"),
            "state": self.get_state(drop_defaults=drop_defaults),
        }

    def send(self, content: Any, buffers: Any = None) -> None:
        """Send a custom widget comm message to the frontend (matching ``Widget.send``)."""
        k = self._kernel
        if self._closed or k is None or k.session is None or not k.session.websockets:
            return
        msg_data = {"method": "custom", "content": content}
        if buffers:
            k.session.send(k.iopub_socket, "comm_msg", content={"comm_id": self._model_id, "data": msg_data}, buffers=buffers)
            return
        encoded_data, data_strict = _encode_json_strict(msg_data)
        mid = _next_msg_id()
        wire = (
            f'{{"header":{{"msg_id":"{mid}","msg_type":"comm_msg",{_env_prefix(k)}}},'
            f'"msg_id":"{mid}","msg_type":"comm_msg","parent_header":{{}},'
            f'"content":{{"data":{encoded_data},"comm_id":"{self._model_id}"}},'
            f'"metadata":{{}},"channel":"iopub"}}'
        )
        _send_ws_op(k, wire, batchable=data_strict)

    def __getattr__(self, name: str) -> Any:
        st = self._state
        if name in st:
            return st[name]
        sc = self._schema
        if name in sc.defaults:
            v = sc.defaults[name]
            if type(v) in (list, dict, set):
                v = v.copy()
                st[name] = v
            return v
        if sc.is_vue_template and name.startswith("vue_"):
            fn = sc.vue_methods.get(name[4:])
            if fn is not None:
                return types.MethodType(fn, self)
        attr = getattr(sc.cls, name, _MISSING)
        if attr is not _MISSING and not isinstance(attr, traitlets.TraitType):
            return attr.__get__(self, sc.cls) if hasattr(attr, "__get__") else attr
        raise AttributeError(name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in DictWidget.__slots__:
            object.__setattr__(self, name, value)
            return
        sc = self._schema
        st = self._state
        old = st.get(name, sc.defaults.get(name, _MISSING))
        st[name] = value
        if _values_equal(old, value):
            return
        if self._observers and not _rcore.are_events_supressed():
            chg = {"name": name, "old": old, "new": value, "owner": self, "type": "change"}
            for handler in list(self._observers.get(name, ())) + list(self._observers.get(traitlets.All, ())):
                handler(chg)
        if name not in sc.sync_set:
            return
        if not self._closed:
            if self._hold_sync > 0:
                if self._pending is None:
                    self._pending = set()
                self._pending.add(name)
            else:
                _emit_update(self, (name,))

    @contextlib.contextmanager
    def hold_sync(self):
        self._hold_sync += 1
        try:
            yield
        finally:
            self._hold_sync -= 1
            if self._hold_sync == 0 and self._pending:
                keys = self._pending
                self._pending = None
                _emit_update(self, keys)

    @contextlib.contextmanager
    def hold_trait_notifications(self):
        rc = self._rc
        if rc is not None:
            with rc, self.hold_sync():
                yield
        else:
            with self.hold_sync():
                yield

    def observe(self, handler: Callable, names: Any = traitlets.All, type: str = "change") -> None:
        if self._observers is None:
            self._observers = {}
        keys: list[Any] = [traitlets.All] if names in (None, traitlets.All) else ([names] if isinstance(names, str) else list(names))
        for k in keys:
            self._observers.setdefault(k, []).append(handler)

    def unobserve(self, handler: Callable, names: Any = traitlets.All, type: str = "change") -> None:
        if not self._observers:
            return
        keys: list[Any] = [traitlets.All] if names in (None, traitlets.All) else ([names] if isinstance(names, str) else list(names))
        for k in keys:
            hs = self._observers.get(k)
            if hs and handler in hs:
                hs.remove(handler)

    def on_event(self, event_and_modifiers: str, callback: Callable, remove: bool = False) -> None:
        if self._events_map is None:
            self._events_map = {}
        base_event = event_and_modifiers.split(".")[0]
        cur_events = list(self._state.get("_events") or ())
        if remove:
            cbs = self._events_map.get(event_and_modifiers)
            if cbs and callback in cbs:
                cbs.remove(callback)
                if not cbs:
                    del self._events_map[event_and_modifiers]
                    if event_and_modifiers in cur_events:
                        self._events = [e for e in cur_events if e != event_and_modifiers]
        else:
            # Match ipyvue.Events.on_event: replacing the base event drops older modifier variants.
            stale = [k for k in self._events_map if k.split(".")[0] == base_event and k != event_and_modifiers]
            for k in stale:
                del self._events_map[k]
            cbs = self._events_map.setdefault(event_and_modifiers, [])
            if callback not in cbs:
                cbs.append(callback)
            new_events = [e for e in cur_events if e not in stale]
            if event_and_modifiers not in new_events:
                new_events.append(event_and_modifiers)
            if new_events != cur_events:
                self._events = new_events

    def fire_event(self, event: str, data: Any = None) -> None:
        """Programmatically dispatch a registered ipyvue event (used by Python-side tests)."""
        if not self._events_map:
            return
        base_event = event.split(".")[0]
        for key, cbs in list(self._events_map.items()):
            if key == event or key.split(".")[0] == base_event:
                for cb in list(cbs):
                    cb(self, event, data)

    def click(self) -> None:
        self.fire_event("click", None)

    def handle_msg(self, msg: dict[str, Any]) -> None:
        data = msg.get("content", {}).get("data", {})
        buffers = msg.get("buffers") or []
        method = data.get("method")
        rc = self._rc
        cm = rc if rc is not None else contextlib.nullcontext()
        if method == "update":
            state_update = data.get("state", {})
            if not state_update:
                return
            sc = self._schema
            from_json_map = sc.custom_from_json
            changed_keys: list[str] = []
            with cm, self.hold_sync():
                for k, raw_v in state_update.items():
                    if k not in sc.sync_set:
                        continue
                    v = from_json_map[k](raw_v, self) if (from_json_map and k in from_json_map) else raw_v
                    cls = sc.cls
                    trait = getattr(cls, k, None) if cls is not None else None
                    if isinstance(trait, traitlets.TraitType):
                        try:
                            v = trait._validate(self, v)
                        except (traitlets.TraitError, TypeError, ValueError):
                            logger.warning("Ignoring invalid frontend value for %s.%s", cls.__name__, k)
                            continue
                    old = self._state.get(k, sc.defaults.get(k, _MISSING))
                    if _values_equal(old, v):
                        continue
                    self._state[k] = v
                    changed_keys.append(k)
                    if self._observers and not _rcore.are_events_supressed():
                        chg = {"name": k, "old": old, "new": v, "owner": self, "type": "change"}
                        for handler in list(self._observers.get(k, ())) + list(self._observers.get(traitlets.All, ())):
                            handler(chg)
            # When multiple clients (e.g. a popout window) share this kernel, broadcast frontend changes.
            k_obj = self._kernel
            if changed_keys and k_obj is not None and k_obj.session is not None and len(k_obj.session.websockets) > 1:
                _emit_update(self, changed_keys)
        elif method == "request_state":
            _emit_full_state(self)
        elif method == "custom":
            c = data.get("content", {})
            ev = c.get("event")
            if ev is not None:
                with cm:
                    if self._events_map:
                        base_ev = ev.split(".")[0] if isinstance(ev, str) else ev
                        matched = self._events_map.get(ev)
                        if matched is None and isinstance(ev, str):
                            for key, cbs in list(self._events_map.items()):
                                if key.split(".")[0] == base_ev:
                                    matched = cbs
                                    break
                        if matched:
                            for cb in list(matched):
                                _invoke_event_callback(cb, self, ev, c.get("data"), buffers)
                            return
                    if self._schema.is_vue_template and ev in self._schema.vue_methods:
                        fn = self._schema.vue_methods[ev]
                        if buffers:
                            fn(self, c.get("data", {}), buffers)
                        else:
                            fn(self, c.get("data", {}))

    def handle_close(self, msg: Any = None) -> None:
        self.close(send_wire=False)

    def close(self, send_wire: bool = True) -> None:
        if self._closed:
            return
        self._closed = True
        on_close = self._on_close
        self._on_close = None
        try:
            ctx = self._ctx_ref() if self._ctx_ref is not None else _get_current_context_safe()
            if ctx is not None:
                ctx.widgets.pop(self._model_id, None)
            k = self._kernel
            if k is not None and k.comm_manager is not None:
                k.comm_manager.comms.pop(self._model_id, None)
            if send_wire and k is not None and k.session is not None and k.session.websockets:
                _emit_close(k, self._model_id)
            self._state.clear()
            self._observers = None
            self._events_map = None
            self._kernel = None
            self._ctx_ref = None
            self._rc = None
        finally:
            if on_close is not None:
                on_close()


def _emit_full_state(w: DictWidget) -> None:
    k = w._kernel
    if k is None or k.session is None or not k.session.websockets:
        return
    state = w.get_state(drop_defaults=False)
    encoded_state, state_strict = _encode_json_strict(state)
    mid = _next_msg_id()
    msg = (
        f'{{"header":{{"msg_id":"{mid}","msg_type":"comm_msg",{_env_prefix(k)}}},'
        f'"msg_id":"{mid}","msg_type":"comm_msg","parent_header":{{}},'
        f'"content":{{"data":{{"method":"update","state":{encoded_state},"buffer_paths":[]}},"comm_id":"{w._model_id}"}},'
        f'"metadata":{{}},"channel":"iopub"}}'
    )
    _send_ws_op(k, msg, batchable=state_strict)


def _emit_update(w: DictWidget, keys: Iterable[str]) -> None:
    k = w._kernel
    if k is None or k.session is None or not k.session.websockets:
        return
    sc = w._schema
    is_strict_json = True
    parts: list[str] = []
    for n in keys:
        if n in sc.sync_set:
            encoded, val_strict = _encode_val_with_strict(sc, n, w._state.get(n, sc.defaults.get(n)), w)
            if not val_strict:
                is_strict_json = False
            parts.append(f'"{n}":{encoded}')
    if not parts:
        return
    body = ",".join(parts)

    def _make_standard() -> str:
        mid = _next_msg_id()
        return (
            f'{{"header":{{"msg_id":"{mid}","msg_type":"comm_msg",{_env_prefix(k)}}},'
            f'"msg_id":"{mid}","msg_type":"comm_msg","parent_header":{{}},'
            f'"content":{{"data":{{"method":"update","state":{{{body}}},"buffer_paths":[]}},"comm_id":"{w._model_id}"}},'
            f'"metadata":{{}},"channel":"iopub"}}'
        )

    if is_strict_json:
        _send_framed(k, lambda: f'["u","{w._model_id}",{{{body}}}]', _make_standard)
    else:
        _send_ws_op(k, _make_standard(), batchable=False)


def _emit_close(k: Any, cid: str) -> None:
    def _make_standard() -> str:
        mid = _next_msg_id()
        return (
            f'{{"header":{{"msg_id":"{mid}","msg_type":"comm_close",{_env_prefix(k)}}},'
            f'"msg_id":"{mid}","msg_type":"comm_close","parent_header":{{}},'
            f'"content":{{"data":{{}},"comm_id":"{cid}"}},"metadata":{{}},"channel":"iopub"}}'
        )

    _send_framed(k, lambda: f'["c","{cid}"]', _make_standard)


def _get_current_context_safe() -> Any | None:
    if hasattr(_kc, "_get_current_context_or_none"):
        return _kc._get_current_context_or_none()
    try:
        return _kc.get_current_context()
    except RuntimeError:
        return None


def create_dict_widget(cls: Any, kwargs: dict[str, Any], rc: Any = None) -> DictWidget | None:
    ctx = _get_current_context_safe()
    if ctx is None:
        return None
    kernel = ctx.kernel
    if kernel is None:
        return None
    sc = get_schema(cls)
    state = dict(kwargs)
    on_close: Callable[[], None] | None = None
    if sc.has_fast_prepare:
        on_close = cls._fast_widget_prepare(state)
    cid: str | None = None
    try:
        if sc.is_vue_template and sc.template_abs_path and "template" not in state:
            tw = ctx.templates.get(sc.template_abs_path)
            if tw is None:
                if _settings.main.mode != "production":
                    # In development mode, delegate to patched get_template so reload.watch_file registers.
                    tw = _tpl_mod.get_template(sc.template_abs_path)
                else:
                    if sc._tpl_content is None:
                        with open(sc.template_abs_path, encoding="utf-8") as f:
                            sc._tpl_content = f.read()
                    tpl_kwargs = _vue_templates.template_kwargs(sc._tpl_content, source_path=sc.template_abs_path)
                    if "source_url" in _tpl_mod.Template.class_traits():
                        tpl_kwargs["source_url"] = os.path.basename(sc.template_abs_path)
                    tw = create_dict_widget(_tpl_mod.Template, tpl_kwargs, rc=rc)
                    if tw is not None:
                        ctx.templates[sc.template_abs_path] = tw
            if tw is not None:
                state["template"] = tw

        cid = _next_widget_id()
        w = DictWidget(sc, cid, state, kernel, ctx=ctx, rc=rc)
        ctx.widgets[cid] = w
        if kernel.comm_manager is not None:
            kernel.comm_manager.comms[cid] = w
        if kernel.session is not None and kernel.session.websockets:
            passed = frozenset(k for k in state if k in sc.sync_set)
            is_strict_json = True
            parts: list[str] = []
            for k in passed:
                encoded, val_strict = _encode_val_with_strict(sc, k, state[k], w)
                if not val_strict:
                    is_strict_json = False
                parts.append(f'"{k}":{encoded}')
            joined_parts = ",".join(parts)

            def _make_standard() -> str:
                tail = sc.get_tail(passed, trimmed=True)
                body = (joined_parts + "," + tail) if (joined_parts and tail) else (joined_parts or tail)
                mid = _next_msg_id()
                return (
                    f'{{"header":{{"msg_id":"{mid}","msg_type":"comm_open",{_env_prefix(kernel)}}},'
                    f'"msg_id":"{mid}","msg_type":"comm_open","parent_header":{{}},'
                    f'"content":{{"data":{{"state":{{{body}}},"buffer_paths":[]}},'
                    f'"comm_id":"{cid}","target_name":"jupyter.widget","target_module":null}},'
                    f'"metadata":{{"version":"2.1.0"}},"channel":"iopub"}}'
                )

            if sc.compact_schema_valid and is_strict_json:
                _send_framed(
                    kernel,
                    lambda: f'["o","{cid}","{sc.cls_id}",{{{joined_parts}}}]',
                    _make_standard,
                    schema_entry=(sc.cls_id, sc.trim_tail_cache[frozenset()]),
                )
            else:
                tail_is_strict = sc.nonfinite_trim_names.issubset(passed)
                _send_ws_op(kernel, _make_standard(), batchable=is_strict_json and tail_is_strict)
        w._on_close = on_close
        on_close = None
    except Exception:
        if cid is not None:
            ctx.widgets.pop(cid, None)
            if kernel.comm_manager is not None:
                kernel.comm_manager.comms.pop(cid, None)
        if on_close is not None:
            on_close()
        raise
    return w


class FastWidgetAdapter:
    """``reacton.core.WidgetAdapter`` implementation backed by ``DictWidget`` and ``solara_batch``."""

    def create_widget(self, el: Any, kwargs: dict[str, Any]) -> tuple[Any, set[str]] | None:
        if _settings.server.widget_backend != "fast":
            return None
        cls = el.component.widget
        if not is_eligible(cls):
            return None
        # Fall back to stock widget if dynamic `components` or binary values are passed in kwargs.
        if kwargs.get("components"):
            return None
        for val in kwargs.values():
            if isinstance(val, (bytes, bytearray, memoryview)):
                return None
        sc = get_schema(cls)
        normal_kwargs: dict[str, Any] = {}
        listeners: dict[str, Any] = {}
        all_names = sc.all_names
        for name, value in kwargs.items():
            if name.startswith("on_") and name not in all_names:
                listeners[name] = value
            else:
                normal_kwargs[name] = value
        rc = _rcore.get_render_context(required=True)
        w = create_dict_widget(cls, normal_kwargs, rc=rc)
        if w is None:
            return None
        if el._meta:
            w._react_meta = dict(el._meta)
        for name, callback in listeners.items():
            if callback is not None:
                el._add_widget_event_listener(w, name, callback)
        return w, set()

    def owns_widget(self, widget: Any) -> bool:
        return type(widget) is DictWidget

    def update_widget(self, el: Any, widget: Any, el_prev: Any, kwargs: dict[str, Any]) -> None:
        sc = widget._schema
        all_names = sc.all_names
        with widget.hold_sync(), _rcore.suppress_events():
            for name, value in kwargs.items():
                if name.startswith("on_") and name not in all_names:
                    el._update_widget_event_listener(widget, name, value, el_prev.kwargs.get(name))
                else:
                    setattr(widget, name, value)
            dropped = set(el_prev.kwargs) - set(el.kwargs)
            if dropped:
                traits = sc.cls.class_traits()
                for name in dropped:
                    if name.startswith("on_") and name not in all_names:
                        el._remove_widget_event_listener(widget, name, el_prev.kwargs[name])
                    elif name in traits:
                        setattr(widget, name, traits[name].default())

    def cleanup_callbacks(self, el: Any, widget: Any) -> None:
        all_names = widget._schema.all_names
        for name, value in el.kwargs.items():
            if name.startswith("on_") and name not in all_names and value is not None:
                el._remove_widget_event_listener(widget, name, value)

    def close_widget(self, el: Any, widget: Any) -> None:
        widget.close()

    @contextlib.contextmanager
    def render_scope(self, rc: Any):
        if not _batching_enabled():
            yield
            return
        ctx = _get_current_context_safe()
        kernel = ctx.kernel if ctx is not None else None
        if kernel is None or not _can_use_compact_batch(kernel):
            yield
            return
        state = _get_batch_state(kernel)
        with state.cond:
            state.depth += 1
        try:
            yield
        finally:
            with state.cond:
                state.depth -= 1
                flush_seq = _enqueue_flush_locked(kernel, state) if state.depth == 0 else 0
            if flush_seq:
                _drain_outbox(kernel, state, flush_seq)


_adapter = FastWidgetAdapter()


def install() -> None:
    """Install ``DictWidget`` serialization/validation shims, batch hook, and Reacton adapter."""
    global _INSTALLED
    if _INSTALLED:
        return
    _INSTALLED = True

    _iw.widget_serialization["to_json"] = _fast_to_json
    _iw._widget_to_json = _fast_to_json
    for container_cls in (ipywidgets.Box, _vw_mod.VueWidget, _vtw_mod.VueTemplate):
        for trait_name in ("children", "v_slots", "_component_instances", "layout", "template"):
            trait = container_cls.class_traits().get(trait_name)
            if trait is not None and trait.metadata.get("to_json") is _STOCK_WIDGET_TO_JSON:
                trait.metadata["to_json"] = _fast_to_json

    orig_iv = traitlets.Instance.validate

    def _fast_instance_validate(self, obj, value):
        if type(value) is DictWidget and isinstance(self.klass, type) and issubclass(value._schema.cls, self.klass):
            return value
        return orig_iv(self, obj, value)

    traitlets.Instance.validate = _fast_instance_validate  # type: ignore[method-assign]

    orig_send = _skernel.SessionWebsocket.send

    def _batched_send(self, stream, msg_or_type, content=None, parent=None, ident=None, buffers=None, track=False, header=None, metadata=None):
        kernel = getattr(self, "parent", None)
        state = getattr(kernel, "_solara_batch_state", None) if kernel is not None else None
        if kernel is not None and state is not None and stream is not None:
            # Fast check: when idle outside a render pass, skip serialization and locking entirely.
            with state.cond:
                intercept = state.depth > 0 or bool(state.ops) or bool(state.outbox) or state.draining
            if intercept:
                # Serialize into immutable wire data before enqueueing so caller mutations
                # to content dicts or bytearray buffers after send() returns cannot corrupt the frame.
                try:
                    msg = (
                        msg_or_type
                        if isinstance(msg_or_type, dict)
                        else self.msg(msg_or_type, content=content, parent=parent, header=header, metadata=metadata)
                    )
                    _skernel._fix_msg(msg)
                    msg["channel"] = stream.channel
                    wire_strict = True
                    if buffers:
                        msg["buffers"] = [memoryview(k).cast("b") for k in buffers]
                        wire: str | bytes = _skernel.serialize_binary_message(msg)
                    else:
                        try:
                            wire = _STOCK_STRICT_JSON_ENCODE(msg)
                        except TypeError:
                            wire = _skernel.json_dumps(msg)
                        except ValueError:
                            wire_strict = False
                            wire = _skernel.json_dumps(msg)
                except Exception:
                    # Flush any pending compact ops first, then let stock send log / pdb.
                    with state.cond:
                        flush_seq = _enqueue_flush_locked(kernel, state)
                    if flush_seq:
                        _drain_outbox(kernel, state, flush_seq)
                    return orig_send(
                        self,
                        stream,
                        msg_or_type,
                        content=content,
                        parent=parent,
                        ident=ident,
                        buffers=buffers,
                        track=track,
                        header=header,
                        metadata=metadata,
                    )

                with state.cond:
                    session = getattr(kernel, "session", None)
                    websockets = tuple(session.websockets) if session is not None else ()
                    if (
                        state.depth > 0
                        and _batching_enabled()
                        and not buffers
                        and wire_strict
                        and stream.channel == "iopub"
                        and isinstance(wire, str)
                        and len(websockets) == 1
                        and _bind_single_ws_locked(kernel, state, websockets[0])
                    ):
                        state.ops.append('["r",' + wire + "]")
                        return None
                    flush_seq = _enqueue_flush_locked(kernel, state)
                    wait_seq = _enqueue_outbox_locked(state, self.websockets, None, wire) if self.websockets else flush_seq
                if wait_seq:
                    _drain_outbox(kernel, state, wait_seq)
                return None
        return orig_send(self, stream, msg_or_type, content=content, parent=parent, ident=ident, buffers=buffers, track=track, header=header, metadata=metadata)

    _skernel.SessionWebsocket.send = _batched_send  # type: ignore[method-assign]

    if hasattr(_rcore, "set_widget_adapter"):
        _rcore.set_widget_adapter(_adapter)
    else:
        # Compatibility shim for reacton versions prior to WidgetAdapter support.
        orig_create = _rcore.Element._create_widget
        orig_update = _rcore.Element._update_widget
        orig_cleanup = _rcore.Element._cleanup_callbacks
        orig_close = _rcore.Element._close_widget
        orig_render = _rcore._RenderContext.render

        def _shim_create(self, kwargs):
            res = _adapter.create_widget(self, kwargs)
            if res is not None:
                return res
            return orig_create(self, kwargs)

        def _shim_update(self, widget, el_prev, kwargs):
            if _adapter.owns_widget(widget):
                _adapter.update_widget(self, widget, el_prev, kwargs)
                return
            orig_update(self, widget, el_prev, kwargs)

        def _shim_cleanup(self, widget):
            if _adapter.owns_widget(widget):
                _adapter.cleanup_callbacks(self, widget)
                return
            orig_cleanup(self, widget)

        def _shim_close(self, widget):
            if _adapter.owns_widget(widget):
                _adapter.close_widget(self, widget)
                return
            orig_close(self, widget)

        def _shim_render(self, element=None, container=None):
            with _adapter.render_scope(self):
                return orig_render(self, element=element, container=container)

        _rcore.Element._create_widget = _shim_create  # type: ignore[method-assign]
        _rcore.Element._update_widget = _shim_update  # type: ignore[method-assign]
        _rcore.Element._cleanup_callbacks = _shim_cleanup  # type: ignore[method-assign]
        _rcore.Element._close_widget = _shim_close  # type: ignore[method-assign]
        _rcore._RenderContext.render = _shim_render  # type: ignore[method-assign]
