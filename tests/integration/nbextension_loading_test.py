from typing import List

import playwright.sync_api

import solara


@solara.component
def Page():
    solara.Text("Page is ready")


def test_widget_module_waits_for_its_nbextension(page_session: playwright.sync_api.Page, solara_server, solara_app):
    # An nbextension tells requirejs where its widget module is. If the page asks for the module
    # before that, it gets a 404 first, and only then finds the module.
    page = page_session.context.new_page()
    not_found: List[str] = []
    aborted: List[str] = []
    page.on("response", lambda response: not_found.append(response.url) if response.status == 404 else None)

    def respond_late(route: playwright.sync_api.Route):
        page.wait_for_timeout(1000)
        route.continue_()

    def fail(route: playwright.sync_api.Route):
        aborted.append(route.request.url)
        route.abort()

    try:
        page.route("**/nbextensions/jupyter-react/extension.js*", respond_late)
        # an extension that fails should not end the wait for the others
        page.route("**/nbextensions/jupyter-datawidgets/extension.js*", fail)
        with solara_app("tests.integration.nbextension_loading_test:Page"):
            with page.expect_response("**/nbextensions/jupyter-react/index.js*"):
                page.goto(solara_server.base_url)
            page.locator("text=Page is ready").wait_for()
            assert [url for url in not_found if "jupyter-react" in url] == []
            assert aborted
    finally:
        page.goto("about:blank")
        page.close()
