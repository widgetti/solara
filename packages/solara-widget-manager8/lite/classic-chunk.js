// Lazy-loaded chunk for classic @jupyter-widgets/controls, @jupyter-widgets/output, and Lumino.
// Never downloaded or parsed unless a page instantiates a classic ipywidget.

import '@jupyter-widgets/base/css/index.css';
import '@jupyter-widgets/controls/css/widgets-base.css';

import * as realBase from '@jupyter-widgets/base';
import { ManagerBase } from '@jupyter-widgets/base-manager';
import * as controls from '@jupyter-widgets/controls';
import * as output from '@jupyter-widgets/jupyterlab-manager/lib/output';
import { WidgetRenderer } from '@jupyter-widgets/jupyterlab-manager/lib/renderer';
import * as CoreUtils from '@jupyterlab/coreutils';
import { rendererFactory as javascriptRendererFactory } from '@jupyterlab/javascript-extension';
import * as OutputArea from '@jupyterlab/outputarea';
import {
    RenderMimeRegistry,
    htmlRendererFactory,
    markdownRendererFactory,
    latexRendererFactory,
    svgRendererFactory,
    imageRendererFactory,
    textRendererFactory,
} from '@jupyterlab/rendermime';
import * as LuminoAlgorithm from '@lumino/algorithm';
import * as LuminoCommands from '@lumino/commands';
import * as LuminoDomutils from '@lumino/domutils';
import { MessageLoop } from '@lumino/messaging';
import * as LuminoSignaling from '@lumino/signaling';
import * as LuminoVirtualdom from '@lumino/virtualdom';
import * as LuminoWidget from '@lumino/widgets';

const WIDGET_MIMETYPE = 'application/vnd.jupyter.widget-view+json';

// Use lazy KaTeX typesetter instead of MathJax on classic widget descriptions
if (controls.DescriptionView && controls.DescriptionView.prototype) {
    controls.DescriptionView.prototype.typeset = function (element, text) {
        this.displayed.then(() => {
            const wm = this.model && this.model.widget_manager;
            const latexTypesetter = wm && wm._rendermime && wm._rendermime.latexTypesetter;
            if (latexTypesetter) {
                if (text !== void 0) {
                    element.textContent = text;
                }
                latexTypesetter.typeset(element);
            }
        });
    };
}

export { controls, output, CoreUtils, OutputArea };
export const lumino = {
    algorithm: LuminoAlgorithm,
    commands: LuminoCommands,
    domutils: LuminoDomutils,
    signaling: LuminoSignaling,
    virtualdom: LuminoVirtualdom,
    widgets: LuminoWidget,
};

export function attachClassicSupport(manager) {
    if (typeof globalThis !== 'undefined') {
        globalThis.__solaraLuminoAttach = (w, host) => LuminoWidget.Widget.attach(w, host);
        globalThis.__solaraLuminoDetach = (w) => LuminoWidget.Widget.detach(w);
        globalThis.__solaraLuminoResize = (w) =>
            MessageLoop.postMessage(w, LuminoWidget.Widget.ResizeMessage.UnknownSize);
        globalThis.__solaraCreateLuminoWidget = (view) =>
            new realBase.JupyterLuminoWidget({ node: view.el, view });
    }
    manager.inline_sanitize = ManagerBase.prototype.inline_sanitize.bind(manager);
    if (!manager._realRenderMime) {
        manager._realRenderMime = new RenderMimeRegistry({
            initialFactories: [
                htmlRendererFactory,
                markdownRendererFactory,
                latexRendererFactory,
                svgRendererFactory,
                imageRendererFactory,
                javascriptRendererFactory,
                textRendererFactory,
            ],
            latexTypesetter: manager._rendermime && manager._rendermime.latexTypesetter,
        });
        manager._realRenderMime.addFactory(
            {
                safe: false,
                mimeTypes: [WIDGET_MIMETYPE],
                createRenderer: (options) => new WidgetRenderer(options, manager),
            },
            1
        );
        manager._rendermime = manager._realRenderMime;
        manager.rendermime = manager._realRenderMime;
    }
    if (!manager.renderModel) {
        manager.renderModel = manager._realRenderMime.createRenderer.bind(manager._realRenderMime);
    }
    return true;
}
