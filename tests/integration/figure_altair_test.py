import os
import time

import playwright.sync_api
import pytest

import solara


def test_altair_draws_while_spec_keeps_changing(solara_test, page_session: playwright.sync_api.Page):
    import altair as alt

    value = solara.reactive(0)

    @solara.component
    def Chart():
        solara.FigureAltair(alt.Chart(alt.Data(values=[{"x": value.value}])).mark_point().encode(x="x:Q"))

    solara.display(Chart())
    try:
        page_session.locator(".vega-embed canvas").wait_for(timeout=60_000)
    except playwright.sync_api.TimeoutError:
        if os.environ.get("CI"):
            # vega loads from jsdelivr, which is unreliable from CI runners (see cdn_test.py)
            pytest.skip("timed out waiting for vega; jsdelivr is unreliable from CI runners")
        raise
    # Every draw replaces the chart's canvas, so count new canvases.
    page_session.evaluate("""() => {
        window.vegaDraws = 0;
        let last = document.querySelector(".vega-embed canvas");
        window.vegaDrawWatch = setInterval(() => {
            const canvas = document.querySelector(".vega-embed canvas");
            if (canvas && canvas !== last) {
                window.vegaDraws += 1;
                last = canvas;
            }
        }, 5);
    }""")
    # A new spec every 20 ms for a second, so the specs never pause for 100 ms.
    for i in range(1, 51):
        value.value = i
        time.sleep(0.02)
    draws = page_session.evaluate("() => { clearInterval(window.vegaDrawWatch); return window.vegaDraws; }")
    assert draws >= 3
