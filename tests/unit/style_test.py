import sys
from pathlib import Path

import ipyvue
import ipywidgets
import ipywidgets.widgets.widget as ipywidget_mod

import solara
import solara.components.style
import solara.server.app  # ensures solara.server.patch.patch() has run
from solara.server import kernel, kernel_context, settings


def test_style_template_is_deterministic_without_uuid():
    css = ".deterministic-test { color: red; }"
    box1, rc1 = solara.render(solara.Style(css), handle_error=False)
    box2, rc2 = solara.render(solara.Style(css), handle_error=False)
    try:
        w1 = box1.children[0]
        w2 = box2.children[0]
        t1 = w1.template
        t2 = w2.template
        assert isinstance(t1, ipyvue.Template)
        assert isinstance(t2, ipyvue.Template)
        assert t1.template == t2.template
        # Non-synced helper traits must never be serialized over WebSocket
        state = w1.get_state()
        assert "style_hash" not in state
        assert "style_template" not in state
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
            # Must be registered in ipyvue.Template.template_registry so reacton >= 1.10.3
            # recognizes it as shared and does not close it as an orphan on unmount.
            template_mod = sys.modules["ipyvue.Template"]
            assert any(t is t1_a for t in template_mod.template_registry.values())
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


def test_style_eviction_cannot_break_concurrent_render_context(monkeypatch):
    monkeypatch.setattr(solara.components.style, "_MAX_IDLE_STYLE_TEMPLATES", 1)
    k = kernel.Kernel()
    ctx = kernel_context.VirtualKernelContext(id="style-concurrent-evict", session_id="s-ce", kernel=k)
    css_a = ".evict-a { color: red; }"
    css_b = ".evict-b { color: blue; }"
    css_c = ".evict-c { color: green; }"
    try:
        with ctx:
            box_a, rc_a = solara.render(solara.Style(css_a), handle_error=False)
            box_b, rc_b = solara.render(solara.Style(css_b), handle_error=False)
            box_c, rc_c = solara.render(solara.Style(css_c), handle_error=False)

            @solara.component
            def SiblingClosesOldAndMountsA():
                def close_old():
                    rc_a.close()
                    rc_b.close()
                    rc_c.close()

                solara.use_effect(close_old, [])
                with solara.Column():
                    solara.Style(css_a)

            box3, rc3 = solara.render(SiblingClosesOldAndMountsA(), handle_error=False)
            style_widget = box3.children[0].children[0]
            assert style_widget.template.comm is not None
            assert style_widget.get_state()["template"] is not None
            rc3.close()
    finally:
        ctx.close()


def test_style_discarded_render_does_not_allocate_templates():
    k = kernel.Kernel()
    ctx = kernel_context.VirtualKernelContext(id="style-discard", session_id="s-discard", kernel=k)

    @solara.component
    def DiscardedRender():
        step, set_step = solara.use_state(0)
        if step < 5:
            set_step(step + 1)
        return solara.Style(f".discarded {{ z-index: {step}; }}")

    try:
        with ctx:
            box, rc = solara.render(DiscardedRender(), handle_error=False)
            # Only the final committed step (5) should have allocated a Template widget
            style_keys = [k for k in ctx.templates if k.startswith("solara-style://")]
            assert len(style_keys) == 1
            assert box.children[0].template.comm is not None
            rc.close()
    finally:
        ctx.close()


def test_style_uncacheable_comm_does_not_leak_templates(no_kernel_context):
    # Outside a kernel context (detached Comm or DummyComm), closing the render context
    # must also close the uncached Template so it does not leak in ipywidgets' registry.
    widget_registry = getattr(ipywidget_mod, "_instances", None)
    if widget_registry is None:
        widget_registry = ipywidgets.Widget.widgets
    before = len(widget_registry)
    for i in range(3):
        box, rc = solara.render(solara.Style(f".dummy-leak-{i} {{ color: black; }}"), handle_error=False)
        template = box.children[0].template
        assert not solara.components.style._is_cacheable_comm(template.comm)
        rc.close()
        assert template.comm is None
    after = len(widget_registry)
    assert after == before


def test_style_path_prop_switch_ignores_previous_file_hot_reload(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings.main, "mode", "development")
    monkeypatch.setattr(solara, "_using_solara_server", lambda: True)
    monkeypatch.setattr(solara.components.style, "watchfiles", None)

    file_a = tmp_path / "a.css"
    file_b = tmp_path / "b.css"
    file_a.write_text(".from-a { color: red; }", encoding="utf-8")
    file_b.write_text(".from-b { color: blue; }", encoding="utf-8")

    # Simulate hot-reload state for file_a followed by switching prop to file_b
    current_path = solara.reactive(file_a)

    @solara.component
    def SwitchableStyle():
        return solara.Style(current_path.value)

    box, rc = solara.render(SwitchableStyle(), handle_error=False)
    try:
        assert ".from-a" in box.children[0].template.template
        current_path.value = file_b
        rc.render(SwitchableStyle())
        assert ".from-b" in box.children[0].template.template
        assert ".from-a" not in box.children[0].template.template
    finally:
        rc.close()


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
