import asyncio
import functools
import hashlib
import json
import logging
import os
import sys
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple, Union, cast

import ipyvue
import ipyvuetify as v
import traitlets

try:
    import watchfiles
except ModuleNotFoundError:
    watchfiles = None  # type: ignore

import solara
import solara.server.settings
import solara.server.vue_templates

logger = logging.getLogger("solara.Style")

_MAX_IDLE_STYLE_TEMPLATES = 128
_HAS_SOURCE_URL = "source_url" in ipyvue.Template.class_traits()
_STYLE_REGISTRY_PREFIX = "solara-style://"

_StyleStore = Tuple[Any, Dict[str, int], "OrderedDict[str, None]"]

# Fallback per-process tracking when running outside a Solara server kernel context
# (e.g. Jupyter notebooks). Shared Template widgets themselves live in
# ipyvue.Template.template_registry (which Solara patches to context.templates per kernel)
# so reacton >= 1.10.3 recognizes them as shared and never closes them as orphans.
_global_style_active_counts: Dict[str, int] = {}
_global_style_idle_hashes: "OrderedDict[str, None]" = OrderedDict()


def _build_style_template(css_content: str, css_hash: str) -> str:
    marker = f"solara-style-{css_hash}"
    # json.dumps uses ensure_ascii=True by default (so U+2028/U+2029 are already escaped).
    # Escape "</" so CSS containing "</script>" or "</style>" cannot close the SFC <script> block.
    css_js = json.dumps(css_content).replace("</", "<\\/")
    return f"""
<template>
    <span style="display: none">
    </span>
</template>
<script>
module.exports = {{
  mounted() {{
    const key = "{marker}";
    const css = {css_js};
    const els = (window._solaraStyleEls = window._solaraStyleEls || new WeakMap());
    const el = document.createElement("style");
    el.setAttribute("data-solara-style", key);
    el._solaraStyleOwned = true;
    el._solaraStyleAnchor = this.$el;
    el.textContent = css;
    // Insert in DOM tree order relative to other owned styles sharing the same root
    // (connected document or detached subtree) so async template fetches never invert
    // CSS cascade order.
    let insertBefore = null;
    const root = this.$el && this.$el.getRootNode ? this.$el.getRootNode() : null;
    if (root) {{
      for (const existing of document.head.querySelectorAll('style[data-solara-style]')) {{
        const anchor = existing._solaraStyleAnchor;
        if (existing._solaraStyleOwned && anchor && anchor.getRootNode && anchor.getRootNode() === root
            && (this.$el.compareDocumentPosition(anchor) & Node.DOCUMENT_POSITION_FOLLOWING)) {{
          insertBefore = existing;
          break;
        }}
      }}
    }}
    document.head.insertBefore(el, insertBefore);
    // On SSG pre-rendered pages, remove any unowned static copy sitting ahead of framework CSS
    // now that this live instance has inserted its own stylesheet in <head>.
    document.head.querySelectorAll('style[data-solara-style="' + key + '"]').forEach((existing) => {{
      if (!existing._solaraStyleOwned) {{
        existing.remove();
      }}
    }});
    els.set(this, el);
  }},
  destroyed() {{
    this.cleanup();
  }},
  unmounted() {{
    this.cleanup();
  }},
  methods: {{
    cleanup() {{
      const els = window._solaraStyleEls;
      const el = els && els.get(this);
      if (!el) {{
        return;
      }}
      els.delete(this);
      el._solaraStyleAnchor = null;
      el.remove();
    }},
  }},
}};
</script>
"""


def _hash_and_build_style_template(css_content: str) -> Tuple[str, str]:
    css_hash = hashlib.sha256(css_content.encode("utf-8")).hexdigest()
    return css_hash, _build_style_template(css_content, css_hash)


def _is_cacheable_comm(comm: Any) -> bool:
    # Match ipyvue: a Template backed by DummyComm or a detached comm was never
    # sent to a frontend widget manager, so don't cache it.
    return comm is not None and type(comm).__name__ != "DummyComm" and (not hasattr(comm, "kernel") or comm.kernel is not None)


def _get_style_template_store() -> _StyleStore:
    kc = sys.modules.get("solara.server.kernel_context")
    context = kc._get_current_context_or_none() if kc is not None else None
    if context is not None:
        active_counts = context.user_dicts.setdefault("solara_style_active_counts", {})
        idle_hashes = context.user_dicts.setdefault("solara_style_idle_hashes", OrderedDict())
        return context.templates, active_counts, idle_hashes
    template_mod = sys.modules["ipyvue.Template"]
    return template_mod.template_registry, _global_style_active_counts, _global_style_idle_hashes


def _acquire_style_template(
    css_hash: str,
    template_str: str,
    source_path: Optional[str] = None,
    *,
    use_dict_widget: bool = False,
) -> Tuple[Any, Optional[_StyleStore]]:
    store = _get_style_template_store()
    registry, active_counts, idle_hashes = store
    registry_key = _STYLE_REGISTRY_PREFIX + css_hash
    idle_hashes.pop(css_hash, None)
    template = registry.get(registry_key)
    if template is not None and template.comm is not None:
        active_counts[css_hash] = active_counts.get(css_hash, 0) + 1
        return template, store

    extra_kwargs: Dict[str, Any] = {}
    if _HAS_SOURCE_URL:
        extra_kwargs["source_url"] = f"solara-style-{css_hash[:12]}.vue"
    if source_path and solara._using_solara_server():
        kwargs = solara.server.vue_templates.template_kwargs(template_str, source_path=source_path, is_style=True, **extra_kwargs)
    else:
        kwargs = {"template": template_str, **extra_kwargs}
    template = None
    if use_dict_widget:
        # Avoid importing solara.server.fast_widget from solara.components; caller already imported it.
        fw = sys.modules.get("solara.server.fast_widget")
        if fw is not None:
            template = fw.create_dict_widget(ipyvue.Template, kwargs)
    if template is None:
        template = ipyvue.Template(**kwargs)
    if _is_cacheable_comm(template.comm):
        registry[registry_key] = template
        active_counts[css_hash] = active_counts.get(css_hash, 0) + 1
        return template, store
    return template, None


def _release_style_template(css_hash: Optional[str], template: Any, store: Optional[_StyleStore]) -> None:
    if store is None or css_hash is None:
        if template.comm is not None:
            template.close()
        return

    registry, active_counts, idle_hashes = store
    registry_key = _STYLE_REGISTRY_PREFIX + css_hash
    remaining = active_counts.get(css_hash, 0) - 1
    if remaining > 0:
        active_counts[css_hash] = remaining
        return

    active_counts.pop(css_hash, None)
    if registry.get(registry_key) is template:
        idle_hashes[css_hash] = None
        idle_hashes.move_to_end(css_hash)
        max_idle = max(0, _MAX_IDLE_STYLE_TEMPLATES)
        while len(idle_hashes) > max_idle:
            evict_hash, _ = idle_hashes.popitem(last=False)
            if active_counts.get(evict_hash, 0) > 0:
                continue
            evicted = registry.pop(_STYLE_REGISTRY_PREFIX + evict_hash, None)
            if evicted is not None and evicted.comm is not None:
                evicted.close()
    elif template.comm is not None:
        template.close()


class _StyleWidget(v.VuetifyTemplate):
    # Non-synced traits (no .tag(sync=True)): never serialized over WebSocket.
    # Resolved into a shared per-kernel ipyvue.Template inside __init__, so discarded
    # renders never allocate Template widgets and eviction can never race a pending render.
    style_hash = traitlets.Unicode("")
    style_template = traitlets.Unicode("")
    style_source_path = traitlets.Unicode("")

    def __init__(self, *args: Any, **kwargs: Any):
        # Keep in sync with _fast_widget_prepare below.
        self._acquired_style_hash: Optional[str] = None
        self._acquired_template: Optional[ipyvue.Template] = None
        self._acquired_store: Optional[_StyleStore] = None
        style_hash = kwargs.get("style_hash", "")
        style_template = kwargs.get("style_template", "")
        style_source_path = kwargs.get("style_source_path", "") or None
        if style_hash and style_template and "template" not in kwargs:
            template, store = _acquire_style_template(style_hash, style_template, source_path=style_source_path)
            kwargs["template"] = template
            self._acquired_style_hash = style_hash
            self._acquired_template = template
            self._acquired_store = store
        try:
            super().__init__(*args, **kwargs)
        except Exception:
            self._release_acquired_template()
            raise

    @classmethod
    def _fast_widget_prepare(cls, state: Dict[str, Any]) -> Optional[Callable[[], None]]:
        style_hash = state.get("style_hash", "")
        style_template = state.get("style_template", "")
        style_source_path = state.get("style_source_path", "") or None
        if style_hash and style_template and "template" not in state:
            template, store = _acquire_style_template(style_hash, style_template, source_path=style_source_path, use_dict_widget=True)
            state["template"] = template
            return functools.partial(_release_style_template, style_hash, template, store)
        return None

    def _release_acquired_template(self) -> None:
        if self._acquired_template is None:
            return
        template = self._acquired_template
        style_hash = self._acquired_style_hash
        store = self._acquired_store
        self._acquired_template = None
        self._acquired_style_hash = None
        self._acquired_store = None
        _release_style_template(style_hash, template, store)

    def close(self) -> None:
        # Keep in sync with the cleanup returned by _fast_widget_prepare.
        try:
            super().close()
        finally:
            self._release_acquired_template()


@functools.lru_cache(maxsize=1024)
def _read_css_file_cached(abs_path: str) -> Tuple[str, str, str]:
    css_content = Path(abs_path).read_text(encoding="utf-8")
    css_hash, template_str = _hash_and_build_style_template(css_content)
    return css_content, css_hash, template_str


@solara.component
def Style(value: Union[str, Path] = ""):
    """Add a custom piece of CSS.

    Note that this is considered an advanced feature, and should be used with caution.

    ## Example

    ```python
    from pathlib import Path
    import solara


    @solara.component
    def Page():
        solara.Style(Path("style.css"))
        solara.Button("Click me", classes=["company-style-button"])
    ```

    ## Arguments

    - `value`: The CSS string of CSS file to insert into the page. In development mode (the default)
        when a Path argument is passed, the file will be watched for changes, and the CSS will be reloaded when
        the file changes. In production mode, the CSS will be inserted once, and not reloaded.
    """
    css_content_reloaded, set_css_content_reloaded = solara.use_state(cast(Optional[Tuple[Path, str]], None))

    def hot_reload():
        in_production = solara.server.settings.main.mode == "production"
        if not in_production and isinstance(value, Path):

            async def watch():
                try:
                    async for _ in watchfiles.awatch(value):
                        print(value, "changed, reloading css")  # noqa
                        set_css_content_reloaded((value, cast(Path, value).read_text(encoding="utf-8")))
                except RuntimeError:
                    pass  # swallow the RuntimeError: Already borrowed errors from watchfiles
                except Exception:
                    logger.exception("Error watching file")

            if watchfiles:
                future = asyncio.create_task(watch())
                return future.cancel
            else:
                logger.warning("watchfiles not installed, cannot watch file")

    solara.use_effect(hot_reload, [value])

    cached_path_mode = isinstance(value, Path) and solara._using_solara_server() and solara.server.settings.main.mode == "production"
    reloaded_text = css_content_reloaded[1] if css_content_reloaded is not None and css_content_reloaded[0] == value else None

    if reloaded_text is not None:
        css_content = reloaded_text
        cached_template: Optional[Tuple[str, str]] = None
    elif cached_path_mode:
        css_content, cached_hash, cached_template_str = _read_css_file_cached(os.path.abspath(cast(Path, value)))
        cached_template = (cached_hash, cached_template_str)
    else:
        css_content = value.read_text(encoding="utf-8") if isinstance(value, Path) else value
        cached_template = None

    css_hash, template_str = solara.use_memo(
        lambda: cached_template if cached_template is not None else _hash_and_build_style_template(css_content),
        [css_content, cached_template is not None],
    )

    # Using .key(css_hash) ensures changing CSS mounts a fresh widget (no flicker),
    # while keeping the template string deterministic and shared across identical Style instances.
    source_path = os.path.abspath(cast(Path, value)) if isinstance(value, Path) else ""
    return _StyleWidget.element(style_hash=css_hash, style_template=template_str, style_source_path=source_path).key(css_hash)
