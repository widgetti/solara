import hashlib

from playwright.sync_api import Page, expect


def test_style_mount_dedup_refcount_and_unmount(solara_test, page_session: Page):
    import solara

    css = ".solara-style-refcount-target { color: rgb(255, 0, 0) !important; }"
    css_hash = hashlib.sha256(css.encode("utf-8")).hexdigest()
    style_id = f"solara-style-{css_hash}"

    @solara.component
    def Page():
        show_a, set_show_a = solara.use_state(True)
        show_b, set_show_b = solara.use_state(True)
        with solara.Column():
            if show_a:
                solara.Style(css)
            if show_b:
                solara.Style(css)
            solara.Text("Styled Target", classes=["solara-style-refcount-target"])
            solara.Button("Toggle A", on_click=lambda: set_show_a(not show_a))
            solara.Button("Toggle B", on_click=lambda: set_show_b(not show_b))

    solara.display(Page())

    target = page_session.locator(".solara-style-refcount-target")
    expect(target).to_have_css("color", "rgb(255, 0, 0)")
    # Two simultaneous Style components with identical CSS share one <style> tag in <head>
    assert page_session.evaluate("(id) => document.querySelectorAll('style#' + id).length", style_id) == 1

    # Unmounting A keeps the style active because B is still mounted
    page_session.locator("button:has-text('Toggle A')").click()
    page_session.wait_for_timeout(150)
    expect(target).to_have_css("color", "rgb(255, 0, 0)")
    assert page_session.evaluate("(id) => document.querySelectorAll('style#' + id).length", style_id) == 1

    # Unmounting B drops refcount to 0 and removes the <style> element
    page_session.locator("button:has-text('Toggle B')").click()
    expect(target).not_to_have_css("color", "rgb(255, 0, 0)")
    assert page_session.evaluate("(id) => document.querySelectorAll('style#' + id).length", style_id) == 0

    # Re-mounting A re-inserts the <style> element cleanly
    page_session.locator("button:has-text('Toggle A')").click()
    expect(target).to_have_css("color", "rgb(255, 0, 0)")
    assert page_session.evaluate("(id) => document.querySelectorAll('style#' + id).length", style_id) == 1


def test_style_dynamic_update_and_script_tag_escaping(solara_test, page_session: Page):
    import solara

    css_green = "/* </script></style> */\n.solara-style-dyn-target { color: rgb(0, 128, 0) !important; }"
    css_blue = ".solara-style-dyn-target { color: rgb(0, 0, 255) !important; }"
    green_id = f"solara-style-{hashlib.sha256(css_green.encode('utf-8')).hexdigest()}"
    blue_id = f"solara-style-{hashlib.sha256(css_blue.encode('utf-8')).hexdigest()}"

    @solara.component
    def Page():
        use_blue, set_use_blue = solara.use_state(False)
        with solara.Column():
            solara.Style(css_blue if use_blue else css_green)
            solara.Text("Dynamic Target", classes=["solara-style-dyn-target"])
            solara.Button("Switch Color", on_click=lambda: set_use_blue(not use_blue))

    solara.display(Page())

    target = page_session.locator(".solara-style-dyn-target")
    expect(target).to_have_css("color", "rgb(0, 128, 0)")
    assert page_session.evaluate("(id) => document.querySelectorAll('style#' + id).length", green_id) == 1
    assert page_session.evaluate("(id) => document.querySelectorAll('style#' + id).length", blue_id) == 0

    page_session.locator("button:has-text('Switch Color')").click()
    expect(target).to_have_css("color", "rgb(0, 0, 255)")
    assert page_session.evaluate("(id) => document.querySelectorAll('style#' + id).length", green_id) == 0
    assert page_session.evaluate("(id) => document.querySelectorAll('style#' + id).length", blue_id) == 1
