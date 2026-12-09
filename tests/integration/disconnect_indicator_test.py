from pathlib import Path

import playwright.sync_api

import solara

HERE = Path(__file__).parent


@solara.component
def Page():
    count, set_count = solara.use_state(0)
    solara.Text(f"Count {count}")
    solara.Button("Bump", on_click=lambda: set_count(count + 1))


def test_staged_disconnect_indicators(page_session: playwright.sync_api.Page, solara_server, solara_app, extra_include_path):
    with extra_include_path(HERE), solara_app("disconnect_indicator_test:Page"):
        page_session.goto(solara_server.base_url)
        page_session.locator("text=Count 0").wait_for()

        try:
            assert page_session.evaluate("() => [solara.disconnectSubtleDelayMs, solara.disconnectOverlayDelayMs]") == [1000, 5000]

            subtle = page_session.locator(".solara-disconnect-indicator")
            overlay_text = page_session.locator("text=Server disconnected")

            # Shorten delays for deterministic testing with generous CI timing margins.
            page_session.evaluate("() => { solara.disconnectSubtleDelayMs = 600; solara.disconnectOverlayDelayMs = 2000; }")

            # Stage 0 -> brief drop (< 600ms): nothing shown, timers cleared on reconnect.
            page_session.evaluate("() => { app.$data.connectionStatus = 'connecting'; }")
            page_session.wait_for_timeout(150)
            assert not subtle.is_visible()
            assert not overlay_text.is_visible()
            page_session.evaluate("() => { app.$data.connectionStatus = 'connected'; }")
            page_session.wait_for_timeout(700)
            assert not subtle.is_visible()
            assert not overlay_text.is_visible()

            # Stage 1 -> subtle indicator after 600ms, then Stage 2 -> full overlay after 2000ms.
            page_session.evaluate("() => { app.$data.connectionStatus = 'connecting'; }")
            page_session.wait_for_timeout(150)
            assert not subtle.is_visible()
            assert not overlay_text.is_visible()

            subtle.wait_for(state="visible", timeout=2000)
            assert page_session.locator(".solara-disconnect-pill").inner_text().strip() == "Reconnecting…"
            assert not overlay_text.is_visible()

            # Transitioning between non-connected states must not reset the timers.
            page_session.evaluate("() => { app.$data.connectionStatus = 'disconnected'; }")
            overlay_text.wait_for(state="visible", timeout=3500)
            assert not subtle.is_visible()

            # Reconnecting clears the overlay immediately.
            page_session.evaluate("() => { app.$data.connectionStatus = 'connected'; }")
            overlay_text.wait_for(state="hidden", timeout=1500)
            assert not subtle.is_visible()

            # Setting cancelAutoRefresh clears pending disconnect timers and hides the subtle indicator.
            page_session.evaluate("() => { app.$data.connectionStatus = 'connecting'; }")
            subtle.wait_for(state="visible", timeout=2000)
            page_session.evaluate("() => { app.$data.cancelAutoRefresh = true; }")
            subtle.wait_for(state="hidden", timeout=1500)
            page_session.wait_for_timeout(1600)
            assert not subtle.is_visible()
            assert not overlay_text.is_visible()
        finally:
            page_session.goto("about:blank")
