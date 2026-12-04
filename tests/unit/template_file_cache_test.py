import builtins
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import ipyvue

import solara
import solara.components.style
import solara.server.app  # noqa: F401 - ensures patch.patch() has run
from solara.server import kernel, kernel_context, patch, reload, settings


def _make_context(cid: str) -> kernel_context.VirtualKernelContext:
    return kernel_context.VirtualKernelContext(id=cid, kernel=kernel.Kernel(), session_id=f"session-{cid}")


def test_get_template_cached_in_production(no_kernel_context, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings.main, "mode", "production")
    monkeypatch.setattr(patch, "_file_text_cache", {})
    watch_mock = MagicMock()
    monkeypatch.setattr(reload, "watch_file", watch_mock)

    vue_file = tmp_path / "demo.vue"
    v1 = "<template><div>v1</div></template>"
    vue_file.write_text(v1, encoding="utf-8")

    real_open = builtins.open
    open_count = 0

    def counting_open(file, *args, **kwargs):
        nonlocal open_count
        mode = args[0] if args else kwargs.get("mode", "r")
        if "r" in mode and os.path.abspath(os.fspath(file)) == os.path.abspath(vue_file):
            open_count += 1
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", counting_open)

    get_template = sys.modules["ipyvue.VueTemplateWidget"].get_template
    ctx1 = _make_context("tpl-prod-1")
    ctx2 = _make_context("tpl-prod-2")
    try:
        with ctx1:
            t1 = get_template(str(vue_file))
            assert t1.template == v1
            assert open_count == 1

            # Overwrite on disk to confirm neither same-kernel nor new-kernel re-reads
            vue_file.write_text("<template><div>v2</div></template>", encoding="utf-8")

            t1_again = get_template(str(vue_file))
            assert t1_again is t1
            assert t1_again.template == v1
            assert open_count == 1

        with ctx2:
            t2 = get_template(str(vue_file))
            assert t2 is not t1
            assert t2.template == v1
            assert open_count == 1

        watch_mock.assert_not_called()
    finally:
        with ctx1:
            ctx1.close()
        with ctx2:
            ctx2.close()


def test_get_template_reloads_from_disk_in_development(no_kernel_context, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings.main, "mode", "development")
    watch_mock = MagicMock()
    monkeypatch.setattr(reload, "watch_file", watch_mock)

    vue_file = tmp_path / "demo_dev.vue"
    vue_file.write_text("<template><div>v1</div></template>", encoding="utf-8")

    get_template = sys.modules["ipyvue.VueTemplateWidget"].get_template
    ctx = _make_context("tpl-dev-1")
    try:
        with ctx:
            t1 = get_template(str(vue_file))
            assert t1.template == "<template><div>v1</div></template>"
            assert watch_mock.call_count == 1

            vue_file.write_text("<template><div>v2</div></template>", encoding="utf-8")
            t2 = get_template(str(vue_file))
            assert t2 is t1
            assert t2.template == "<template><div>v2</div></template>"
    finally:
        with ctx:
            ctx.close()


def test_register_component_from_file_cached_in_production(no_kernel_context, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings.main, "mode", "production")
    monkeypatch.setattr(patch, "_file_text_cache", {})

    sub_dir = tmp_path / "sub"
    sub_dir.mkdir()
    comp_file = tmp_path / "comp.vue"
    rel_file = sub_dir / "rel.vue"
    anchor = tmp_path / "anchor.py"

    comp_v1 = "<template><span>comp-v1</span></template>"
    rel_v1 = "<template><span>rel-v1</span></template>"
    comp_file.write_text(comp_v1, encoding="utf-8")
    rel_file.write_text(rel_v1, encoding="utf-8")

    real_open = builtins.open
    open_counts = {os.path.abspath(comp_file): 0, os.path.abspath(rel_file): 0}

    def counting_open(file, *args, **kwargs):
        mode = args[0] if args else kwargs.get("mode", "r")
        abs_path = os.path.abspath(os.fspath(file))
        if "r" in mode and abs_path in open_counts:
            open_counts[abs_path] += 1
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", counting_open)

    component_mod = sys.modules["ipyvue.VueComponentRegistry"]
    ctx1 = _make_context("reg-prod-1")
    ctx2 = _make_context("reg-prod-2")
    try:
        with ctx1:
            ipyvue.register_component_from_file("my-comp", str(comp_file))
            ipyvue.register_component_from_file("my-rel-comp", "sub/rel.vue", str(anchor))
            ipyvue.register_component_from_file(None, "my-legacy-comp", str(comp_file))

            assert component_mod.vue_component_registry["my-comp"].component == comp_v1
            assert component_mod.vue_component_registry["my-rel-comp"].component == rel_v1
            assert component_mod.vue_component_registry["my-legacy-comp"].component == comp_v1
            assert open_counts[os.path.abspath(comp_file)] == 1
            assert open_counts[os.path.abspath(rel_file)] == 1

            c1_comp = component_mod.vue_component_registry["my-comp"]

        comp_file.write_text("<template><span>comp-v2</span></template>", encoding="utf-8")
        rel_file.write_text("<template><span>rel-v2</span></template>", encoding="utf-8")

        with ctx2:
            ipyvue.register_component_from_file("my-comp", str(comp_file))
            ipyvue.register_component_from_file("my-rel-comp", "sub/rel.vue", str(anchor))
            ipyvue.register_component_from_file(None, "my-legacy-comp", str(comp_file))

            c2_comp = component_mod.vue_component_registry["my-comp"]
            assert c2_comp is not c1_comp
            assert c2_comp.component == comp_v1
            assert component_mod.vue_component_registry["my-rel-comp"].component == rel_v1
            assert component_mod.vue_component_registry["my-legacy-comp"].component == comp_v1
            assert component_mod.vue_component_files[os.path.abspath(rel_file)] == "my-rel-comp"
            assert open_counts[os.path.abspath(comp_file)] == 1
            assert open_counts[os.path.abspath(rel_file)] == 1
    finally:
        with ctx1:
            ctx1.close()
        with ctx2:
            ctx2.close()


def test_register_component_from_file_reloads_in_development(no_kernel_context, tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings.main, "mode", "development")

    comp_file = tmp_path / "comp_dev.vue"
    comp_file.write_text("<template><span>v1</span></template>", encoding="utf-8")

    component_mod = sys.modules["ipyvue.VueComponentRegistry"]
    ctx1 = _make_context("reg-dev-1")
    ctx2 = _make_context("reg-dev-2")
    try:
        with ctx1:
            ipyvue.register_component_from_file("dev-comp", str(comp_file))
            assert component_mod.vue_component_registry["dev-comp"].component == "<template><span>v1</span></template>"

        comp_file.write_text("<template><span>v2</span></template>", encoding="utf-8")

        with ctx2:
            ipyvue.register_component_from_file("dev-comp", str(comp_file))
            assert component_mod.vue_component_registry["dev-comp"].component == "<template><span>v2</span></template>"
    finally:
        with ctx1:
            ctx1.close()
        with ctx2:
            ctx2.close()


def test_style_path_cached_in_production(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings.main, "mode", "production")
    monkeypatch.setattr(solara.components.style, "_css_file_cache", {})

    css_file = tmp_path / "app.css"
    css_file.write_text(".foo { color: red; }", encoding="utf-8")

    real_read_text = Path.read_text
    read_count = 0

    def counting_read_text(self: Path, *args, **kwargs):
        nonlocal read_count
        if os.path.abspath(self) == os.path.abspath(css_file):
            read_count += 1
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting_read_text)

    box1, rc1 = solara.render(solara.Style(css_file), handle_error=False)
    try:
        assert ".foo { color: red; }" in box1.children[0].template
        assert read_count == 1

        css_file.write_text(".foo { color: blue; }", encoding="utf-8")

        box2, rc2 = solara.render(solara.Style(css_file), handle_error=False)
        try:
            assert ".foo { color: red; }" in box2.children[0].template
            assert read_count == 1
        finally:
            rc2.close()
    finally:
        rc1.close()


def test_style_path_reloads_in_development(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(settings.main, "mode", "development")
    monkeypatch.setattr(solara.components.style, "watchfiles", None)

    css_file = tmp_path / "app_dev.css"
    css_file.write_text(".foo { color: red; }", encoding="utf-8")

    box1, rc1 = solara.render(solara.Style(css_file), handle_error=False)
    try:
        assert ".foo { color: red; }" in box1.children[0].template
    finally:
        rc1.close()

    css_file.write_text(".foo { color: blue; }", encoding="utf-8")

    box2, rc2 = solara.render(solara.Style(css_file), handle_error=False)
    try:
        assert ".foo { color: blue; }" in box2.children[0].template
    finally:
        rc2.close()
