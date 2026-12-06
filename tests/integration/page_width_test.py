import playwright.sync_api

import solara


def test_wide_content_scrolls_instead_of_widening_page(solara_test, page_session: playwright.sync_api.Page):
    # On Vue 3 the v-app is mounted inside div#app (a flex container), and with min-width: auto
    # content wider than the viewport made the whole page wider, even inside a scroll container.
    wide = solara.Div(style={"width": "5000px", "height": "20px"})
    solara.display(solara.Div(children=[wide], style={"overflow-x": "auto"}, classes=["wide-scroll-container"]))

    container = page_session.locator(".wide-scroll-container")
    container.wait_for()
    widths = page_session.evaluate(
        """() => ({
            viewport: window.innerWidth,
            page: document.documentElement.scrollWidth,
            container: document.querySelector('.wide-scroll-container').getBoundingClientRect().width,
        })"""
    )
    assert widths["page"] <= widths["viewport"], widths
    assert widths["container"] <= widths["viewport"], widths
