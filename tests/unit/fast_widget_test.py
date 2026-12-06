"""Unit tests for opt-in DictWidget proxies (SOLARA_SERVER_WIDGET_BACKEND=fast)."""

import gc
import json
import weakref
from typing import Any, List

import ipyvue
import ipyvuetify as v
import ipywidgets as widgets
import reacton.ipyvue
import traitlets

import solara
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

            # Emits coalesced solara_batch frame on single websocket (with standard comm_close outside render)
            msg_types = [json.loads(m)["msg_type"] for m in ws.sent]
            assert msg_types == ["solara_batch"]

            # Update inside render emits a coalesced solara_batch update op
            ws.sent.clear()
            assert set_label is not None
            set_label("second")
            assert len(ws.sent) == 1
            upd = json.loads(ws.sent[0])
            assert upd["msg_type"] == "solara_batch"
            assert any(op[0] == "u" and op[2] == {"children": ["second"]} for op in upd["content"]["ops"])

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


def test_solara_batch_coalescing_ordering_and_fallbacks(monkeypatch):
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
            import asyncio
            import threading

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
    finally:
        ctx.close()
