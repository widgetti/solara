import hashlib

from playwright.sync_api import Page, expect


def test_style_mount_unmount_remount_and_sibling_cleanup(solara_test, page_session: Page):
    import solara

    css = ".solara-style-refcount-target { color: rgb(255, 0, 0) !important; }"
    css_hash = hashlib.sha256(css.encode("utf-8")).hexdigest()
    style_attr = f"solara-style-{css_hash}"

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
    page_session.wait_for_function("(k) => document.head.querySelectorAll('style[data-solara-style=\"' + k + '\"]').length === 2", arg=style_attr)

    # Unmounting A removes only A's stylesheet; B keeps the style active
    page_session.locator("button:has-text('Toggle A')").click()
    page_session.wait_for_function("(k) => document.head.querySelectorAll('style[data-solara-style=\"' + k + '\"]').length === 1", arg=style_attr)
    expect(target).to_have_css("color", "rgb(255, 0, 0)")

    # Unmounting B removes the last stylesheet and reverts the color
    page_session.locator("button:has-text('Toggle B')").click()
    page_session.wait_for_function("(k) => document.head.querySelectorAll('style[data-solara-style=\"' + k + '\"]').length === 0", arg=style_attr)
    expect(target).not_to_have_css("color", "rgb(255, 0, 0)")

    # Re-mounting A re-inserts the stylesheet cleanly
    page_session.locator("button:has-text('Toggle A')").click()
    expect(target).to_have_css("color", "rgb(255, 0, 0)")
    page_session.wait_for_function("(k) => document.head.querySelectorAll('style[data-solara-style=\"' + k + '\"]').length === 1", arg=style_attr)


def test_style_preserves_css_cascade_precedence(solara_test, page_session: Page):
    import solara

    css_red = ".solara-style-cascade-target { color: rgb(255, 0, 0) !important; }"
    css_blue = ".solara-style-cascade-target { color: rgb(0, 0, 255) !important; }"
    red_attr = f"solara-style-{hashlib.sha256(css_red.encode('utf-8')).hexdigest()}"

    @solara.component
    def Page():
        show_second_red, set_show_second_red = solara.use_state(True)
        with solara.Column():
            solara.Style(css_red)
            solara.Style(css_blue)
            if show_second_red:
                solara.Style(css_red)
            solara.Text("Cascade Target", classes=["solara-style-cascade-target"])
            solara.Button("Toggle Second Red", on_click=lambda: set_show_second_red(not show_second_red))

    solara.display(Page())

    target = page_session.locator(".solara-style-cascade-target")
    # Mount order red -> blue -> red must let the second red win
    expect(target).to_have_css("color", "rgb(255, 0, 0)")
    page_session.wait_for_function("(k) => document.head.querySelectorAll('style[data-solara-style=\"' + k + '\"]').length === 2", arg=red_attr)

    # Removing the second red leaves red -> blue, so blue must win
    page_session.locator("button:has-text('Toggle Second Red')").click()
    page_session.wait_for_function("(k) => document.head.querySelectorAll('style[data-solara-style=\"' + k + '\"]').length === 1", arg=red_attr)
    expect(target).to_have_css("color", "rgb(0, 0, 255)")


def test_style_dynamic_update_and_script_tag_escaping(solara_test, page_session: Page):
    import solara

    css_green = "/* </script></style> */\n.solara-style-dyn-target { color: rgb(0, 128, 0) !important; }"
    css_blue = ".solara-style-dyn-target { color: rgb(0, 0, 255) !important; }"
    green_attr = f"solara-style-{hashlib.sha256(css_green.encode('utf-8')).hexdigest()}"
    blue_attr = f"solara-style-{hashlib.sha256(css_blue.encode('utf-8')).hexdigest()}"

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
    page_session.wait_for_function("(k) => document.head.querySelectorAll('style[data-solara-style=\"' + k + '\"]').length === 1", arg=green_attr)
    assert page_session.evaluate("(k) => document.head.querySelectorAll('style[data-solara-style=\"' + k + '\"]').length", blue_attr) == 0

    page_session.locator("button:has-text('Switch Color')").click()
    expect(target).to_have_css("color", "rgb(0, 0, 255)")
    page_session.wait_for_function("(k) => document.head.querySelectorAll('style[data-solara-style=\"' + k + '\"]').length === 0", arg=green_attr)
    page_session.wait_for_function("(k) => document.head.querySelectorAll('style[data-solara-style=\"' + k + '\"]').length === 1", arg=blue_attr)


def test_style_replaces_early_ssg_prerendered_style_at_end_of_head(solara_test, page_session: Page):
    import solara

    css_user = ".solara-style-ssg-target { color: rgb(12, 34, 56) !important; }"
    user_attr = f"solara-style-{hashlib.sha256(css_user.encode('utf-8')).hexdigest()}"

    # Simulate SSG pre-rendered CSS sitting at the very top of <head>, BEFORE a framework stylesheet
    page_session.evaluate(
        """([attr, css]) => {
            const ssgStyle = document.createElement('style');
            ssgStyle.setAttribute('data-solara-style', attr);
            ssgStyle.textContent = css;
            const fwStyle = document.createElement('style');
            fwStyle.id = 'simulated-framework-css';
            fwStyle.textContent = '.solara-style-ssg-target { color: rgb(200, 100, 50) !important; }';
            document.head.prepend(fwStyle);
            document.head.prepend(ssgStyle);
        }""",
        [user_attr, css_user],
    )

    @solara.component
    def Page():
        with solara.Column():
            solara.Style(css_user)
            solara.Text("SSG Target", classes=["solara-style-ssg-target"])

    try:
        solara.display(Page())

        target = page_session.locator(".solara-style-ssg-target")
        # Live mount must move/replace the pre-rendered style after framework CSS so user CSS wins
        expect(target).to_have_css("color", "rgb(12, 34, 56)")
        page_session.wait_for_function("(k) => document.head.querySelectorAll('style[data-solara-style=\"' + k + '\"]').length === 1", arg=user_attr)
    finally:
        page_session.evaluate("() => document.getElementById('simulated-framework-css')?.remove()")
