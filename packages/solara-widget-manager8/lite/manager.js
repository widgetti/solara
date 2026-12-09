// Zero-dependency Solara WidgetManager with automatic lazy-loading for classic ipywidgets & KaTeX.

import * as base from './base.js';
import { amdDefine, loadModule, registerLazyAmd } from './amd.js';
import { Signal } from './kernel.js';

const CONTROL_COMM_TIMEOUT = 500;
const CDN_BASE = 'https://cdn.jsdelivr.net/npm/';

let classicChunkPromise = null;
let katexChunkPromise = null;

function loadClassicChunk() {
    if (!classicChunkPromise) {
        classicChunkPromise = import(/* webpackChunkName: "lite-classic-widgets" */ './classic-chunk.js').catch(
            (err) => {
                classicChunkPromise = null;
                throw err;
            }
        );
    }
    return classicChunkPromise;
}

function loadKatexChunk() {
    if (!katexChunkPromise) {
        katexChunkPromise = import(/* webpackChunkName: "lite-katex" */ './katex-chunk.js').catch((err) => {
            katexChunkPromise = null;
            throw err;
        });
    }
    return katexChunkPromise;
}

function moduleNameToCDNUrl(moduleName, moduleVersion) {
    let packageName = moduleName;
    let fileName = 'index';
    let index = moduleName.indexOf('/');
    if (index !== -1 && moduleName[0] === '@') {
        index = moduleName.indexOf('/', index + 1);
    }
    if (index !== -1) {
        fileName = moduleName.slice(index + 1);
        packageName = moduleName.slice(0, index);
    }
    return `${CDN_BASE}${packageName}@${moduleVersion}/dist/${fileName}`;
}

const VUETIFY_NON_COMPONENT_CLASSES = new Set([
    'HtmlModel',
    'VuetifyView',
    'ThemeModel',
    'ThemeColorsModel',
]);
const liteThemeColorModels = new Set();
let liteVuetifyViewClass = null;

function resolveSystemDark() {
    if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
        return window.matchMedia('(prefers-color-scheme: dark)').matches;
    }
    return false;
}

function resolveDefaultDark() {
    if (typeof window !== 'undefined' && typeof window.inDarkMode === 'function') {
        return Boolean(window.inDarkMode());
    }
    return resolveSystemDark();
}

function isVue3Runtime() {
    if (typeof window === 'undefined') return false;
    if (window.Vue && typeof window.Vue.version === 'string') {
        return window.Vue.version.startsWith('3');
    }
    return Boolean(window.vuetifyPlugin && window.vuetifyPlugin.theme);
}

function resolveVuetifyColor(val, isVue3) {
    if (typeof val !== 'string') return val;
    if (!val.startsWith('colors.')) return val;
    const palette = typeof window !== 'undefined' && window.solara && window.solara.vuetifyColors;
    if (!palette) return undefined;
    const parts = val.split('.').slice(1);
    let cur = palette;
    for (let i = 0; i < parts.length; i++) {
        if (cur == null || typeof cur !== 'object') return undefined;
        cur = cur[parts[i]];
    }
    if (cur == null) return undefined;
    if (isVue3) {
        return typeof cur === 'string' ? cur : cur.base;
    }
    return cur;
}

class LiteThemeModel extends base.WidgetModel {
    initialize(attributes, options) {
        super.initialize(attributes, options);
        const applyDark = () => {
            const dark = this.get('dark');
            if (typeof window !== 'undefined' && window.solara) {
                window.solara._explicitThemeDark = typeof dark === 'boolean' ? dark : null;
            }
            const effective = typeof dark === 'boolean' ? dark : resolveDefaultDark();
            if (typeof window !== 'undefined' && window.app && window.app._setVuetifyTheme) {
                window.app._setVuetifyTheme(effective);
            }
            if (this.get('dark_effective') !== effective) {
                this.set('dark_effective', effective);
                this.save_changes();
            }
        };
        applyDark();
        this.on('change:dark', applyDark);
        this.once('destroy', () => {
            if (typeof window !== 'undefined' && window.solara) {
                window.solara._explicitThemeDark = null;
            }
        });
        if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
            const mq = window.matchMedia('(prefers-color-scheme: dark)');
            const onMediaChange = () => {
                if (this.get('dark') == null) {
                    applyDark();
                }
            };
            if (typeof mq.addEventListener === 'function') {
                mq.addEventListener('change', onMediaChange);
                this.once('destroy', () => mq.removeEventListener('change', onMediaChange));
            }
        }
    }
}

function applyThemeColorsModel(model) {
    if (typeof window === 'undefined') return;
    const themeName = model.get('_theme_name');
    if (!themeName) return;
    const isVue3 = isVue3Runtime();
    const colors = {};
    for (const key of Object.keys(model.attributes || {})) {
        if (key.startsWith('_') || key === 'custom_theme_colors') continue;
        if (isVue3 && (key === 'accent' || key === 'anchor')) continue;
        const raw = model.get(key);
        if (raw == null || raw === '') continue;
        const resolved = resolveVuetifyColor(raw, isVue3);
        if (resolved === undefined) continue;
        const outKey = isVue3 ? key.replace(/_/g, '-') : key;
        colors[outKey] = resolved;
    }
    const customColors = model.get('custom_theme_colors');
    if (customColors && typeof customColors === 'object') {
        for (const [ck, cv] of Object.entries(customColors)) {
            if (cv == null || cv === '') continue;
            const resolved = resolveVuetifyColor(cv, isVue3);
            if (resolved !== undefined) {
                colors[ck] = resolved;
            }
        }
    }
    if (Object.keys(colors).length === 0) return;
    if (window.vuetifyThemes && typeof window.vuetifyThemes === 'object') {
        const existing = window.vuetifyThemes[themeName];
        if (existing && typeof existing === 'object') {
            if (existing.colors && typeof existing.colors === 'object') {
                Object.assign(existing.colors, colors);
            } else {
                Object.assign(existing, colors);
            }
        }
    }
    if (window.vuetifyPlugin && window.vuetifyPlugin.theme && window.vuetifyPlugin.theme.themes) {
        const themesMap = window.vuetifyPlugin.theme.themes.value || window.vuetifyPlugin.theme.themes;
        if (themesMap && themesMap[themeName]) {
            themesMap[themeName].colors = Object.assign({}, themesMap[themeName].colors || {}, colors);
        }
    }
    if (
        window.app &&
        window.app.$vuetify &&
        window.app.$vuetify.theme &&
        window.app.$vuetify.theme.themes &&
        window.app.$vuetify.theme.themes[themeName]
    ) {
        Object.assign(window.app.$vuetify.theme.themes[themeName], colors);
    }
}

class LiteThemeColorsModel extends base.WidgetModel {
    initialize(attributes, options) {
        super.initialize(attributes, options);
        liteThemeColorModels.add(this);
        const onChange = () => applyThemeColorsModel(this);
        onChange();
        this.on('change', onChange);
        this.once('destroy', () => liteThemeColorModels.delete(this));
    }
}

function getLiteVuetifyViewClass(jupyterVue) {
    if (jupyterVue.VueView && jupyterVue.VueView.prototype && typeof jupyterVue.VueView.prototype.vueComponent === 'function') {
        return jupyterVue.VueView;
    }
    if (!liteVuetifyViewClass) {
        liteVuetifyViewClass = class LiteVuetifyView extends jupyterVue.VueView {
            vueRender(h) {
                return h({
                    provide: { viewCtx: jupyterVue.createViewContext(this) },
                    render: () => jupyterVue.vueRender(h, this.model, this),
                });
            }
        };
    }
    return liteVuetifyViewClass;
}

const loadedExternalModules = Object.create(null);

async function requireLoader(moduleName, moduleVersion) {
    if (moduleName in loadedExternalModules) {
        return loadedExternalModules[moduleName];
    }
    // Wait for nbextension scripts to register their requirejs.config({ map }) before
    // resolving unmapped third-party module names.
    if (
        typeof window !== 'undefined' &&
        window.solara &&
        window.solara.nbextensionsReady &&
        window.requirejs &&
        !window.requirejs.specified(moduleName)
    ) {
        try {
            await window.solara.nbextensionsReady;
        } catch (_e) {}
    }
    const mod = await loadModule(moduleName).catch((err) => {
        const failedId = err && err.requireModules && err.requireModules[0];
        if (failedId && typeof window !== 'undefined' && window.requirejs) {
            window.requirejs.undef(failedId);
            window.requirejs.config({
                paths: { [moduleName]: moduleNameToCDNUrl(moduleName, moduleVersion) },
            });
            return loadModule(moduleName);
        }
        throw err;
    });
    loadedExternalModules[moduleName] = mod;
    return mod;
}

// Lightweight RenderMimeRegistry & KatexTypesetter stubs that lazy-load real chunks on demand.
export const extendedRendererFactories = [];

const MATH_RE = /\$\$[\s\S]+?\$\$|\$[^\s$][^$\n]*?\$|\\\([\s\S]+?\\\)|\\\[[\s\S]+?\\\]/;

function hasMathDelimiters(text) {
    return Boolean(text) && MATH_RE.test(text);
}

function rootHasMathDelimiters(root) {
    if (!root) return false;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
        const parent = node.parentNode;
        if (parent) {
            const tag = parent.nodeName;
            if (
                tag === 'SCRIPT' ||
                tag === 'STYLE' ||
                tag === 'NOSCRIPT' ||
                tag === 'TEXTAREA' ||
                tag === 'CODE' ||
                tag === 'PRE'
            ) {
                continue;
            }
        }
        if (hasMathDelimiters(node.nodeValue)) {
            return true;
        }
    }
    return false;
}

export class KatexTypesetter {
    typeset(node) {
        if (!node || !hasMathDelimiters(node.textContent)) return;
        loadKatexChunk().then((k) => k.typesetNode(node));
    }
}

export class RenderMimeRegistry {
    constructor(options = {}) {
        this.latexTypesetter = options.latexTypesetter || new KatexTypesetter();
        this._factories = [];
    }
    addFactory(factory) {
        this._factories.push(factory);
    }
}

export function renderKatex() {
    if (typeof document === 'undefined' || !document.body) return;
    const target = document.getElementById('app') || document.body;
    if (!rootHasMathDelimiters(target)) return;
    loadKatexChunk().then((k) => k.renderDocument());
}

export class WidgetManager {
    constructor(context, rendermime, settings) {
        this.context = context;
        this._rendermime = rendermime;
        this.rendermime = rendermime;
        this.settings = settings || {};
        this._models = Object.create(null);
        this._registry = new Map();
        this.comm_target_name = 'jupyter.widget';
        this.comm_target_version = '2.1.0';
        this._classicBridge = null;
        this.restored = new Signal(this);
        this.restoredStatus = true;

        this._registerBuiltinModules();

        const kernel =
            context &&
            context.sessionContext &&
            context.sessionContext.session &&
            context.sessionContext.session.kernel;
        if (!kernel) {
            throw new Error('No current kernel');
        }
        this._kernel = kernel;
        kernel.registerCommTarget(this.comm_target_name, (comm, msg) => this.handle_comm_open(comm, msg));
        this.connectControlComm();
    }

    get kernel() {
        return this._kernel;
    }

    _registerBuiltinModules() {
        this.register({
            name: '@jupyter-widgets/base',
            version: base.JUPYTER_WIDGETS_VERSION,
            exports: base,
        });
        amdDefine('@jupyter-widgets/base', base);

        // Register lazy AMD modules so third-party nbextensions needing controls/output/lumino trigger on-demand chunks
        const lazyClassic = (key) => () => loadClassicChunk().then((m) => m[key]);
        registerLazyAmd('@jupyter-widgets/controls', lazyClassic('controls'));
        registerLazyAmd('@jupyter-widgets/output', lazyClassic('output'));
        registerLazyAmd('@jupyterlab/coreutils', lazyClassic('CoreUtils'));
        registerLazyAmd('@jupyterlab/outputarea', lazyClassic('OutputArea'));
        for (const lum of ['widgets', 'signaling', 'virtualdom', 'algorithm', 'commands', 'domutils']) {
            registerLazyAmd(`@lumino/${lum}`, () => loadClassicChunk().then((m) => m.lumino[lum]));
            registerLazyAmd(`@phosphor/${lum}`, () => loadClassicChunk().then((m) => m.lumino[lum]));
        }
    }

    register(data) {
        this._registry.set(data.name, data.exports);
    }

    callbacks(_view) {
        return {};
    }

    async connectControlComm() {
        const commId = base.uuid();
        this.controlComm = this._kernel.createComm('solara.control', commId);
        this.controlCommHandler = {
            onMsg: () => console.error('No handler'),
            onClose: () => console.error('No handler'),
        };
        this.controlComm.onMsg = async (msg) => {
            const data = msg.content.data;
            if (data.method === 'reload') {
                this.controlComm.send({ method: 'reload' });
            } else {
                await this.controlCommHandler.onMsg(msg);
            }
        };
        this.controlComm.onClose = async () => {
            await this.controlCommHandler.onClose();
        };
        this.controlComm.open({}, {}, []);
    }

    async appStatus() {
        const commId = base.uuid();
        const controlComm = this._kernel.createComm('solara.control', commId);
        controlComm.open({}, {}, []);
        try {
            return await new Promise((resolve, reject) => {
                controlComm.onMsg = (msg) => {
                    const data = msg.content.data;
                    if (data.method === 'app-status') resolve({ started: data.started });
                    else reject({ ok: false, message: 'unexpected message' });
                };
                controlComm.onClose = () => reject({ ok: false, message: 'closed solara control comm' });
                setTimeout(() => reject('timeout'), CONTROL_COMM_TIMEOUT);
                controlComm.send({ method: 'app-status' });
            });
        } catch (e) {
            return { ok: false, message: e };
        }
    }

    async run(appName, args) {
        let { path } = args;
        if (typeof path === 'undefined') {
            path = window.location.href.slice(document.baseURI.length);
        }
        const widget_id_promise = new Promise((resolve, reject) => {
            this.controlCommHandler = {
                onMsg: (msg) => {
                    const data = msg.content.data;
                    if (data.method === 'finished') resolve(data.widget_id);
                    else reject(data.error);
                },
                onClose: () => reject(new Error('closed solara control comm')),
            };
        });
        this.controlComm.send({ method: 'run', args: { ...args, appName: appName || null } });
        return await widget_id_promise;
    }

    async fetchAll() {
        // Fast path: single-RTT jupyter.widget.control request_states (ipywidgets 8 protocol 1.0.0)
        const states = await this._requestAllStatesViaControl().catch(() => null);
        if (states) {
            const commIds = Object.keys(states);
            const existingIds = [];
            const newIds = [];
            for (const commId of commIds) {
                if (this._models[commId]) {
                    existingIds.push(commId);
                } else {
                    newIds.push(commId);
                }
            }
            // Pass 1: register all new model promises before any model deserializes IPY_MODEL_* refs
            let release;
            const allRegistered = new Promise((resolve) => {
                release = resolve;
            });
            const newPromises = newIds.map((commId) => {
                const info = states[commId];
                const state = Object.assign({}, info.state || {});
                const comm = this._kernel.createComm(this.comm_target_name, commId);
                return this._createModelWithBarrier(
                    {
                        model_name: info.model_name || state._model_name,
                        model_module: info.model_module || state._model_module,
                        model_module_version: info.model_module_version || state._model_module_version,
                        model_id: commId,
                        comm: new base.shims.services.Comm(comm),
                    },
                    state,
                    allRegistered
                );
            });
            release();
            // Pass 2: update existing models (all new model IDs are now registered in this._models)
            const existingPromises = existingIds.map(async (commId) => {
                const info = states[commId];
                const state = Object.assign({}, info.state || {});
                const existing = await this._models[commId];
                const update = async () => {
                    const deserialized = existing.constructor._deserialize_state
                        ? await existing.constructor._deserialize_state(state, this)
                        : state;
                    existing.set_state(deserialized);
                };
                if (existing.state_change) {
                    existing.state_change = existing.state_change.then(update);
                    await existing.state_change;
                } else {
                    await update();
                }
                return existing;
            });
            await Promise.all([...newPromises, ...existingPromises]);
            this.restoredStatus = true;
            this.restored.emit();
            return;
        }
        // Fallback: per-comm comm_info_request + request_state
        const reply = await this._kernel.requestCommInfo({ target_name: this.comm_target_name });
        const comms = (reply && reply.content && reply.content.comms) || {};
        const commIds = Object.keys(comms);
        const promises = commIds.map((commId) => {
            if (this._models[commId]) {
                return this._models[commId];
            }
            const comm = this._kernel.createComm(this.comm_target_name, commId);
            const statePromise = new Promise((resolve, reject) => {
                comm.onMsg = (msg) => {
                    const data = msg.content && msg.content.data;
                    if (data && data.method === 'update') {
                        const state = Object.assign({}, data.state);
                        base.put_buffers(state, data.buffer_paths || [], msg.buffers || []);
                        resolve(state);
                    }
                };
                comm.onClose = () => reject(new Error(`comm ${commId} closed during fetchAll`));
                comm.send({ method: 'request_state' });
            });
            const modelPromise = statePromise.then((state) =>
                this.new_model(
                    {
                        model_name: state._model_name,
                        model_module: state._model_module,
                        model_module_version: state._model_module_version,
                        model_id: commId,
                        comm: new base.shims.services.Comm(comm),
                    },
                    state
                )
            );
            this._models[commId] = modelPromise;
            return modelPromise;
        });
        await Promise.all(promises);
        this.restoredStatus = true;
        this.restored.emit();
    }

    _requestAllStatesViaControl() {
        const comm = this._kernel.createComm('jupyter.widget.control', base.uuid());
        return new Promise((resolve, reject) => {
            const timer = setTimeout(() => {
                comm.close();
                reject(new Error('widget control request_states timeout'));
            }, 5000);
            comm.onMsg = (msg) => {
                const data = msg && msg.content && msg.content.data;
                if (data && data.method === 'update_states') {
                    clearTimeout(timer);
                    const full = Object.assign({}, data.states || {});
                    base.put_buffers(full, data.buffer_paths || [], msg.buffers || []);
                    comm.close();
                    resolve(full);
                }
            };
            comm.onClose = () => {
                clearTimeout(timer);
                reject(new Error('widget control comm closed'));
            };
            comm.open({}, { version: '1.0.0' }, []);
            comm.send({ method: 'request_states' }, { version: '1.0.0' }, []);
        });
    }

    async handle_comm_open(comm, msg) {
        const data = (msg.content && msg.content.data) || {};
        const state = Object.assign({}, data.state || {});
        base.put_buffers(state, data.buffer_paths || [], msg.buffers || []);
        return await this.new_model(
            {
                model_name: state._model_name,
                model_module: state._model_module,
                model_module_version: state._model_module_version,
                model_id: comm.commId,
                comm: new base.shims.services.Comm(comm),
            },
            state
        );
    }

    async loadClass(className, moduleName, moduleVersion) {
        if (moduleName === '@jupyter-widgets/base') {
            if (base[className]) return base[className];
        }
        if (moduleName === '@jupyter-widgets/controls' || moduleName === '@jupyter-widgets/output') {
            const classic = await loadClassicChunk();
            if (!this._classicBridge) {
                this._classicBridge = classic.attachClassicSupport(this);
            }
            const mod = moduleName === '@jupyter-widgets/controls' ? classic.controls : classic.output;
            if (mod && mod[className]) return mod[className];
            throw new Error(`Class ${className} not found in ${moduleName}`);
        }
        if (this._registry.has(moduleName)) {
            const mod = this._registry.get(moduleName);
            if (mod && mod[className]) return mod[className];
        }
        if (moduleName === 'jupyter-vuetify' && typeof window !== 'undefined' && window.solara) {
            const vuetifyNotLoaded =
                window.solara.vuetifyLoading &&
                window.solara.vuetifyLoading !== 'eager' &&
                typeof window.Vuetify === 'undefined';
            if (vuetifyNotLoaded && VUETIFY_NON_COMPONENT_CLASSES.has(className)) {
                if (className === 'ThemeModel') return LiteThemeModel;
                if (className === 'ThemeColorsModel') return LiteThemeColorsModel;
                const jupyterVue = await requireLoader('jupyter-vue', '^1.0.0');
                if (className === 'HtmlModel' && jupyterVue.HtmlModel) return jupyterVue.HtmlModel;
                if (className === 'VuetifyView' && jupyterVue.VueView) {
                    return getLiteVuetifyViewClass(jupyterVue);
                }
            }
            if (typeof window.solara.ensureVuetify === 'function') {
                await window.solara.ensureVuetify(`${moduleName}/${className}`);
            }
            if (this._registry.has(moduleName)) {
                const mod = this._registry.get(moduleName);
                if (mod && mod[className]) return mod[className];
            }
        }
        const mod = await requireLoader(moduleName, moduleVersion);
        if (moduleName === 'jupyter-vue' && className === 'VueView' && mod && mod.VueView) {
            return getLiteVuetifyViewClass(mod);
        }
        if (mod && mod[className]) {
            return mod[className];
        }
        throw new Error(`Class ${className} not found in module ${moduleName}@${moduleVersion}`);
    }

    new_widget(options, serialized_state = {}) {
        if (
            options.view_name === undefined ||
            options.view_module === undefined ||
            options.view_module_version === undefined
        ) {
            return Promise.reject(new Error('new_widget(...) must be given view information in the options.'));
        }
        const optionsClone = Object.assign({}, options);
        const model_id = optionsClone.model_id || base.uuid();
        optionsClone.model_id = model_id;
        if (!optionsClone.comm) {
            const rawComm = this._kernel.createComm(this.comm_target_name, model_id);
            const commShim = new base.shims.services.Comm(rawComm);
            commShim.open(
                {
                    state: {
                        _model_module: optionsClone.model_module,
                        _model_module_version: optionsClone.model_module_version,
                        _model_name: optionsClone.model_name,
                        _view_module: optionsClone.view_module,
                        _view_module_version: optionsClone.view_module_version,
                        _view_name: optionsClone.view_name,
                    },
                    buffer_paths: [],
                },
                undefined,
                { version: this.comm_target_version },
                []
            );
            optionsClone.comm = commShim;
        }
        return this.new_model(optionsClone, serialized_state).then((model) => {
            if (typeof model.sync === 'function') {
                model.sync('create', model);
            }
            return model;
        });
    }

    new_model(options, serialized_state = {}) {
        return this._createModelWithBarrier(options, serialized_state, null);
    }

    _createModelWithBarrier(options, serialized_state, barrier) {
        const model_id = options.model_id || base.uuid();
        const modelPromise = (async () => {
            if (barrier) {
                await barrier;
            }
            const ModelType = await this.loadClass(
                options.model_name,
                options.model_module,
                options.model_module_version
            );
            const state = ModelType._deserialize_state
                ? await ModelType._deserialize_state(serialized_state, this)
                : serialized_state;
            const model = new ModelType(state, {
                model_id,
                comm: options.comm,
                widget_manager: this,
            });
            model.name = options.model_name;
            model.module = options.model_module;
            model.once('destroy', () => {
                if (this._models[model_id] === modelPromise) {
                    delete this._models[model_id];
                }
            });
            return model;
        })().catch((err) => {
            if (this._models[model_id] === modelPromise) {
                delete this._models[model_id];
            }
            throw err;
        });
        this._models[model_id] = modelPromise;
        return modelPromise;
    }

    get_model(model_id) {
        const p = this._models[model_id];
        if (!p) return Promise.reject(new Error(`Widget model ${model_id} not found`));
        return p;
    }

    create_view(model, options = {}) {
        const viewId = base.uuid();
        const prev = model.state_change || Promise.resolve();
        const viewPromise = prev.then(async () => {
            const viewName = model.get('_view_name');
            const viewModule = model.get('_view_module');
            const viewVersion = model.get('_view_module_version');
            const ViewType = await this.loadClass(viewName, viewModule, viewVersion);
            const view = new ViewType({
                model,
                options,
            });
            await view.render();
            view.once('remove', () => {
                delete model.views[viewId];
            });
            return view;
        });
        model.state_change = viewPromise.catch(() => {});
        model.views[viewId] = viewPromise;
        return viewPromise;
    }

    async display_view(msg, view, options = {}) {
        if (options.el && (view.pWidget || view.luminoWidget)) {
            base.JupyterLuminoWidget.attach(view.pWidget || view.luminoWidget, options.el);
        }
        if (view.el) {
            view.el.setAttribute('data-voila-jupyter-widget', '');
            view.el.addEventListener('jupyterWidgetResize', () => {
                if (typeof globalThis !== 'undefined' && typeof globalThis.__solaraLuminoResize === 'function') {
                    globalThis.__solaraLuminoResize(view.pWidget || view.luminoWidget);
                }
            });
        }
        return view.pWidget || view.luminoWidget || view.el;
    }

    inline_sanitize(s) {
        // Fail-closed HTML escaping before classic-chunk.js attaches ManagerBase.prototype.inline_sanitize
        return base.escapeHtml(s);
    }

    async clearStateLocal() {
        const models = await base.resolvePromisesDict(this._models);
        for (const id of Object.keys(models)) {
            try {
                models[id].close(true);
            } catch (_e) {}
        }
        this._models = Object.create(null);
    }

    async clear_state() {
        const models = await base.resolvePromisesDict(this._models);
        for (const id of Object.keys(models)) {
            try {
                models[id].close(false);
            } catch (_e) {}
        }
        this._models = Object.create(null);
    }

    dispose() {
        this._models = Object.create(null);
    }
}

WidgetManager.applyBufferedThemeColors = function () {
    for (const model of liteThemeColorModels) {
        applyThemeColorsModel(model);
    }
};
