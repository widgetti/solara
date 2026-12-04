import ipyvue

import solara
import solara.components.style
import solara.server.app  # ensures solara.server.patch.patch() has run
from solara.server import kernel, kernel_context


def test_style_template_is_deterministic_without_uuid():
    css = ".deterministic-test { color: red; }"
    box1, rc1 = solara.render(solara.Style(css), handle_error=False)
    box2, rc2 = solara.render(solara.Style(css), handle_error=False)
    try:
        t1 = box1.children[0].template
        t2 = box2.children[0].template
        assert isinstance(t1, ipyvue.Template)
        assert isinstance(t2, ipyvue.Template)
        assert t1.template == t2.template
    finally:
        rc1.close()
        rc2.close()


def test_style_shares_template_model_within_kernel_and_isolates_across_kernels():
    css = ".shared-kernel-test { color: green; }"
    k1 = kernel.Kernel()
    k2 = kernel.Kernel()
    ctx1 = kernel_context.VirtualKernelContext(id="style-k1", session_id="s1", kernel=k1)
    ctx2 = kernel_context.VirtualKernelContext(id="style-k2", session_id="s2", kernel=k2)

    @solara.component
    def TwoStyles():
        with solara.Column():
            solara.Style(css)
            solara.Style(css)

    try:
        with ctx1:
            box1, rc1 = solara.render(TwoStyles(), handle_error=False)
            col1 = box1.children[0]
            t1_a = col1.children[0].template
            t1_b = col1.children[1].template
            assert t1_a is t1_b
            assert t1_a.comm is not None
            rc1.close()

        with ctx2:
            box2, rc2 = solara.render(TwoStyles(), handle_error=False)
            col2 = box2.children[0]
            t2_a = col2.children[0].template
            t2_b = col2.children[1].template
            assert t2_a is t2_b
            assert t2_a is not t1_a
            assert t2_a.template == t1_a.template
            rc2.close()
    finally:
        ctx1.close()
        ctx2.close()


def test_style_recreates_closed_cached_template():
    css = ".recreate-closed-test { color: purple; }"
    k = kernel.Kernel()
    ctx = kernel_context.VirtualKernelContext(id="style-closed", session_id="s-closed", kernel=k)
    try:
        with ctx:
            box1, rc1 = solara.render(solara.Style(css), handle_error=False)
            t1 = box1.children[0].template
            assert t1.comm is not None
            rc1.close()

            # Simulate an external close (e.g. Widget.close_all())
            t1.close()
            assert t1.comm is None

            box2, rc2 = solara.render(solara.Style(css), handle_error=False)
            t2 = box2.children[0].template
            assert t2 is not t1
            assert t2.comm is not None
            assert t2.template == t1.template
            rc2.close()
    finally:
        ctx.close()


def test_style_evicts_idle_templates_without_closing_mounted(monkeypatch):
    monkeypatch.setattr(solara.components.style, "_MAX_IDLE_STYLE_TEMPLATES", 2)
    k = kernel.Kernel()
    ctx = kernel_context.VirtualKernelContext(id="style-evict", session_id="s-evict", kernel=k)

    step = solara.reactive(0)
    pinned_css = ".pinned { opacity: 1; }"

    @solara.component
    def DynamicStyles():
        with solara.Column():
            solara.Style(pinned_css)
            solara.Style(f".dyn {{ z-index: {step.value}; }}")

    try:
        with ctx:
            box, rc = solara.render(DynamicStyles(), handle_error=False)
            pinned_template = box.children[0].children[0].template
            dynamic_templates = [box.children[0].children[1].template]

            for i in range(1, 6):
                step.value = i
                rc.render(DynamicStyles())
                dynamic_templates.append(box.children[0].children[1].template)

            # Pinned style and current dynamic style remain live
            assert pinned_template.comm is not None
            assert dynamic_templates[-1].comm is not None

            # Oldest idle dynamic templates were evicted and closed (max_idle == 2)
            assert dynamic_templates[0].comm is None
            assert dynamic_templates[1].comm is None
            assert dynamic_templates[2].comm is None
            # The 2 most recently unmounted idle templates stay cached
            assert dynamic_templates[3].comm is not None
            assert dynamic_templates[4].comm is not None
            assert len(ctx.user_dicts["solara_style_idle_hashes"]) == 2
            rc.close()
    finally:
        ctx.close()


def test_style_escapes_closing_script_tag_and_line_separators():
    css = '/* </script></style> */\n.x::after { content: "a\u2028b\u2029c"; }'
    box, rc = solara.render(solara.Style(css), handle_error=False)
    try:
        template_str = box.children[0].template.template
        # Only one real </script> tag should appear (the closing tag of the SFC script block)
        assert template_str.count("</script>") == 1
        assert "<\\/script>" in template_str
        assert "\u2028" not in template_str
        assert "\u2029" not in template_str
    finally:
        rc.close()
