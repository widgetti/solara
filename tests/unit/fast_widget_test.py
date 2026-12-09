"""Unit tests for opt-in DictWidget proxies (SOLARA_SERVER_WIDGET_BACKEND=fast)."""

import asyncio
import gc
import json
import threading
import weakref
from datetime import datetime, timezone
from typing import Any, List

import ipyvue
import ipyvuetify as v
import ipywidgets as widgets
import pytest
import reacton.ipyvue
import traitlets

import solara
import solara.components.style as style_mod
from solara.server import fast_widget, kernel, kernel_context, settings


class _FakeWebSocket:
    def __init__(self) -> None:
        self.sent: List[Any] = []

    def send(self, data: Any) -> None:
        self.sent.append(data)

    def close(self) -> None:
        pass


def _make_context(ws: _FakeWebSocket) -> kernel_context.VirtualKernelContext:
    k = kernel.Kernel()
    k.session.websockets.add(ws)  # type: ignore[arg-type]
    ctx = kernel_context.VirtualKernelContext(id=f"fw-{id(k)}", kernel=k, session_id=f"sess-{id(k)}")
    return ctx


def test_is_eligible():
    from solara.components.file_download import FileDownloadWidget

    assert fast_widget.is_eligible(v.Btn)
    assert fast_widget.is_eligible(v.Html)
    assert not fast_widget.is_eligible(widgets.Button)
    assert not fast_widget.is_eligible(widgets.IntSlider)
    assert not fast_widget.is_eligible(FileDownloadWidget)

    class GoodTemplate(ipyvue.VueTemplate):
        template = traitlets.Unicode("<div></div>").tag(sync=True)
        count = traitlets.Int(0).tag(sync=True)

        def vue_bump(self, data):
            self.count += 1

    assert fast_widget.is_eligible(GoodTemplate)

    class BinaryTemplate(ipyvue.VueTemplate):
        template = traitlets.Unicode("<div></div>").tag(sync=True)
        payload = traitlets.Bytes(b"abc").tag(sync=True)

    assert not fast_widget.is_eligible(BinaryTemplate)

    class NestedBinaryTemplate(ipyvue.VueTemplate):
        template = traitlets.Unicode("<div></div>").tag(sync=True)
        chunks = traitlets.List(traitlets.Bytes(), default_value=[b"abc"]).tag(sync=True)

    assert not fast_widget.is_eligible(NestedBinaryTemplate)

    class DynamicComponentsTemplate(ipyvue.VueTemplate):
        template = traitlets.Unicode("<div></div>").tag(sync=True)
        components = traitlets.Dict({"btn": widgets.Button}).tag(sync=True)

    assert not fast_widget.is_eligible(DynamicComponentsTemplate)

    class CustomInit(v.Btn):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)

    assert not fast_widget.is_eligible(CustomInit)

    class CustomClose(v.Btn):
        def close(self):
            super().close()

    assert not fast_widget.is_eligible(CustomClose)

    class WithObserver(v.Btn):
        @traitlets.observe("children")
        def _on_children(self, change):
            pass

    assert not fast_widget.is_eligible(WithObserver)


def test_dict_widget_lifecycle_events_state_and_gc(monkeypatch):
    monkeypatch.setattr(settings.server, "widget_backend", "fast")
    fast_widget.install()

    class CounterTemplate(ipyvue.VueTemplate):
        template = traitlets.Unicode("<div></div>").tag(sync=True)
        count = traitlets.Int(0).tag(sync=True)
        items: Any = traitlets.List([]).tag(sync=True)
        css = traitlets.Unicode(".x { color: red; }").tag(sync=True)
        internal_flag = traitlets.Bool(False)

        def vue_increment(self, data):
            self.count = self.count + int(data.get("by", 1))
            self.send({"ack": self.count})

        def secret_helper(self, data):
            raise AssertionError("non-vue_ method must never be callable via custom event")

    ws = _FakeWebSocket()
    ctx = _make_context(ws)
    try:
        with ctx:
            w = fast_widget.create_dict_widget(CounterTemplate, {"count": 1})
            assert w is not None
            assert w.model_id in ctx.widgets
            comms: Any = getattr(ctx.kernel.comm_manager, "comms")
            assert w.model_id in comms
            assert w.count == 1
            assert w.internal_flag is False
            # Mutable defaults materialize once per instance
            w.items.append("a")
            assert w.items == ["a"]
            assert len(ws.sent) == 1
            open_msg = json.loads(ws.sent[0])
            assert open_msg["msg_type"] == "comm_open"
            assert open_msg["content"]["data"]["state"]["count"] == 1
            assert open_msg["content"]["data"]["state"]["css"] == ".x { color: red; }"
            assert "increment" in open_msg["content"]["data"]["state"]["events"]

            # Reconnect state export and per-comm request_state reply
            full_state = w.get_state(drop_defaults=False)
            assert full_state["count"] == 1
            assert full_state["items"] == ["a"]
            embed = w._get_embed_state()
            assert embed["model_name"] == w._model_name
            assert embed["state"]["count"] == 1
            ws.sent.clear()
            w.handle_msg({"content": {"data": {"method": "request_state"}}})
            assert len(ws.sent) == 1
            assert json.loads(ws.sent[0])["content"]["data"]["state"]["count"] == 1

            # Setting an equal (non-identical) value does not re-send or notify
            seen_changes: List[Any] = []
            w.observe(lambda chg: seen_changes.append((chg["name"], chg["old"], chg["new"])), "count")
            ws.sent.clear()
            w.items = ["a"]
            assert ws.sent == []

            # Frontend update validates sync_set and trait types, fires observers without echo
            w.handle_msg({"content": {"data": {"method": "update", "state": {"count": 5, "internal_flag": True}}}})
            assert w.count == 5
            assert w.internal_flag is False  # non-sync trait rejected from frontend update
            assert seen_changes == [("count", 1, 5)]
            assert ws.sent == []
            w.handle_msg({"content": {"data": {"method": "update", "state": {"count": "not-an-int"}}}})
            assert w.count == 5

            # vue_* custom event dispatches and self.send() works; non-vue_ method is ignored
            w.handle_msg({"content": {"data": {"method": "custom", "content": {"event": "increment", "data": {"by": 3}}}}})
            assert w.count == 8
            assert len(ws.sent) == 2
            upd_msg = json.loads(ws.sent[0])
            assert upd_msg["msg_type"] == "comm_msg"
            assert upd_msg["content"]["data"]["state"] == {"count": 8}
            custom_msg = json.loads(ws.sent[1])
            assert custom_msg["content"]["data"] == {"method": "custom", "content": {"ack": 8}}

            w.handle_msg({"content": {"data": {"method": "custom", "content": {"event": "secret_helper", "data": {}}}}})

            # on_event avoids redundant _events updates and click()/fire_event() dispatch
            btn = fast_widget.create_dict_widget(v.Btn, {"_events": ["click"]})
            assert btn is not None
            ws.sent.clear()
            clicked: List[Any] = []
            cb = lambda widget, event, data: clicked.append((event, data))  # noqa: E731
            btn.on_event("click", cb)
            assert ws.sent == []  # already present in _events on open
            btn.click()
            assert clicked == [("click", None)]
            btn.handle_msg({"content": {"data": {"method": "custom", "content": {"event": "click", "data": {"x": 1}}}}})
            assert clicked == [("click", None), ("click", {"x": 1})]
            btn.on_event("click", cb, remove=True)
            assert len(ws.sent) == 1
            assert json.loads(ws.sent[0])["content"]["data"]["state"] == {"_events": []}

            # Any-typed v_model, allow_none=True, and Union-typed children all validate cleanly on frontend updates
            tf = fast_widget.create_dict_widget(v.TextField, {"v_model": "init", "label": "Name"})
            assert tf is not None
            tf.handle_msg({"content": {"data": {"method": "update", "state": {"v_model": "typed", "label": None, "children": ["hi"]}}}})
            assert tf.v_model == "typed"
            assert tf.label is None
            assert tf.children == ["hi"]
            tf.close()

            # Values handled by kernel.json_default (numpy scalars) serialize cleanly on open, update, send, and request_state
            import numpy as np

            ws.sent.clear()
            sl = fast_widget.create_dict_widget(v.Slider, {"v_model": np.int64(3)})
            assert sl is not None
            assert json.loads(ws.sent[-1])["content"]["data"]["state"]["v_model"] == 3
            sl.v_model = np.int64(7)
            assert json.loads(ws.sent[-1])["content"]["data"]["state"] == {"v_model": 7}
            sl.send({"n": np.int64(9)})
            assert json.loads(ws.sent[-1])["content"]["data"]["content"] == {"n": 9}
            sl.handle_msg({"content": {"data": {"method": "request_state"}}})
            assert json.loads(ws.sent[-1])["content"]["data"]["state"]["v_model"] == 7
            sl.close()

            # Ephemeral widget class cached in _SCHEMA_CACHE is freed by GC
            class EphemeralTemplate(ipyvue.VueTemplate):
                template = traitlets.Unicode("<div></div>").tag(sync=True)

            ephemeral_ref = weakref.ref(EphemeralTemplate)
            fast_widget.get_schema(EphemeralTemplate)
            del EphemeralTemplate
            gc.collect()
            assert ephemeral_ref() is None

            w_ref = weakref.ref(w)
            w.close()
            btn.close()
            assert w.comm is None
            assert w.model_id not in ctx.widgets
            assert w.model_id not in comms
            del w, btn
            gc.collect()
            assert w_ref() is None
    finally:
        ctx.close()


def test_dict_widget_render_standard_comm_and_default_backend(monkeypatch):
    monkeypatch.setattr(settings.server, "widget_backend", "fast")
    fast_widget.install()

    ws = _FakeWebSocket()
    ctx = _make_context(ws)
    try:
        with ctx:
            set_label = None
            clicked: List[int] = []

            @solara.component
            def App():
                nonlocal set_label
                label, set_label = solara.use_state("first")
                btn_el = v.Btn.element(children=[label])
                reacton.ipyvue.use_event(btn_el, "click", lambda *_a: clicked.append(1))
                return v.Html.element(tag="div", children=[btn_el, widgets.Button.element(description="stock")])

            root, rc = solara.render_fixed(App(), handle_error=False)
            assert isinstance(root, fast_widget.DictWidget)
            assert isinstance(root.children[0], fast_widget.DictWidget)
            assert isinstance(root.children[1], widgets.Button)

            # Default widget_batch=False emits standard Jupyter comm_open frames (no solara_batch)
            assert settings.server.widget_batch is False
            msg_types = [json.loads(m)["msg_type"] for m in ws.sent]
            assert "comm_open" in msg_types
            assert "solara_batch" not in msg_types

            # Update emits a standard comm_msg update frame
            ws.sent.clear()
            assert set_label is not None
            set_label("second")
            assert len(ws.sent) == 1
            upd = json.loads(ws.sent[0])
            assert upd["msg_type"] == "comm_msg"
            assert upd["content"]["data"]["state"] == {"children": ["second"]}

            # Close emits standard comm_close frames
            ws.sent.clear()
            rc.close()
            assert any(json.loads(m)["msg_type"] == "comm_close" for m in ws.sent)

            # Switching widget_backend back to "default" creates stock widgets
            monkeypatch.setattr(settings.server, "widget_backend", "default")
            root_default, rc_default = solara.render_fixed(App(), handle_error=False)
            assert isinstance(root_default, v.Html)
            assert not isinstance(root_default, fast_widget.DictWidget)
            rc_default.close()
    finally:
        ctx.close()


def test_dict_widget_inside_stock_container(monkeypatch):
    monkeypatch.setattr(settings.server, "widget_backend", "fast")
    fast_widget.install()

    ws = _FakeWebSocket()
    ctx = _make_context(ws)
    try:
        with ctx:
            container = v.Html(tag="div")
            child = fast_widget.create_dict_widget(v.Btn, {"children": ["hi"]})
            assert child is not None
            ws.sent.clear()
            container.children = [child]
            assert container.children == [child]
            assert len(ws.sent) == 1
            upd = json.loads(ws.sent[0])
            assert upd["content"]["data"]["state"]["children"] == [f"IPY_MODEL_{child.model_id}"]
            child.close()
            container.close()
    finally:
        ctx.close()


def test_style_widget_dict_widget_eligibility_sharing_and_eviction(monkeypatch):
    assert fast_widget.is_eligible(style_mod._StyleWidget)

    class _CustomStyleSub(style_mod._StyleWidget):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)

    assert not fast_widget.is_eligible(_CustomStyleSub)

    monkeypatch.setattr(settings.server, "widget_backend", "fast")
    monkeypatch.setattr(style_mod, "_MAX_IDLE_STYLE_TEMPLATES", 1)
    fast_widget.install()

    ws1 = _FakeWebSocket()
    ws2 = _FakeWebSocket()
    ctx1 = _make_context(ws1)
    ctx2 = _make_context(ws2)

    @solara.component
    def TwoStyles(css: str):
        with solara.Column():
            solara.Style(css)
            solara.Style(css)

    try:
        css_a = ".fast-style-a { color: red; }"
        css_b = ".fast-style-b { color: blue; }"
        css_c = ".fast-style-c { color: green; }"
        with ctx1:
            root1, rc1 = solara.render_fixed(TwoStyles(css_a), handle_error=False)
            w_a1, w_a2 = root1.children[0], root1.children[1]
            assert isinstance(w_a1, fast_widget.DictWidget)
            assert isinstance(w_a2, fast_widget.DictWidget)
            t_a = w_a1.template
            assert isinstance(t_a, fast_widget.DictWidget)
            assert t_a is w_a2.template
            assert t_a.comm is not None
            state = w_a1.get_state()
            assert "style_hash" not in state
            assert "style_template" not in state
            assert state["template"] == f"IPY_MODEL_{t_a.model_id}"

            # Template comm_open must precede the first _StyleWidget comm_open
            opens = [json.loads(m)["content"]["comm_id"] for m in ws1.sent if json.loads(m)["msg_type"] == "comm_open"]
            assert opens.index(t_a.model_id) < opens.index(w_a1.model_id)

            # Mount and unmount css_b and css_c while css_a stays active: css_a must never evict
            r_b, rc_b = solara.render_fixed(solara.Style(css_b), handle_error=False)
            t_b = r_b.template
            rc_b.close()
            r_c, rc_c = solara.render_fixed(solara.Style(css_c), handle_error=False)
            t_c = r_c.template
            rc_c.close()

            assert t_a.comm is not None
            assert t_b.comm is None  # evicted (max_idle == 1)
            assert t_c.comm is not None  # most recently idle

            # Closing rc1 decrements ref count cleanly; double close must be idempotent
            rc1.close()
            w_a1.close()
            assert t_a.comm is not None
            assert t_c.comm is None  # evicted once css_a became idle
            assert len(ctx1.user_dicts["solara_style_idle_hashes"]) == 1

        # Separate kernel gets its own isolated template instance
        with ctx2:
            root2, rc2 = solara.render_fixed(TwoStyles(css_a), handle_error=False)
            t2 = root2.children[0].template
            assert isinstance(t2, fast_widget.DictWidget)
            assert t2 is not t_a
            assert t2.template == t_a.template
            rc2.close()
    finally:
        ctx1.close()
        ctx2.close()


def test_style_widget_dict_widget_failure_releases_template(monkeypatch):
    monkeypatch.setattr(settings.server, "widget_backend", "fast")
    fast_widget.install()

    ws = _FakeWebSocket()
    ctx = _make_context(ws)
    try:
        with ctx:
            css_hash, tpl_str = style_mod._hash_and_build_style_template(".fail-rollback { color: orange; }")
            orig_send = fast_widget._send_framed
            calls = {"n": 0}

            def _fail_on_style_open(*args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise RuntimeError("boom on style comm_open")
                return orig_send(*args, **kwargs)

            monkeypatch.setattr(fast_widget, "_send_framed", _fail_on_style_open)
            with pytest.raises(RuntimeError, match="boom on style comm_open"):
                fast_widget.create_dict_widget(
                    style_mod._StyleWidget,
                    {"style_hash": css_hash, "style_template": tpl_str},
                )
            active_counts = ctx.user_dicts.get("solara_style_active_counts", {})
            assert active_counts.get(css_hash, 0) == 0
            # Only the shared Template widget should remain registered in ctx.widgets
            assert len(ctx.widgets) == 1
    finally:
        ctx.close()


def test_fast_widget_prepare_does_not_retain_class_in_schema_cache():
    class _TempHookWidget(v.VuetifyTemplate):
        @classmethod
        def _fast_widget_prepare(cls, state):
            return None

    ref = weakref.ref(_TempHookWidget)
    assert fast_widget.is_eligible(_TempHookWidget)
    sc = fast_widget.get_schema(_TempHookWidget)
    assert sc.has_fast_prepare is True
    del sc, _TempHookWidget
    gc.collect()
    assert ref() is None


def test_style_widget_mixed_stock_and_fast_template_reuse(monkeypatch):
    monkeypatch.setattr(settings.server, "widget_backend", "fast")
    fast_widget.install()

    ws = _FakeWebSocket()
    ctx = _make_context(ws)
    try:
        css = ".mixed-reuse { color: teal; }"
        with ctx:
            # First render under fast backend caches a DictWidget Template
            fast_root, rc_fast = solara.render_fixed(solara.Style(css), handle_error=False)
            assert isinstance(fast_root, fast_widget.DictWidget)
            assert isinstance(fast_root.template, fast_widget.DictWidget)

            # Switching to default backend still reuses the cached DictWidget Template cleanly
            monkeypatch.setattr(settings.server, "widget_backend", "default")
            stock_root, rc_stock = solara.render_fixed(solara.Style(css), handle_error=False)
            assert isinstance(stock_root, style_mod._StyleWidget)
            assert stock_root.template is fast_root.template

            rc_fast.close()
            rc_stock.close()
    finally:
        ctx.close()


def test_encode_val_matches_json_dumps():
    schema = fast_widget.get_schema(v.Btn)
    samples = [
        "plain",
        'café "quoted"\nline',
        True,
        False,
        0,
        -42,
        10**20,
        3.14,
        float("nan"),
        float("inf"),
        None,
        {"nested": [1, "a", True, None]},
        datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
    ]
    for val in samples:
        expected = json.dumps(val, separators=(",", ":"), ensure_ascii=False, default=kernel.json_default)
        assert fast_widget._encode_val(schema, "v_model", val, None) == expected


def test_solara_batch_coalescing_ordering_and_fallbacks(monkeypatch):
    monkeypatch.setattr(settings.server, "widget_backend", "fast")
    monkeypatch.setattr(settings.server, "widget_batch", True)
    fast_widget.install()

    ws = _FakeWebSocket()
    ctx = _make_context(ws)
    try:
        with ctx:
            set_label = None
            clicked: List[int] = []

            @solara.component
            def App():
                nonlocal set_label
                label, set_label = solara.use_state("first")
                btn_el = v.Btn.element(children=[label])
                reacton.ipyvue.use_event(btn_el, "click", lambda *_a: clicked.append(1))
                return v.Html.element(tag="div", children=[btn_el, widgets.Button.element(description="stock")])

            root, rc = solara.render_fixed(App(), handle_error=False)
            assert isinstance(root, fast_widget.DictWidget)
            assert isinstance(root.children[0], fast_widget.DictWidget)
            assert isinstance(root.children[1], widgets.Button)

            # All widget opens + interleaved stock Button comm_open coalesce into one solara_batch frame
            assert len(ws.sent) == 1
            batch = json.loads(ws.sent[0])
            assert batch["msg_type"] == "solara_batch"
            schemas = batch["content"]["schemas"]
            ops = batch["content"]["ops"]
            kinds = [op[0] for op in ops]
            assert "o" in kinds
            assert "r" in kinds  # stock widgets.Button comm_open preserved in FIFO order
            assert len(schemas) == 2  # Btn and Html schemas sent once

            # Second render reuses cached schemas and emits compact update op
            ws.sent.clear()
            assert set_label is not None
            set_label("second")
            assert len(ws.sent) == 1
            batch2 = json.loads(ws.sent[0])
            assert batch2["msg_type"] == "solara_batch"
            assert "schemas" not in batch2["content"]
            assert any(op[0] == "u" and op[2] == {"children": ["second"]} for op in batch2["content"]["ops"])

            # Binary message mid-batch flushes pending ops before sending binary frame
            ws.sent.clear()
            with fast_widget._adapter.render_scope(rc):
                w2 = fast_widget.create_dict_widget(v.Html, {"tag": "span"})
                assert w2 is not None
                ctx.kernel.session.send(ctx.kernel.iopub_socket, "comm_msg", content={"comm_id": "x", "data": {}}, buffers=[b"abc"])
                w2.close()
            assert len(ws.sent) == 3
            assert isinstance(ws.sent[0], str) and json.loads(ws.sent[0])["msg_type"] == "solara_batch"
            assert isinstance(ws.sent[1], bytes)
            assert isinstance(ws.sent[2], str) and json.loads(ws.sent[2])["msg_type"] == "solara_batch"

            # Reconnecting with a fresh websocket automatically resets sent_schemas so the new client gets schemas
            ws2 = _FakeWebSocket()
            ctx.kernel.session.websockets.clear()
            ctx.kernel.session.websockets.add(ws2)  # type: ignore[arg-type]
            with fast_widget._adapter.render_scope(rc):
                w3 = fast_widget.create_dict_widget(v.Html, {"tag": "p"})
                assert w3 is not None
            assert len(ws2.sent) == 1
            reconnect_batch = json.loads(ws2.sent[0])
            assert reconnect_batch["msg_type"] == "solara_batch"
            assert "schemas" in reconnect_batch["content"]
            w3.close()

            # Multiple websockets (e.g. popout) fall back to standard comm_open frames even inside render_scope,
            # and a popout attaching mid-render must not receive the original socket's schemaless batch.
            ws3 = _FakeWebSocket()
            ws2.sent.clear()
            with fast_widget._adapter.render_scope(rc):
                w4 = fast_widget.create_dict_widget(v.Html, {"tag": "div"})
                assert w4 is not None
                ctx.kernel.session.websockets.add(ws3)  # type: ignore[arg-type]
                w5 = fast_widget.create_dict_widget(v.Html, {"tag": "span"})
                assert w5 is not None
            assert json.loads(ws2.sent[0])["msg_type"] == "solara_batch"
            assert json.loads(ws2.sent[1])["msg_type"] == "comm_open"
            assert len(ws3.sent) == 1
            assert json.loads(ws3.sent[0])["msg_type"] == "comm_open"
            w4.close()
            w5.close()

            # A blocked ws.send on a worker thread must not block an event-loop sender (no deadlock),
            # deferred fallback sends must snapshot mutable dicts/bytearrays before returning,
            # and non-event-loop worker senders wait for their own frame (preserving backpressure).
            entered = threading.Event()
            release = threading.Event()

            class _BlockingWS(_FakeWebSocket):
                def send(self, data: Any) -> None:
                    if not entered.is_set():
                        entered.set()
                        release.wait(2.0)
                    super().send(data)

            bws = _BlockingWS()
            ctx.kernel.session.websockets.clear()
            ctx.kernel.session.websockets.add(bws)  # type: ignore[arg-type]
            t = threading.Thread(target=fast_widget._send_ws_op, args=(ctx.kernel, '{"msg_type":"first"}'))
            t.start()
            assert entered.wait(2.0)

            mutable_content = {"comm_id": "x", "data": {"label": "before"}}
            mutable_buf = bytearray(b"abc")

            async def _send_from_event_loop():
                fast_widget._send_ws_op(ctx.kernel, '{"msg_type":"from_loop"}')
                ctx.kernel.session.send(ctx.kernel.iopub_socket, "comm_msg", content=mutable_content, buffers=[mutable_buf])
                # Event-loop thread must have returned while worker is still blocked (no deadlock)
                assert not release.is_set()
                assert bws.sent == []

            asyncio.run(_send_from_event_loop())
            # Mutating content and bytearray immediately after send() must not corrupt the queued wire frame
            mutable_content["data"]["label"] = "after"  # type: ignore[index]
            mutable_buf[:] = b"xyz"

            # A second worker thread (outside any event loop) waits for backpressure until release
            worker2_returned = threading.Event()

            def _worker2():
                fast_widget._send_ws_op(ctx.kernel, '{"msg_type":"from_worker2"}')
                worker2_returned.set()

            t2 = threading.Thread(target=_worker2)
            t2.start()
            assert not worker2_returned.wait(0.05)

            release.set()
            t.join(2.0)
            t2.join(2.0)
            assert worker2_returned.is_set()
            assert bws.sent[0] == '{"msg_type":"first"}'
            assert bws.sent[1] == '{"msg_type":"from_loop"}'
            assert isinstance(bws.sent[2], bytes)
            assert b"before" in bws.sent[2] and b"after" not in bws.sent[2]
            assert b"abc" in bws.sent[2] and b"xyz" not in bws.sent[2]
            assert bws.sent[3] == '{"msg_type":"from_worker2"}'

            rc.close()

            # widget_batch=True without widget_backend="fast" leaves stock widgets and standard frames intact
            monkeypatch.setattr(settings.server, "widget_backend", "default")
            ws_default = _FakeWebSocket()
            ctx.kernel.session.websockets.clear()
            ctx.kernel.session.websockets.add(ws_default)  # type: ignore[arg-type]
            root_def, rc_def = solara.render_fixed(App(), handle_error=False)
            assert isinstance(root_def, v.Html)
            assert not any(json.loads(m)["msg_type"] == "solara_batch" for m in ws_default.sent if isinstance(m, str))
            rc_def.close()
    finally:
        ctx.close()


def test_solara_batch_skips_compact_schema_for_nonfinite_float_default(monkeypatch):
    class _NanDefaultTemplate(ipyvue.VueTemplate):
        template = traitlets.Unicode("<div></div>").tag(sync=True)
        value = traitlets.Float(float("nan")).tag(sync=True)

    monkeypatch.setattr(settings.server, "widget_backend", "fast")
    monkeypatch.setattr(settings.server, "widget_batch", True)
    fast_widget.install()

    sc = fast_widget.get_schema(_NanDefaultTemplate)
    assert sc.compact_schema_valid is False

    ws = _FakeWebSocket()
    ctx = _make_context(ws)
    try:
        with ctx:
            _, rc = solara.render_fixed(v.Html.element(tag="div"), handle_error=False)
            ws.sent.clear()
            with fast_widget._adapter.render_scope(rc):
                w_ok = fast_widget.create_dict_widget(v.Html, {"tag": "span"})
                w = fast_widget.create_dict_widget(_NanDefaultTemplate, {"value": 1.0})
                assert w_ok is not None and w is not None
            assert len(ws.sent) == 1

            def _reject_constant(token: str):
                raise ValueError(f"Non-standard JSON constant: {token}")

            # Must be valid RFC 8259 JSON with zero NaN tokens in the batch frame
            batch = json.loads(ws.sent[0], parse_constant=_reject_constant)
            assert batch["msg_type"] == "solara_batch"
            assert sc.cls_id not in batch["content"].get("schemas", {})
            assert batch["content"]["ops"][0][0] == "o"
            assert batch["content"]["ops"][1][0] == "r"
            assert batch["content"]["ops"][1][1]["content"]["data"]["state"]["value"] == 1.0
            w_ok.close()
            w.close()
            rc.close()
    finally:
        ctx.close()


def test_solara_batch_flushes_when_disabled_mid_render(monkeypatch):
    monkeypatch.setattr(settings.server, "widget_backend", "fast")
    monkeypatch.setattr(settings.server, "widget_batch", True)
    fast_widget.install()

    ws = _FakeWebSocket()
    ctx = _make_context(ws)
    try:
        with ctx:
            _, rc = solara.render_fixed(v.Html.element(tag="div"), handle_error=False)
            ws.sent.clear()
            with fast_widget._adapter.render_scope(rc):
                w1 = fast_widget.create_dict_widget(v.Html, {"tag": "div"})
                assert w1 is not None
                monkeypatch.setattr(settings.server, "widget_batch", False)
                w2 = fast_widget.create_dict_widget(v.Html, {"tag": "span"})
                assert w2 is not None
                # w1 flushed as solara_batch before w2 left immediately as standard comm_open
                assert len(ws.sent) == 2
                assert json.loads(ws.sent[0])["msg_type"] == "solara_batch"
                assert json.loads(ws.sent[1])["msg_type"] == "comm_open"
            w1.close()
            w2.close()
            rc.close()
    finally:
        ctx.close()


def test_solara_batch_isolates_nonfinite_floats_across_all_paths(monkeypatch):
    class _TwoNonFiniteDefaultsTemplate(ipyvue.VueTemplate):
        template = traitlets.Unicode("<div></div>").tag(sync=True)
        a = traitlets.Float(float("nan")).tag(sync=True)
        b = traitlets.Float(float("inf")).tag(sync=True)
        payload = traitlets.Any(None).tag(sync=True)

    monkeypatch.setattr(settings.server, "widget_backend", "fast")
    monkeypatch.setattr(settings.server, "widget_batch", True)
    fast_widget.install()

    def _reject_constant(token: str):
        raise ValueError(f"Non-standard JSON constant: {token}")

    def _assert_all_batches_strict(frames: List[str]) -> List[dict]:
        parsed = []
        for frame in frames:
            msg = json.loads(frame)
            if msg["msg_type"] == "solara_batch":
                json.loads(frame, parse_constant=_reject_constant)
            parsed.append(msg)
        return parsed

    ws = _FakeWebSocket()
    ctx = _make_context(ws)
    try:
        with ctx:
            _, rc = solara.render_fixed(v.Html.element(tag="div"), handle_error=False)
            ws.sent.clear()

            # 1. Runtime non-finite float (direct and nested) on create_dict_widget
            with fast_widget._adapter.render_scope(rc):
                w_before = fast_widget.create_dict_widget(v.Html, {"tag": "div"})
                w_nan = fast_widget.create_dict_widget(v.Html, {"tag": "span", "attributes": {"x": [float("nan")]}})
                w_after = fast_widget.create_dict_widget(v.Html, {"tag": "p"})
                assert w_before is not None and w_nan is not None and w_after is not None
            msgs = _assert_all_batches_strict(ws.sent)
            assert [m["msg_type"] for m in msgs] == ["solara_batch", "comm_open", "solara_batch"]
            assert msgs[1]["content"]["comm_id"] == w_nan._model_id
            ws.sent.clear()

            # 2. Un-overridden non-finite class default (even when one of two defaults is overridden)
            with fast_widget._adapter.render_scope(rc):
                w_ok1 = fast_widget.create_dict_widget(v.Html, {"tag": "div"})
                w_partial = fast_widget.create_dict_widget(_TwoNonFiniteDefaultsTemplate, {"a": 1.0})
                w_ok2 = fast_widget.create_dict_widget(v.Html, {"tag": "span"})
                assert w_ok1 is not None and w_partial is not None and w_ok2 is not None
            msgs = _assert_all_batches_strict(ws.sent)
            assert [m["msg_type"] for m in msgs] == ["solara_batch", "comm_open", "solara_batch"]
            assert msgs[1]["content"]["comm_id"] == w_partial._model_id
            ws.sent.clear()

            # 3. Runtime non-finite float on _emit_update, DictWidget.send, _emit_full_state, and stock _batched_send
            with fast_widget._adapter.render_scope(rc):
                w_before.tag = "section"
                w_partial.b = float("-inf")
                w_after.tag = "article"
                w_before.send({"metric": float("inf")})
                w_ok1.tag = "main"
                w_partial.handle_msg({"content": {"data": {"method": "request_state"}}})
                w_ok2.tag = "footer"
                ctx.kernel.session.send(
                    ctx.kernel.iopub_socket,
                    "comm_msg",
                    content={"comm_id": "stock-cid", "data": {"method": "update", "state": {"val": float("nan")}}},
                )
                w_before.tag = "header"
            msgs = _assert_all_batches_strict(ws.sent)
            assert [m["msg_type"] for m in msgs] == [
                "solara_batch",
                "comm_msg",  # w_partial.b = -inf
                "solara_batch",
                "comm_msg",  # w_before.send({"metric": inf})
                "solara_batch",
                "comm_msg",  # w_partial request_state (_emit_full_state)
                "solara_batch",
                "comm_msg",  # stock _batched_send with NaN
                "solara_batch",
            ]

            for w in (w_before, w_nan, w_after, w_ok1, w_partial, w_ok2):
                w.close()
            rc.close()
    finally:
        ctx.close()


def test_solara_batch_stock_surrogate_and_initial_nonbatchable_fifo(monkeypatch):
    monkeypatch.setattr(settings.server, "widget_backend", "fast")
    monkeypatch.setattr(settings.server, "widget_batch", True)
    fast_widget.install()

    # 1. Intercepted stock message with lone surrogate stays ASCII-escaped and UTF-8 encodable.
    ws = _FakeWebSocket()
    ctx = _make_context(ws)
    try:
        with ctx:
            _, rc = solara.render_fixed(v.Html.element(tag="div"), handle_error=False)
            ws.sent.clear()
            with fast_widget._adapter.render_scope(rc):
                w = fast_widget.create_dict_widget(v.Html, {"tag": "div"})
                assert w is not None
                ctx.kernel.session.send(
                    ctx.kernel.iopub_socket,
                    "stream",
                    content={"name": "stdout", "text": "bad\udcffname"},
                )
            assert len(ws.sent) == 1
            ws.sent[0].encode("utf-8")
            batch = json.loads(ws.sent[0])
            assert batch["msg_type"] == "solara_batch"
            assert batch["content"]["ops"][1][0] == "r"
            assert batch["content"]["ops"][1][1]["content"]["text"] == "bad\udcffname"
            w.close()
            rc.close()
    finally:
        ctx.close()

    # 2. Initial batchable=False send with batching enabled still serializes through the shared outbox.
    first_entered = threading.Event()
    release_first = threading.Event()

    class _BlockingWebSocket(_FakeWebSocket):
        def send(self, data: Any) -> None:
            if not first_entered.is_set():
                first_entered.set()
                release_first.wait(timeout=5)
            super().send(data)

    bws = _BlockingWebSocket()
    ctx2 = _make_context(bws)
    try:
        assert getattr(ctx2.kernel, "_solara_batch_state", None) is None
        t1 = threading.Thread(target=fast_widget._send_ws_op, args=(ctx2.kernel, '{"first":NaN}'), kwargs={"batchable": False})
        t1.start()
        assert first_entered.wait(timeout=5)
        t2 = threading.Thread(target=fast_widget._send_ws_op, args=(ctx2.kernel, '{"second":2}'))
        t2.start()
        # Give t2 a moment to enqueue behind t1 while t1 is blocked in send_text.
        t2.join(timeout=0.05)
        assert t2.is_alive()
        release_first.set()
        t1.join(timeout=5)
        t2.join(timeout=5)
        assert bws.sent == ['{"first":NaN}', '{"second":2}']
    finally:
        ctx2.close()


def test_dict_widget_children_tuple_storage_and_list_compat(monkeypatch):
    monkeypatch.setattr(settings.server, "widget_backend", "fast")
    monkeypatch.setattr(settings.server, "widget_batch", False)
    fast_widget.install()

    ws = _FakeWebSocket()
    ctx = _make_context(ws)
    try:
        with ctx:
            w = fast_widget.create_dict_widget(v.Html, {"tag": "span", "children": ["a", "b"]})
            assert w is not None
            # Internal storage uses a tuple so CPython's cyclic GC untracks leaf widget state dicts
            assert type(w._state["children"]) is tuple
            gc.collect()
            assert not gc.is_tracked(w._state["children"])
            assert not gc.is_tracked(w._state)
            # Public attribute and get_state() stay lists, and in-place mutation persists once materialized
            assert w.get_state()["children"] == ["a", "b"]
            assert type(w._state["children"]) is tuple  # get_state() does not materialize list
            assert w.children == ["a", "b"]
            assert type(w.children) is list
            w.children.append("z")
            assert w.children == ["a", "b", "z"]
            assert w.get_state()["children"] == ["a", "b", "z"]

            # Re-assigning an equal list does not emit a wire update or fire observers, and re-normalizes to tuple
            changes: List[Any] = []
            w.observe(lambda chg: changes.append((chg["old"], chg["new"], type(chg["old"]), type(chg["new"]))), "children")
            ws.sent.clear()
            w.children = ["a", "b", "z"]
            assert type(w._state["children"]) is tuple
            assert ws.sent == []
            assert changes == []

            # Updating children fires observers with lists and keeps tuple internal storage
            w.children = ["a", "c"]
            assert type(w._state["children"]) is tuple
            assert changes == [(["a", "b", "z"], ["a", "c"], list, list)]
            assert len(ws.sent) == 1
            assert json.loads(ws.sent[0])["content"]["data"]["state"] == {"children": ["a", "c"]}

            # Frontend update also normalizes to tuple internally while firing list observer values
            changes.clear()
            w.handle_msg({"content": {"data": {"method": "update", "state": {"children": ["x"]}}}})
            assert type(w._state["children"]) is tuple
            assert w.children == ["x"]
            assert changes == [(["a", "c"], ["x"], list, list)]
            w.close()

            # Custom children to_json serializer receives a list (not the internal tuple) on create, update, and get_state
            class _CustomChildrenSerializerTemplate(ipyvue.VueTemplate):
                template = traitlets.Unicode("<div></div>").tag(sync=True)
                children: Any = traitlets.List([]).tag(sync=True, to_json=lambda val, _w: val.copy())

            ws.sent.clear()
            cw = fast_widget.create_dict_widget(_CustomChildrenSerializerTemplate, {"children": ["one"]})
            assert cw is not None
            assert json.loads(ws.sent[-1])["content"]["data"]["state"]["children"] == ["one"]
            assert cw.get_state()["children"] == ["one"]
            cw.children = ["two"]
            assert json.loads(ws.sent[-1])["content"]["data"]["state"] == {"children": ["two"]}
            cw.close()
    finally:
        ctx.close()


def test_tls_batch_cross_thread_fifo_and_async_context_switch(monkeypatch):
    monkeypatch.setattr(settings.server, "widget_backend", "fast")
    monkeypatch.setattr(settings.server, "widget_batch", True)
    fast_widget.install()

    ws1 = _FakeWebSocket()
    ws2 = _FakeWebSocket()
    ctx1 = _make_context(ws1)
    ctx2 = _make_context(ws2)
    try:
        with ctx1:
            _, rc = solara.render_fixed(v.Html.element(tag="div"), handle_error=False)
            ws1.sent.clear()

            # Cross-thread update during render_scope must never overtake the render thread's earlier open op
            with fast_widget._adapter.render_scope(rc):
                w = fast_widget.create_dict_widget(v.Html, {"tag": "div"})
                assert w is not None

                def _other_thread_update():
                    with ctx1:
                        w.tag = "span"

                t = threading.Thread(target=_other_thread_update)
                t.start()
                t.join(timeout=5)
                assert not t.is_alive()

            assert len(ws1.sent) == 1
            batch = json.loads(ws1.sent[0])
            assert batch["msg_type"] == "solara_batch"
            ops = batch["content"]["ops"]
            assert [op[0] for op in ops] == ["o", "u"]
            assert ops[0][1] == w.model_id and ops[0][3]["tag"] == "div"
            assert ops[1][1] == w.model_id and ops[1][2]["tag"] == "span"
            w.close()

            # Two concurrent render_scopes on different threads must preserve global FIFO regardless of which exits first.
            # Case 1: A enters, B enters, A creates w, B updates w and exits before A.
            ws1.sent.clear()
            b_entered = threading.Event()
            a_created = threading.Event()
            b_exited = threading.Event()
            shared: List[Any] = []

            def _thread_b_updates_and_exits():
                with ctx1, fast_widget._adapter.render_scope(rc):
                    b_entered.set()
                    assert a_created.wait(timeout=5)
                    shared[0].tag = "from-b"
                b_exited.set()

            with fast_widget._adapter.render_scope(rc):
                tb1 = threading.Thread(target=_thread_b_updates_and_exits)
                tb1.start()
                assert b_entered.wait(timeout=5)
                wa = fast_widget.create_dict_widget(v.Html, {"tag": "from-a"})
                assert wa is not None
                shared.append(wa)
                a_created.set()
                assert b_exited.wait(timeout=5)
                tb1.join(timeout=5)

            assert len(ws1.sent) == 1
            ops_c1 = json.loads(ws1.sent[0])["content"]["ops"]
            assert [op[0] for op in ops_c1] == ["o", "u"]
            assert ops_c1[0][1] == wa.model_id and ops_c1[0][3]["tag"] == "from-a"
            assert ops_c1[1][1] == wa.model_id and ops_c1[1][2]["tag"] == "from-b"
            wa.close()

            # Case 2: A enters, B enters and creates w, A updates w and exits before B.
            ws1.sent.clear()
            b_created = threading.Event()
            a_exited = threading.Event()
            shared2: List[Any] = []

            def _thread_b_creates_and_exits_last():
                with ctx1, fast_widget._adapter.render_scope(rc):
                    wb = fast_widget.create_dict_widget(v.Html, {"tag": "open-b"})
                    assert wb is not None
                    shared2.append(wb)
                    b_created.set()
                    assert a_exited.wait(timeout=5)

            tb2 = threading.Thread(target=_thread_b_creates_and_exits_last)
            with fast_widget._adapter.render_scope(rc):
                tb2.start()
                assert b_created.wait(timeout=5)
                shared2[0].tag = "upd-a"
            a_exited.set()
            tb2.join(timeout=5)

            assert len(ws1.sent) == 1
            ops_c2 = json.loads(ws1.sent[0])["content"]["ops"]
            assert [op[0] for op in ops_c2] == ["o", "u"]
            assert ops_c2[0][1] == shared2[0].model_id and ops_c2[0][3]["tag"] == "open-b"
            assert ops_c2[1][1] == shared2[0].model_id and ops_c2[1][2]["tag"] == "upd-a"
            shared2[0].close()

            # Entering `async with ctx2` inside ctx1's render_scope must route widgets and nested scopes to ctx2
            ws1.sent.clear()
            ws2.sent.clear()

            async def _run_async_switch():
                with fast_widget._adapter.render_scope(rc):
                    w1 = fast_widget.create_dict_widget(v.Html, {"tag": "div"})
                    assert w1 is not None
                    async with ctx2:
                        with fast_widget._adapter.render_scope(rc):
                            w2 = fast_widget.create_dict_widget(v.Html, {"tag": "p"})
                        assert w2 is not None
                        assert w2.model_id in ctx2.widgets
                        assert w2.model_id not in ctx1.widgets
                    return w1, w2

            w1, w2 = asyncio.run(_run_async_switch())
            assert len(ws1.sent) == 1
            assert [op[1] for op in json.loads(ws1.sent[0])["content"]["ops"]] == [w1.model_id]
            assert len(ws2.sent) == 1
            assert [op[1] for op in json.loads(ws2.sent[0])["content"]["ops"]] == [w2.model_id]
            w1.close()
            w2.close()
            rc.close()
    finally:
        ctx1.close()
        ctx2.close()


def test_tls_batch_nested_scope_context_switch_and_reconnect(monkeypatch):
    monkeypatch.setattr(settings.server, "widget_backend", "fast")
    monkeypatch.setattr(settings.server, "widget_batch", True)
    fast_widget.install()

    ws1 = _FakeWebSocket()
    ws2 = _FakeWebSocket()
    ctx1 = _make_context(ws1)
    ctx2 = _make_context(ws2)
    try:
        with ctx1:
            _, rc = solara.render_fixed(v.Html.element(tag="div"), handle_error=False)
            ws1.sent.clear()

            # Nested render_scope coalesces all ops into a single batch frame on outer exit
            with fast_widget._adapter.render_scope(rc):
                w1 = fast_widget.create_dict_widget(v.Html, {"tag": "div"})
                with fast_widget._adapter.render_scope(rc):
                    w2 = fast_widget.create_dict_widget(v.Html, {"tag": "span"})
                assert ws1.sent == []
                # Context switch inside render_scope must route to ctx2, never into ctx1's TLS batch
                with ctx2:
                    w_other = fast_widget.create_dict_widget(v.Html, {"tag": "p"})
                    assert w_other is not None
                    assert w_other.model_id in ctx2.widgets
                    assert w_other.model_id not in ctx1.widgets
                # without_context() inside render_scope must return None, not use stale scope.ctx
                with kernel_context.without_context():
                    assert fast_widget.create_dict_widget(v.Html, {"tag": "b"}) is None
            assert len(ws1.sent) == 1
            batch = json.loads(ws1.sent[0])
            assert batch["msg_type"] == "solara_batch"
            assert [op[1] for op in batch["content"]["ops"]] == [w1.model_id, w2.model_id]  # type: ignore[union-attr]
            assert len(ws2.sent) == 1
            assert json.loads(ws2.sent[0])["msg_type"] == "comm_open"

            # Concurrent reconnect mid-render: ws_new must receive schemas cleanly without ws1's stale ops
            ws_new = _FakeWebSocket()
            ws1.sent.clear()
            with fast_widget._adapter.render_scope(rc):
                w_old = fast_widget.create_dict_widget(v.Html, {"tag": "div"})
                assert w_old is not None
                ctx1.kernel.session.websockets.clear()
                ctx1.kernel.session.websockets.add(ws_new)  # type: ignore[arg-type]
                w_new = fast_widget.create_dict_widget(v.Html, {"tag": "span"})
                assert w_new is not None
            assert ws1.sent == []
            assert len(ws_new.sent) == 1
            new_batch = json.loads(ws_new.sent[0])
            assert new_batch["msg_type"] == "solara_batch"
            assert "schemas" in new_batch["content"]
            assert [op[1] for op in new_batch["content"]["ops"]] == [w_new.model_id]

            for w in (w1, w2, w_old, w_new):
                assert w is not None
                w.close()
            w_other.close()
            rc.close()
    finally:
        ctx1.close()
        ctx2.close()


def test_ephemeral_class_not_retained_by_eligible_schema_cache():
    class _EphemeralEligible(ipyvue.VueTemplate):
        template = traitlets.Unicode("<div></div>").tag(sync=True)

    ref = weakref.ref(_EphemeralEligible)
    assert fast_widget._get_eligible_schema(_EphemeralEligible) is not None
    del _EphemeralEligible
    gc.collect()
    assert ref() is None
