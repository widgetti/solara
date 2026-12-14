from playwright.sync_api import Page

import solara


def test_unmount_before_echarts_loads(solara_test, page_session: Page):
    visible = solara.reactive(True)

    @solara.component
    def Chart():
        if visible.value:
            solara.FigureEcharts(option={"series": [{"type": "pie", "data": [1]}]}, responsive=True)

    page_session.evaluate("""() => {
        window.chartErrors = [];
        window.addEventListener("unhandledrejection", event => window.chartErrors.push(String(event.reason)));
    }""")
    # Hold the library download until Vue has removed the chart.
    script = "**/echarts@*/dist/echarts.js"
    held = []
    page_session.route(script, lambda route: held.append(route), times=1)
    with page_session.expect_request(script):
        solara.display(Chart())

    visible.value = False
    page_session.locator(".solara-echarts").wait_for(state="detached")
    held[0].continue_()

    # A new chart must still render after the pending import finishes.
    visible.value = True
    page_session.locator(".solara-echarts canvas").wait_for()
    assert page_session.evaluate("window.chartErrors") == []
