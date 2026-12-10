import json
import logging
import os
import subprocess
import sys
from typing import Any, List, Union
from unittest.mock import Mock

import ipywidgets
import pytest

import solara.server.kernel_context
import solara.server.settings
from solara.server import server, websocket
from solara.server.server import process_kernel_messages


@pytest.fixture()
def virtual_context(no_kernel_context):
    ws = Mock()
    context = solara.server.kernel_context.initialize_virtual_kernel(
        "session-comm-open",
        "kernel-comm-open",
        ws,
    )
    try:
        with context:
            yield context, ws
    finally:
        for live_context in list(solara.server.kernel_context.contexts.values()):
            live_context.close()


def _make_comm_open_msg(kernel, content: Any, metadata: Any = None) -> dict:
    msg = kernel.session.msg("comm_open", content={}, metadata=metadata or {})
    msg["content"] = content
    msg["channel"] = "shell"
    return msg


def _sent_messages(ws: Mock) -> List[dict]:
    return [json.loads(call.args[0]) for call in ws.send.call_args_list]


def _button_comm_open_content(comm_id: str, description: str = "from-browser") -> dict:
    return {
        "comm_id": comm_id,
        "target_name": "jupyter.widget",
        "data": {
            "state": {
                "_model_name": ipywidgets.Button._model_name.default_value,
                "_model_module": ipywidgets.Button._model_module.default_value,
                "_model_module_version": ipywidgets.Button._model_module_version.default_value,
                "_view_name": ipywidgets.Button._view_name.default_value,
                "_view_module": ipywidgets.Button._view_module.default_value,
                "_view_module_version": ipywidgets.Button._view_module_version.default_value,
                "description": description,
            }
        },
    }


def test_widget_comm_open_is_refused(virtual_context, caplog):
    context, ws = virtual_context
    kernel = context.kernel
    comm_id = "browser-created-button"
    msg = _make_comm_open_msg(
        kernel,
        _button_comm_open_content(comm_id, description="secret-user-state"),
        metadata={"version": ipywidgets._version.__protocol_version__},
    )

    with caplog.at_level(logging.WARNING, logger="solara.server.kernel"):
        assert process_kernel_messages(kernel, msg) is True

    assert comm_id not in context.widgets
    assert comm_id not in kernel.comm_manager.comms  # type: ignore

    # Refused comm_open with a string comm_id must reply with comm_close so the browser tears it down
    comm_closes = [m for m in _sent_messages(ws) if m["header"]["msg_type"] == "comm_close"]
    assert len(comm_closes) == 1
    assert comm_closes[0]["channel"] == "iopub"
    assert comm_closes[0]["content"] == {"comm_id": comm_id, "data": {}}

    assert len(caplog.records) == 1
    assert caplog.records[0].levelno == logging.WARNING
    log_msg = caplog.records[0].getMessage()
    assert "jupyter.widget" in log_msg
    assert comm_id in log_msg
    assert ipywidgets.Button._model_module.default_value in log_msg
    assert ipywidgets.Button._model_name.default_value in log_msg
    # Arbitrary widget state must never be logged
    assert "secret-user-state" not in log_msg


def test_default_allowed_targets_and_reconnect_round_trip(virtual_context, caplog):
    context, ws = virtual_context
    kernel = context.kernel
    btn = ipywidgets.Button(description="reconnect-ok")
    ws.send.reset_mock()

    with caplog.at_level(logging.WARNING, logger="solara.server.kernel"):
        solara_msg = _make_comm_open_msg(
            kernel,
            {"comm_id": "solara-ctrl-1", "target_name": "solara.control", "data": {}},
        )
        assert process_kernel_messages(kernel, solara_msg) is True

        widget_ctrl_msg = _make_comm_open_msg(
            kernel,
            {"comm_id": "widget-ctrl-1", "target_name": "jupyter.widget.control", "data": {}},
            metadata={"version": "1.0.0"},
        )
        assert process_kernel_messages(kernel, widget_ctrl_msg) is True

        req_msg = kernel.session.msg("comm_msg", content={"comm_id": "widget-ctrl-1", "data": {"method": "request_states"}})
        req_msg["channel"] = "shell"
        assert process_kernel_messages(kernel, req_msg) is True

    assert "solara-ctrl-1" in kernel.comm_manager.comms  # type: ignore
    assert "widget-ctrl-1" in kernel.comm_manager.comms  # type: ignore
    assert caplog.records == []

    updates = [m for m in _sent_messages(ws) if m["header"]["msg_type"] == "comm_msg" and m["content"]["data"].get("method") == "update_states"]
    assert len(updates) == 1
    assert updates[0]["content"]["comm_id"] == "widget-ctrl-1"
    states = updates[0]["content"]["data"]["states"]
    assert btn.model_id in states
    assert states[btn.model_id]["state"]["description"] == "reconnect-ok"


def test_widget_control_comm_is_isolated_per_session(no_kernel_context):
    ws_a, ws_b = Mock(), Mock()
    ctx_a = solara.server.kernel_context.initialize_virtual_kernel("sess-ctrl-a", "kern-ctrl-a", ws_a)
    ctx_b = solara.server.kernel_context.initialize_virtual_kernel("sess-ctrl-b", "kern-ctrl-b", ws_b)
    try:
        with ctx_a:
            btn_a = ipywidgets.Button(description="session-a-secret")
            open_a = _make_comm_open_msg(
                ctx_a.kernel,
                {"comm_id": "ctrl-a", "target_name": "jupyter.widget.control", "data": {}},
                metadata={"version": "1.0.0"},
            )
            assert process_kernel_messages(ctx_a.kernel, open_a) is True

        with ctx_b:
            ipywidgets.Button(description="session-b-data")
            open_b = _make_comm_open_msg(
                ctx_b.kernel,
                {"comm_id": "ctrl-b", "target_name": "jupyter.widget.control", "data": {}},
                metadata={"version": "1.0.0"},
            )
            assert process_kernel_messages(ctx_b.kernel, open_b) is True
            req_b = ctx_b.kernel.session.msg("comm_msg", content={"comm_id": "ctrl-b", "data": {"method": "request_states"}})
            req_b["channel"] = "shell"
            assert process_kernel_messages(ctx_b.kernel, req_b) is True

        ws_a.send.reset_mock()
        ws_b.send.reset_mock()

        with ctx_a:
            req_a = ctx_a.kernel.session.msg("comm_msg", content={"comm_id": "ctrl-a", "data": {"method": "request_states"}})
            req_a["channel"] = "shell"
            assert process_kernel_messages(ctx_a.kernel, req_a) is True

        # Session B must never receive Session A's widget states
        assert ws_b.send.call_args_list == []

        # Session A must receive its own widget states on its own comm id
        updates_a = [m for m in _sent_messages(ws_a) if m["header"]["msg_type"] == "comm_msg" and m["content"]["data"].get("method") == "update_states"]
        assert len(updates_a) == 1
        assert updates_a[0]["content"]["comm_id"] == "ctrl-a"
        states_a = updates_a[0]["content"]["data"]["states"]
        assert btn_a.model_id in states_a
        assert states_a[btn_a.model_id]["state"]["description"] == "session-a-secret"

        # Even if Session B opens a new control comm without sending request_states first,
        # Session A's reply must still carry Session A's comm id.
        with ctx_b:
            open_b2 = _make_comm_open_msg(
                ctx_b.kernel,
                {"comm_id": "ctrl-b-2", "target_name": "jupyter.widget.control", "data": {}},
                metadata={"version": "1.0.0"},
            )
            assert process_kernel_messages(ctx_b.kernel, open_b2) is True

        ws_a.send.reset_mock()
        ws_b.send.reset_mock()

        with ctx_a:
            req_a2 = ctx_a.kernel.session.msg("comm_msg", content={"comm_id": "ctrl-a", "data": {"method": "request_states"}})
            req_a2["channel"] = "shell"
            assert process_kernel_messages(ctx_a.kernel, req_a2) is True

        assert ws_b.send.call_args_list == []
        updates_a2 = [m for m in _sent_messages(ws_a) if m["header"]["msg_type"] == "comm_msg" and m["content"]["data"].get("method") == "update_states"]
        assert len(updates_a2) == 1
        assert updates_a2[0]["content"]["comm_id"] == "ctrl-a"
    finally:
        for live_context in list(solara.server.kernel_context.contexts.values()):
            live_context.close()


def test_extra_allowed_targets_setting(virtual_context, monkeypatch):
    context, _ws = virtual_context
    kernel = context.kernel
    opened: List[str] = []
    kernel.comm_manager.register_target("custom.target", lambda comm, msg: opened.append(comm.comm_id))

    # Verify SOLARA_ALLOWED_COMM_TARGETS is read from the real environment into settings.main
    env = {**os.environ, "SOLARA_ALLOWED_COMM_TARGETS": " custom.target , , jupyter.widget "}
    output = subprocess.check_output(
        [
            sys.executable,
            "-c",
            (
                "import json, solara.server.settings, solara.server.kernel; "
                "print(json.dumps({"
                "'list': solara.server.settings.main.allowed_comm_target_list(), "
                "'allowed': sorted(solara.server.kernel.get_allowed_comm_targets())"
                "}))"
            ),
        ],
        env=env,
        text=True,
    )
    parsed = json.loads(output.strip().splitlines()[-1])
    assert parsed["list"] == ["custom.target", "jupyter.widget"]
    assert parsed["allowed"] == ["custom.target", "jupyter.widget", "jupyter.widget.control", "solara.control"]

    monkeypatch.setattr(solara.server.settings.main, "allowed_comm_targets", " custom.target , jupyter.widget ")

    custom_msg = _make_comm_open_msg(
        kernel,
        {"comm_id": "custom-1", "target_name": "custom.target", "data": {}},
    )
    assert process_kernel_messages(kernel, custom_msg) is True
    assert opened == ["custom-1"]
    assert "custom-1" in kernel.comm_manager.comms  # type: ignore

    # Built-in targets remain allowed alongside extra targets
    solara_msg = _make_comm_open_msg(
        kernel,
        {"comm_id": "solara-ctrl-2", "target_name": "solara.control", "data": {}},
    )
    assert process_kernel_messages(kernel, solara_msg) is True
    assert "solara-ctrl-2" in kernel.comm_manager.comms  # type: ignore

    # Opting into jupyter.widget allows browser-initiated widget creation
    widget_msg = _make_comm_open_msg(
        kernel,
        _button_comm_open_content("allowed-button"),
        metadata={"version": ipywidgets._version.__protocol_version__},
    )
    assert process_kernel_messages(kernel, widget_msg) is True
    assert "allowed-button" in context.widgets
    assert isinstance(context.widgets["allowed-button"], ipywidgets.Button)


def test_malformed_and_invalid_comm_id_is_refused(virtual_context, caplog):
    context, ws = virtual_context
    kernel = context.kernel
    malformed_contents: List[Any] = [
        None,
        ["solara.control"],
        "solara.control",
        {},
        {"comm_id": "m1"},
        {"comm_id": "m2", "target_name": ""},
        {"comm_id": "m3", "target_name": None},
        {"comm_id": "m4", "target_name": 123},
        {"comm_id": "m5", "target_name": ["solara.control"]},
        {"comm_id": "m6", "target_name": {"nested": "unhashable"}},
        # Allowed target with missing, non-string, or unhashable comm_id must be dropped safely
        {"target_name": "solara.control"},
        {"comm_id": None, "target_name": "solara.control"},
        {"comm_id": 123, "target_name": "solara.control"},
        {"comm_id": ["unhashable"], "target_name": "solara.control"},
        {"comm_id": {"unhashable": 1}, "target_name": "solara.control"},
    ]

    with caplog.at_level(logging.WARNING, logger="solara.server.kernel"):
        for content in malformed_contents:
            msg = _make_comm_open_msg(kernel, content)
            assert process_kernel_messages(kernel, msg) is True
        # Also verify direct comm_open call with non-dict message does not raise
        kernel.comm_manager.comm_open(kernel.shell_stream, None, None)

    assert len(kernel.comm_manager.comms) == 0  # type: ignore
    assert len(caplog.records) == len(malformed_contents) + 1
    for record in caplog.records:
        assert record.msg == "Dropped comm_open for target=%s comm_id=%s model_module=%s model_name=%s"

    # Only refused messages with a string comm_id get a comm_close reply
    closed_ids = [m["content"]["comm_id"] for m in _sent_messages(ws) if m["header"]["msg_type"] == "comm_close"]
    assert closed_ids == ["m1", "m2", "m3", "m4", "m5", "m6"]


def test_huge_comm_open_log_is_truncated_and_skips_when_disabled(virtual_context, caplog, monkeypatch):
    context, ws = virtual_context
    kernel = context.kernel
    huge_target = "x" * 20_000
    huge_comm_id = "c" * 20_000
    huge_module = "m" * 20_000
    huge_name = "n" * 20_000
    msg = _make_comm_open_msg(
        kernel,
        {
            "comm_id": huge_comm_id,
            "target_name": huge_target,
            "data": {
                "state": {
                    "_model_module": huge_module,
                    "_model_name": huge_name,
                    "secret_blob": "DO_NOT_LOG_" + ("A" * 50_000),
                },
                **{f"extra_{i}": "B" * 1000 for i in range(100)},
            },
        },
    )

    with caplog.at_level(logging.WARNING, logger="solara.server.kernel"):
        assert process_kernel_messages(kernel, msg) is True

    assert huge_comm_id not in kernel.comm_manager.comms  # type: ignore
    # Oversized comm_id must not be echoed back in a comm_close reply
    assert [m for m in _sent_messages(ws) if m["header"]["msg_type"] == "comm_close"] == []
    assert len(caplog.records) == 1
    message = caplog.records[0].getMessage()
    assert len(message) < 1200
    assert "DO_NOT_LOG_" not in message
    assert "extra_0" not in message

    # Very long integer as target_name and comm_id logs only <int>, not its digits
    caplog.clear()
    huge_int = int("9" * 4000)
    int_msg = _make_comm_open_msg(kernel, {"comm_id": huge_int, "target_name": huge_int, "data": {}})
    with caplog.at_level(logging.WARNING, logger="solara.server.kernel"):
        assert process_kernel_messages(kernel, int_msg) is True
    assert len(caplog.records) == 1
    int_log = caplog.records[0].getMessage()
    assert len(int_log) < 200
    assert "target=<int>" in int_log
    assert "comm_id=<int>" in int_log
    assert "999999" not in int_log

    # When warnings are disabled, formatting is skipped completely
    import solara.server.kernel as kernel_mod

    formatter = Mock(side_effect=AssertionError("should not format when WARNING is disabled"))
    monkeypatch.setattr(kernel_mod, "_format_log_value", formatter)
    with caplog.at_level(logging.ERROR, logger="solara.server.kernel"):
        assert process_kernel_messages(kernel, msg) is True
    formatter.assert_not_called()


def test_widget_control_comm_large_version_error_is_bounded(virtual_context, caplog):
    context, _ws = virtual_context
    kernel = context.kernel
    large_version = {f"k{i}": "V" * 1000 for i in range(50)}
    msg = _make_comm_open_msg(
        kernel,
        {"comm_id": "ctrl-bad-ver", "target_name": "jupyter.widget.control", "data": {}},
        metadata={"version": large_version},
    )

    with caplog.at_level(logging.ERROR):
        assert process_kernel_messages(kernel, msg) is True

    assert "ctrl-bad-ver" not in kernel.comm_manager.comms  # type: ignore
    error_records = [r for r in caplog.records if r.exc_info and isinstance(r.exc_info[1], ValueError)]
    assert len(error_records) == 1
    exc_text = str(error_records[0].exc_info[1])
    assert len(exc_text) < 200
    assert "<dict>" in exc_text
    assert "VVVVVV" not in exc_text


def test_python_created_widget_works_under_default_allowlist(virtual_context):
    context, _ws = virtual_context
    btn = ipywidgets.Button(description="from-python")
    assert btn.model_id in context.widgets
    assert btn.model_id in context.kernel.comm_manager.comms  # type: ignore


def test_shell_handler_also_refuses_disallowed_target(virtual_context, caplog):
    context, ws = virtual_context
    kernel = context.kernel
    msg = _make_comm_open_msg(
        kernel,
        _button_comm_open_content("via-shell-handler"),
        metadata={"version": ipywidgets._version.__protocol_version__},
    )
    with caplog.at_level(logging.WARNING, logger="solara.server.kernel"):
        kernel.shell_handlers["comm_open"](kernel.shell_stream, None, msg)

    assert "via-shell-handler" not in context.widgets
    assert "via-shell-handler" not in kernel.comm_manager.comms  # type: ignore
    assert len(caplog.records) == 1
    comm_closes = [m for m in _sent_messages(ws) if m["header"]["msg_type"] == "comm_close"]
    assert len(comm_closes) == 1
    assert comm_closes[0]["content"] == {"comm_id": "via-shell-handler", "data": {}}


@pytest.mark.asyncio
async def test_app_loop_refuses_widget_comm_open(no_kernel_context, caplog):
    # Both the Starlette and Flask servers pass websocket messages into server.app_loop.
    class FakeWebsocket(websocket.WebsocketWrapper):
        def __init__(self, messages: List[Union[str, bytes]]) -> None:
            self._messages = list(messages)
            self.sent: List[Union[str, bytes]] = []

        def send_text(self, data: str) -> None:
            self.sent.append(data)

        def send_bytes(self, data: bytes) -> None:
            self.sent.append(data)

        def close(self) -> None:
            pass

        async def receive(self) -> Union[str, bytes]:
            if self._messages:
                return self._messages.pop(0)
            raise websocket.WebSocketDisconnect()

    comm_id = "ws-browser-button"
    wire_msg = json.dumps(
        {
            "header": {"msg_id": "m1", "msg_type": "comm_open", "username": "", "session": "s1", "version": "5.3"},
            "parent_header": {},
            "metadata": {"version": ipywidgets._version.__protocol_version__},
            "content": _button_comm_open_content(comm_id),
            "channel": "shell",
        }
    )
    ws = FakeWebsocket([wire_msg])
    try:
        with caplog.at_level(logging.WARNING, logger="solara.server.kernel"):
            await server.app_loop(
                ws,
                cookies={},
                headers={},
                session_id="session-app-loop",
                kernel_id="kernel-app-loop",
                page_id="page-1",
            )
        context = solara.server.kernel_context.contexts["kernel-app-loop"]
        assert comm_id not in context.widgets
        assert comm_id not in context.kernel.comm_manager.comms  # type: ignore
        assert len(caplog.records) == 1
        assert "jupyter.widget" in caplog.records[0].getMessage()
        sent_msgs = [json.loads(m) for m in ws.sent if isinstance(m, str)]
        comm_closes = [m for m in sent_msgs if m["header"]["msg_type"] == "comm_close"]
        assert len(comm_closes) == 1
        assert comm_closes[0]["content"] == {"comm_id": comm_id, "data": {}}
    finally:
        for live_context in list(solara.server.kernel_context.contexts.values()):
            live_context.close()
