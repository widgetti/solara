import asyncio
import functools
import hashlib
import json
import logging
import os
import sys
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union, cast

import ipyvue
import ipyvuetify as v

try:
    import watchfiles
except ModuleNotFoundError:
    watchfiles = None  # type: ignore

import solara
import solara.server.settings

logger = logging.getLogger("solara.Style")

_MAX_IDLE_STYLE_TEMPLATES = 128
_HAS_SOURCE_URL = "source_url" in ipyvue.Template.class_traits()

# Fallback per-process store when running outside a Solara server kernel context
# (e.g. Jupyter notebooks). Inside Solara server, each kernel gets its own isolated
# store in VirtualKernelContext.user_dicts.
_global_style_templates: "OrderedDict[str, ipyvue.Template]" = OrderedDict()
_global_style_active_counts: Dict[str, int] = {}
_global_style_idle_hashes: "OrderedDict[str, None]" = OrderedDict()


def _build_style_template(css_content: str, css_hash: str) -> str:
    marker = f"solara-style-{css_hash}"
    # Escape "</" so CSS containing "</script>" or "</style>" cannot close the SFC <script> block,
    # and escape U+2028/U+2029 for safe JS string literals across engines.
    css_js = json.dumps(css_content).replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return f"""
<template>
    <span style="display: none">
    </span>
</template>
<script>
module.exports = {{
  data() {{
    return {{
      solaraStyleActive: false,
    }};
  }},
  mounted() {{
    const key = "{marker}";
    const css = {css_js};
    const store = (window._solaraStyleStore = window._solaraStyleStore || {{}});
    let entry = store[key];
    if (!entry) {{
      let el = document.getElementById(key);
      if (!el || el.tagName !== "STYLE") {{
        el = document.createElement("style");
        el.id = key;
        document.head.appendChild(el);
      }}
      if (el.textContent !== css) {{
        el.textContent = css;
      }}
      entry = {{ el, count: 0 }};
      store[key] = entry;
    }} else if (!entry.el.isConnected) {{
      document.head.appendChild(entry.el);
    }}
    entry.count += 1;
    this.solaraStyleActive = true;
  }},
  destroyed() {{
    this.cleanup();
  }},
  unmounted() {{
    this.cleanup();
  }},
  methods: {{
    cleanup() {{
      if (!this.solaraStyleActive) {{
        return;
      }}
      this.solaraStyleActive = false;
      const key = "{marker}";
      const store = window._solaraStyleStore;
      const entry = store && store[key];
      if (!entry) {{
        return;
      }}
      entry.count -= 1;
      if (entry.count <= 0) {{
        entry.el.remove();
        delete store[key];
      }}
    }},
  }},
}};
</script>
"""


def _get_style_template_store() -> Tuple["OrderedDict[str, ipyvue.Template]", Dict[str, int], "OrderedDict[str, None]"]:
    kc = sys.modules.get("solara.server.kernel_context")
    if kc is not None and kc.has_current_context():
        context = kc.get_current_context()
        cache = context.user_dicts.setdefault("solara_style_templates", OrderedDict())
        active_counts = context.user_dicts.setdefault("solara_style_active_counts", {})
        idle_hashes = context.user_dicts.setdefault("solara_style_idle_hashes", OrderedDict())
        return cache, active_counts, idle_hashes
    return _global_style_templates, _global_style_active_counts, _global_style_idle_hashes


def _get_style_template(css_hash: str, template_str: str) -> ipyvue.Template:
    cache, _, idle_hashes = _get_style_template_store()
    idle_hashes.pop(css_hash, None)
    template = cache.get(css_hash)
    if template is not None and template.comm is not None:
        cache.move_to_end(css_hash)
        return template

    kwargs: Dict[str, Any] = {"template": template_str}
    if _HAS_SOURCE_URL:
        kwargs["source_url"] = f"solara-style-{css_hash[:12]}.vue"
    template = ipyvue.Template(**kwargs)
    comm = template.comm
    # Match ipyvue: a Template backed by DummyComm or a detached comm was never
    # sent to a frontend widget manager, so don't cache it.
    if comm is not None and type(comm).__name__ != "DummyComm" and (not hasattr(comm, "kernel") or comm.kernel is not None):
        cache[css_hash] = template
    return template


@functools.lru_cache(maxsize=1024)
def _read_css_file_cached(abs_path: str) -> Tuple[str, str, str]:
    css_content = Path(abs_path).read_text(encoding="utf-8")
    css_hash = hashlib.sha256(css_content.encode("utf-8")).hexdigest()
    template_str = _build_style_template(css_content, css_hash)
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
    css_content_reloaded, set_css_content_reloaded = solara.use_state(cast(Optional[str], None))

    def hot_reload():
        in_production = solara.server.settings.main.mode == "production"
        if not in_production and isinstance(value, Path):

            async def watch():
                try:
                    async for _ in watchfiles.awatch(value):
                        print(value, "changed, reloading css")  # noqa
                        set_css_content_reloaded(cast(Path, value).read_text(encoding="utf-8"))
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

    if css_content_reloaded is not None:
        css_content = css_content_reloaded
        css_hash = hashlib.sha256(css_content.encode("utf-8")).hexdigest()
        template_str = _build_style_template(css_content, css_hash)
    elif isinstance(value, Path) and solara._using_solara_server() and solara.server.settings.main.mode == "production":
        css_content, css_hash, template_str = _read_css_file_cached(os.path.abspath(value))
    else:
        css_content = value.read_text(encoding="utf-8") if isinstance(value, Path) else value
        css_hash = hashlib.sha256(css_content.encode("utf-8")).hexdigest()
        template_str = _build_style_template(css_content, css_hash)

    def track_style_template():
        cache, active_counts, idle_hashes = _get_style_template_store()
        idle_hashes.pop(css_hash, None)
        active_counts[css_hash] = active_counts.get(css_hash, 0) + 1

        def cleanup():
            remaining = active_counts.get(css_hash, 0) - 1
            if remaining <= 0:
                active_counts.pop(css_hash, None)
                if css_hash in cache:
                    idle_hashes[css_hash] = None
                    idle_hashes.move_to_end(css_hash)
                    max_idle = max(1, _MAX_IDLE_STYLE_TEMPLATES)
                    while len(idle_hashes) > max_idle:
                        evict_hash, _ = idle_hashes.popitem(last=False)
                        evicted = cache.pop(evict_hash, None)
                        if evicted is not None and evicted.comm is not None:
                            evicted.close()
            else:
                active_counts[css_hash] = remaining

        return cleanup

    solara.use_effect(track_style_template, [css_hash])

    template_widget = _get_style_template(css_hash, template_str)
    # Using .key(css_hash) ensures changing CSS mounts a fresh widget (no flicker),
    # while keeping the template string deterministic and shared across identical Style instances.
    return v.VuetifyTemplate.element(template=template_widget).key(css_hash)
