import contextlib
import sys
import time
from pathlib import Path
from typing import Optional

import playwright.sync_api

import solara
import solara.server.kernel_context

HERE = Path(__file__).parent


set_value = None
context: Optional["solara.server.kernel_context.VirtualKernelContext"] = None


@solara.component
def Page():
    global set_value, app_context
    value, set_value = solara.use_state(0)
    assert set_value is not None
    context = solara.server.kernel_context.get_current_context()
    assert context is not None
    solara.Text(f"Value {value}")

    def disconnect():
        assert len(context.kernel.session.websockets) == 1
        list(context.kernel.session.websockets)[0].close()

    solara.Button("Disconnect", on_click=disconnect)
    solara.Button("Increment", on_click=lambda: set_value(value + 1))

    def disconnect_and_change():
        assert len(context.kernel.session.websockets) == 1
        list(context.kernel.session.websockets)[0].close()
        set_value(100)

    solara.Button("Disconnect and change", on_click=disconnect_and_change)


def test_reconnect_simple(browser: playwright.sync_api.Browser, page_session: playwright.sync_api.Page, solara_server, solara_app, extra_include_path):
    with extra_include_path(HERE), solara_app("reconnect_test:Page"):
        page_session.goto(solara_server.base_url)
        page_session.locator("text=Value 0").wait_for()
        page_session.locator("text=Increment").click()
        page_session.locator("text=Value 1").wait_for()
        assert len(solara.server.kernel_context.contexts) == 1
        context = list(solara.server.kernel_context.contexts.values())[0]
        assert len(context.kernel.session.websockets) == 1
        ws = list(context.kernel.session.websockets)[0]
        page_session.locator("text=Disconnect").nth(0).click()
        n = 0
        # we wait till the current websocket is not connected anymore, and a different one is connected
        while not (ws not in context.kernel.session.websockets and len(context.kernel.session.websockets) == 1):
            page_session.wait_for_timeout(100)
            n += 1
            if n > 50:
                raise RuntimeError("Timeout waiting for reconnected websocket")
        page_session.locator("text=Value 1").wait_for()
        page_session.locator("text=Increment").click()
        page_session.locator("text=Value 2").wait_for()
        # we should not have created a new context
        assert len(solara.server.kernel_context.contexts) == 1
        page_session.goto("about:blank")
        assert context.closed_event.wait(10)


def test_reconnect_fail(browser: playwright.sync_api.Browser, page_session: playwright.sync_api.Page, solara_server, solara_app, extra_include_path):
    with extra_include_path(HERE), solara_app("reconnect_test:Page"):
        # import reconnect_test as module

        page_session.goto(solara_server.base_url)
        page_session.locator("text=Value 0").wait_for()
        page_session.locator("text=Increment").click()
        page_session.locator("text=Value 1").wait_for()
        cull_timeout_previous = solara.server.settings.kernel.cull_timeout
        context = None
        try:
            solara.server.settings.kernel.cull_timeout = "0s"
            assert len(solara.server.kernel_context.contexts) == 1
            context = list(solara.server.kernel_context.contexts.values())[0]
            assert len(context.kernel.session.websockets) == 1
            page_session.locator("text=Disconnect").nth(0).click()
            page_session.locator("text=Could not restore session").wait_for()
            n = 0
            # we wait till the all contexts are closed
            while len(solara.server.kernel_context.contexts):
                page_session.wait_for_timeout(100)
                n += 1
                if n > 50:
                    raise RuntimeError("Timeout waiting for kernel shutdown")

        finally:
            page_session.goto("about:blank")
            if context is not None:
                assert context.closed_event.wait(10)
            solara.server.settings.kernel.cull_timeout = cull_timeout_previous


def test_reconnect_and_update(browser: playwright.sync_api.Browser, page_session: playwright.sync_api.Page, solara_server, solara_app, extra_include_path):
    with extra_include_path(HERE), solara_app("reconnect_test:Page"):
        page_session.goto(solara_server.base_url)
        page_session.locator("text=Value 0").wait_for()
        page_session.locator("text=Increment").click()
        page_session.locator("text=Value 1").wait_for()

        assert len(solara.server.kernel_context.contexts) == 1
        context = list(solara.server.kernel_context.contexts.values())[0]

        # this will mutate when disconnected, testing the update functionality on reconnect
        page_session.locator("text=Disconnect and change").click()
        page_session.locator("text=Value 100").wait_for()
        page_session.goto("about:blank")
        assert context.closed_event.wait(10)


def test_reconnect_moves_the_kernel_to_the_new_event_loop(
    browser: playwright.sync_api.Browser, page_session: playwright.sync_api.Page, solara_server, solara_app, extra_include_path
):
    # Each websocket runs on an event loop of its own, which closes with it. After a reconnect,
    # work that another thread schedules onto the kernel's loop (such as a pub/sub listener that
    # pushes an update into every open page) must still reach the page.
    with extra_include_path(HERE), solara_app("reconnect_test:Page"):
        page_session.goto(solara_server.base_url)
        page_session.locator("text=Value 0").wait_for()
        assert len(solara.server.kernel_context.contexts) == 1
        context = list(solara.server.kernel_context.contexts.values())[0]
        first_loop = context.event_loop
        ws = list(context.kernel.session.websockets)[0]
        page_session.locator("text=Disconnect").nth(0).click()
        n = 0
        while not (ws not in context.kernel.session.websockets and len(context.kernel.session.websockets) == 1):
            page_session.wait_for_timeout(100)
            n += 1
            if n > 50:
                raise RuntimeError("Timeout waiting for reconnected websocket")
        assert context.event_loop is not first_loop
        # the app runs as the module "reconnect_test", not as this test module
        app_set_value = sys.modules["reconnect_test"].set_value

        def set_value_in_kernel():
            with context:
                app_set_value(42)

        context.event_loop.call_soon_threadsafe(set_value_in_kernel)
        page_session.locator("text=Value 42").wait_for()
        page_session.goto("about:blank")
        assert context.closed_event.wait(10)


# Breaks the connection around the first widget update that is sent after window.armed is set:
#  * "update": the update is lost, the server never sees it.
#  * "reply": the server gets the update, but the browser never sees the reply.
#  * "late": like "reply", but we reconnect before the server is done, and it replies on the new connection.
# For the first two, the server is then out of reach for a second.
break_connection_script = """
(() => {
    const NativeWebSocket = window.WebSocket;
    let unreachableUntil = 0;
    window.armed = null;
    window.lost = false;
    window.traffic = [];
    const updates = {};
    const decode = (data) => typeof data === 'string' ? data : new TextDecoder().decode(data);
    window.WebSocket = class extends NativeWebSocket {
        constructor(url, ...args) {
            super(performance.now() < unreachableUntil ? 'ws://127.0.0.1:9/' : url, ...args);
            this.addEventListener('message', (event) => {
                if (this.deaf) {
                    event.stopImmediatePropagation();
                    return;
                }
                const text = decode(event.data);
                if (/"execution_state": ?"idle"/.test(text)) {
                    Object.keys(updates).filter((id) => text.includes(id)).forEach((id) => window.traffic.push(`idle ${updates[id]}`));
                }
            });
        }
        breakConnection(duration = 1000) {
            unreachableUntil = performance.now() + duration;
            this.close();
        }
        send(data) {
            const text = decode(data);
            const value = /"v_model": ?"(\\w*)"|"modelValue": ?"(\\w*)"/.exec(text);
            if (value && /"method": ?"update"/.test(text)) {
                const id = /"msg_id": ?"([^"]+)"/.exec(text)[1];
                updates[id] = value[1] || value[2];
                window.traffic.push(`send ${updates[id]}`);
            }
            if (window.armed && /"method": ?"update"/.test(text)) {
                const mode = window.armed;
                window.armed = null;
                window.lost = true;
                this.deaf = true;
                if (mode === 'update') {
                    this.breakConnection();
                    return;
                }
                setTimeout(() => this.breakConnection(mode === 'late' ? 0 : 1000), 500);
            }
            super.send(data);
        }
    };
    window.breakConnection = () => solara.debug.ws().breakConnection();
})();
"""


@solara.component
def TextPage(delay=0.0):
    text, set_text = solara.use_state("")

    def on_value(value):
        if value in ("a", "ab"):
            time.sleep(delay)
        set_text(value)

    solara.InputText("name", value=text, on_value=on_value, continuous_update=True)
    solara.Text(f"server has [{text}]")


@solara.component
def SlowTextPage():
    TextPage(delay=4)


@solara.component
def SlowBufferedPage():
    text, set_text = solara.use_state("")
    seen, set_seen = solara.use_state("")

    def on_value(value):
        if value == "a":
            set_seen(value)
        if value == "ab":
            time.sleep(5)
        set_text(value)

    solara.InputText("name", value=text, on_value=on_value, continuous_update=True)
    solara.Text(f"server has [{text}]")
    solara.Text(f"seen [{seen}]")


@solara.component_vue("reconnect_report_shown.vue")
def ReportShown(shown=False, on_shown=None):
    pass


@solara.component
def ReportShownPage():
    opened, set_opened = solara.use_state(False)
    shown, set_shown = solara.use_state(False)
    solara.Button("Open", on_click=lambda: set_opened(True))
    if shown:
        solara.Text("content")
    elif opened:
        ReportShown(shown=False, on_shown=set_shown)


@contextlib.contextmanager
def fresh_page(page_session: playwright.sync_api.Page):
    # an init script cannot be removed, so do not add it to the page that all tests share
    page = page_session.context.new_page()
    page.set_default_timeout(15_000)
    log = []
    page.on("console", lambda message: log.append(message.text))
    try:
        page.add_init_script(break_connection_script)
        yield page
        # ipywidgets complains when it gets more replies than it sent updates
        assert not [line for line in log if "message throttle" in line]
    finally:
        try:
            contexts = list(solara.server.kernel_context.contexts.values())
            page.goto("about:blank")
            for context in contexts:
                assert context.closed_event.wait(10)
        finally:
            page.close()


def track_resync(page: playwright.sync_api.Page):
    page.evaluate(
        """() => {
        const manager = solara.debug.widgetManager();
        const fetchAll = manager.fetchAll;
        window.resynced = false;
        manager.fetchAll = async function() {
            await fetchAll.call(this);
            window.resynced = true;
        };
    }"""
    )


def wait_for_reconnect(page: playwright.sync_api.Page):
    # the state of the server is applied after we are connected, and would overwrite what we type before that
    page.wait_for_function("window.resynced && solara.debug.reconnectCount === 1 && solara.debug.connectionStatus === 'connected'")


def test_reconnect_widget_update_lost(page_session: playwright.sync_api.Page, solara_server, solara_app, extra_include_path):
    # ipywidgets holds back all updates of a widget until the reply on the previous one. If that never
    # comes, the widget should not be blocked for the rest of the life of the page.
    with extra_include_path(HERE), solara_app("reconnect_test:TextPage"), fresh_page(page_session) as page:
        page.goto(solara_server.base_url)
        page.locator("text=server has []").wait_for()
        track_resync(page)
        page.evaluate("window.armed = 'update'")
        page.locator("input").press_sequentially("a")
        page.wait_for_function("window.lost")
        wait_for_reconnect(page)
        # the update is lost, so the page shows what the server has
        playwright.sync_api.expect(page.locator("input")).to_have_value("")
        page.locator("input").press_sequentially("bcd")
        page.locator("text=server has [bcd]").wait_for()


def test_reconnect_widget_reply_lost(page_session: playwright.sync_api.Page, solara_server, solara_app, extra_include_path):
    with extra_include_path(HERE), solara_app("reconnect_test:TextPage"), fresh_page(page_session) as page:
        page.goto(solara_server.base_url)
        page.locator("text=server has []").wait_for()
        track_resync(page)
        page.evaluate("window.armed = 'reply'")
        # b waits for the reply on a, so it is not sent when the connection breaks
        page.locator("input").press_sequentially("ab")
        page.wait_for_function("window.lost")
        wait_for_reconnect(page)
        page.locator("text=server has [ab]").wait_for()
        playwright.sync_api.expect(page.locator("input")).to_have_value("ab")
        page.locator("input").press("End")  # the reconnect can move the cursor
        page.locator("input").press_sequentially("cd")
        page.locator("text=server has [abcd]").wait_for()


def test_reconnect_widget_reply_late(page_session: playwright.sync_api.Page, solara_server, solara_app, extra_include_path):
    # The server handles a when we reconnect, and then ab. Together that takes longer than we wait for the
    # server to tell us that the app is still running, which should not make us give up on it.
    with extra_include_path(HERE), solara_app("reconnect_test:SlowTextPage"), fresh_page(page_session) as page:
        page.goto(solara_server.base_url)
        page.locator("text=server has []").wait_for()
        track_resync(page)
        page.evaluate("window.armed = 'late'")
        page.locator("input").press_sequentially("ab")
        page.wait_for_function("window.lost")
        wait_for_reconnect(page)
        page.locator("text=server has [ab]").wait_for()
        page.locator("input").press("End")  # the reconnect can move the cursor
        page.locator("input").press_sequentially("cd")
        page.locator("text=server has [abcd]").wait_for()


def test_reconnect_slow_buffered_update_does_not_block_resync(page_session: playwright.sync_api.Page, solara_server, solara_app, extra_include_path):
    with extra_include_path(HERE), solara_app("reconnect_test:SlowBufferedPage"), fresh_page(page_session) as page:
        page.goto(solara_server.base_url)
        page.locator("text=server has []").wait_for()
        track_resync(page)
        page.evaluate("window.armed = 'reply'")
        page.locator("input").press_sequentially("ab")
        page.wait_for_function("window.lost")
        wait_for_reconnect(page)
        page.locator("text=server has [ab]").wait_for()
        # this changed when the browser could not see it, so only the resync can show it
        page.locator("text=seen [a]").wait_for()


def test_reconnect_widget_update_while_disconnected(page_session: playwright.sync_api.Page, solara_server, solara_app, extra_include_path):
    # these updates are not lost, they are sent after the reconnect
    with extra_include_path(HERE), solara_app("reconnect_test:TextPage"), fresh_page(page_session) as page:
        page.goto(solara_server.base_url)
        page.locator("text=server has []").wait_for()
        track_resync(page)
        page.evaluate("window.breakConnection()")
        page.wait_for_function("solara.debug.connectionStatus !== 'connected'")
        page.locator("input").press_sequentially("abc")
        wait_for_reconnect(page)
        page.locator("text=server has [abc]").wait_for()
        # the update that was queued is not lost, so the widget should wait for its reply
        assert page.evaluate("window.traffic").index("idle a") < page.evaluate("window.traffic").index("send abc")
        page.locator("input").press("End")  # the reconnect can move the cursor
        page.locator("input").press_sequentially("d")
        page.locator("text=server has [abcd]").wait_for()


def test_reconnect_vue_template_can_repeat_lost_update(page_session: playwright.sync_api.Page, solara_server, solara_app, extra_include_path):
    # after a reconnect the server state wins, a template can watch for that and set its value again
    with extra_include_path(HERE), solara_app("reconnect_test:ReportShownPage"), fresh_page(page_session) as page:
        page.goto(solara_server.base_url)
        page.locator("text=Open").wait_for()
        track_resync(page)
        page.evaluate("window.armed = 'update'")
        page.locator("text=Open").click()
        page.wait_for_function("window.lost")
        wait_for_reconnect(page)
        page.locator("text=content").wait_for()
