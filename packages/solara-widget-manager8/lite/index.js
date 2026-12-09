// Lightweight @widgetti/solara-widget-manager8 compatible entrypoint.
// Replaces RequireJS, Backbone, jQuery, Underscore, Lumino, and @jupyterlab/services
// on the eager critical path while lazy-loading classic ipywidgets and KaTeX on demand.

import './base.css';
import { installGlobalAmd, registerLazyAmd } from './amd.js';
import { debounce, deepEqual, escapeHtml } from './base.js';
import {
    WidgetManager,
    RenderMimeRegistry,
    KatexTypesetter,
    extendedRendererFactories,
    renderKatex,
} from './manager.js';

// Defer installing global AMD (define/require/requirejs) until solara.html.j2 invokes
// window.solara.WidgetManager.installAmd() after custom.js, matching require.js load order.
WidgetManager.installAmd = installGlobalAmd;
WidgetManager.registerLazyAmd = registerLazyAmd;

if (typeof window !== 'undefined') {
    // Provide minimal lodash-compatible helpers expected by Solara Vue templates
    // (file_list_widget, pivot_table, vegalite) without bundling lodash eagerly.
    if (typeof window._ === 'undefined') {
        window._ = {
            debounce,
            isEqual: deepEqual,
            escape: escapeHtml,
        };
    }
}

export { connectKernel, shutdownKernel } from './kernel.js';
export {
    WidgetManager,
    RenderMimeRegistry,
    KatexTypesetter,
    extendedRendererFactories,
    renderKatex,
};
