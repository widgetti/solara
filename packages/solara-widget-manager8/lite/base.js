// Zero-dependency @jupyter-widgets/base compatible layer (no Backbone, Underscore, jQuery, or Lumino).

export const JUPYTER_WIDGETS_VERSION = '2.0.0';
export const assign = Object.assign;

export function deepEqual(a, b) {
    if (Object.is(a, b)) return true;
    if (a == null || b == null || typeof a !== 'object' || typeof b !== 'object') return false;
    if (a instanceof Date && b instanceof Date) return a.getTime() === b.getTime();
    if (Array.isArray(a)) {
        if (!Array.isArray(b) || a.length !== b.length) return false;
        for (let i = 0; i < a.length; i++) {
            if (!deepEqual(a[i], b[i])) return false;
        }
        return true;
    }
    if (Array.isArray(b)) return false;
    if (ArrayBuffer.isView(a) && ArrayBuffer.isView(b)) {
        if (a.byteLength !== b.byteLength || a.constructor !== b.constructor) return false;
        const ua = new Uint8Array(a.buffer, a.byteOffset, a.byteLength);
        const ub = new Uint8Array(b.buffer, b.byteOffset, b.byteLength);
        for (let i = 0; i < ua.length; i++) {
            if (ua[i] !== ub[i]) return false;
        }
        return true;
    }
    if (Object.getPrototypeOf(a) !== Object.prototype || Object.getPrototypeOf(b) !== Object.prototype) {
        return false;
    }
    const keysA = Object.keys(a);
    const keysB = Object.keys(b);
    if (keysA.length !== keysB.length) return false;
    for (let i = 0; i < keysA.length; i++) {
        const k = keysA[i];
        if (!Object.prototype.hasOwnProperty.call(b, k) || !deepEqual(a[k], b[k])) return false;
    }
    return true;
}

export function debounce(fn, wait = 0, options = {}) {
    let timer = null;
    let lastArgs = null;
    let lastThis = null;
    let result;
    const leading = Boolean(options && options.leading);
    const trailing = options && options.trailing !== undefined ? Boolean(options.trailing) : true;
    function invoke() {
        const args = lastArgs;
        const ctx = lastThis;
        lastArgs = null;
        lastThis = null;
        result = fn.apply(ctx, args);
        return result;
    }
    function debounced(...args) {
        lastArgs = args;
        lastThis = this;
        const callNow = leading && timer === null;
        if (timer !== null) clearTimeout(timer);
        timer = setTimeout(() => {
            timer = null;
            if (trailing && lastArgs !== null) invoke();
        }, wait);
        if (callNow) return invoke();
        return result;
    }
    debounced.cancel = () => {
        if (timer !== null) {
            clearTimeout(timer);
            timer = null;
        }
        lastArgs = null;
        lastThis = null;
    };
    debounced.flush = () => {
        if (timer !== null) {
            clearTimeout(timer);
            timer = null;
            if (lastArgs !== null) return invoke();
        }
        return result;
    };
    return debounced;
}

export function escapeHtml(str) {
    return String(str == null ? '' : str).replace(
        /[&<>"']/g,
        (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])
    );
}

export function uuid() {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
        return crypto.randomUUID().replace(/-/g, '').toUpperCase();
    }
    return 'xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx'.replace(/x/g, () =>
        Math.floor(Math.random() * 16).toString(16).toUpperCase()
    );
}

export function reject(message, log) {
    return (error) => {
        if (log) console.error(new Error(message));
        return Promise.reject(error);
    };
}

export function resolvePromisesDict(d) {
    const keys = Object.keys(d);
    const values = keys.map((k) => d[k]);
    return Promise.all(values).then((resolved) => {
        const result = {};
        for (let i = 0; i < keys.length; i++) {
            result[keys[i]] = resolved[i];
        }
        return result;
    });
}

export function put_buffers(state, buffer_paths, buffers) {
    if (!buffer_paths || buffer_paths.length === 0) return;
    for (let i = 0; i < buffer_paths.length; i++) {
        const path = buffer_paths[i];
        let buf = buffers[i];
        if (buf instanceof ArrayBuffer) {
            buf = new DataView(buf);
        } else if (ArrayBuffer.isView(buf) && !(buf instanceof DataView)) {
            buf = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
        }
        let target = state;
        for (let j = 0; j < path.length - 1; j++) {
            target = target[path[j]];
        }
        target[path[path.length - 1]] = buf;
    }
}

export function remove_buffers(state) {
    const buffers = [];
    const buffer_paths = [];
    function strip(obj, path) {
        if (obj === null || typeof obj !== 'object') return obj;
        if (obj instanceof ArrayBuffer || ArrayBuffer.isView(obj)) {
            buffers.push(obj);
            buffer_paths.push(path);
            return null;
        }
        if (Array.isArray(obj)) {
            let copied = null;
            for (let i = 0; i < obj.length; i++) {
                const v = obj[i];
                if (v !== null && typeof v === 'object') {
                    const next = strip(v, path.concat(i));
                    if (next !== v) {
                        if (!copied) copied = obj.slice();
                        copied[i] = next;
                    }
                }
            }
            return copied || obj;
        }
        let copied = null;
        for (const k of Object.keys(obj)) {
            const v = obj[k];
            if (v !== null && typeof v === 'object') {
                const next = strip(v, path.concat(k));
                if (next !== v) {
                    if (!copied) copied = Object.assign({}, obj);
                    copied[k] = next;
                }
            }
        }
        return copied || obj;
    }
    const clean = strip(state, []);
    return { state: clean, buffers, buffer_paths };
}

export function unpack_models(value, manager) {
    if (Array.isArray(value)) {
        return Promise.all(value.map((v) => unpack_models(v, manager)));
    }
    if (typeof value === 'string' && value.startsWith('IPY_MODEL_')) {
        return manager.get_model(value.slice(10));
    }
    if (value && typeof value === 'object' && Object.getPrototypeOf(value) === Object.prototype) {
        const out = {};
        for (const k of Object.keys(value)) {
            out[k] = unpack_models(value[k], manager);
        }
        return resolvePromisesDict(out);
    }
    return Promise.resolve(value);
}

// Backbone-compatible Events implementation backed by Map/Set.
export class Events {
    on(names, callback, context) {
        if (!names) return this;
        if (typeof names === 'object') {
            for (const k of Object.keys(names)) {
                this.on(k, names[k], callback);
            }
            return this;
        }
        if (!callback) return this;
        if (!this._events) this._events = new Map();
        const parts = names.includes(' ') ? names.split(/\s+/) : [names];
        for (let i = 0; i < parts.length; i++) {
            const ev = parts[i];
            if (!ev) continue;
            let list = this._events.get(ev);
            if (!list) {
                list = [];
                this._events.set(ev, list);
            }
            list.push({ fn: callback, ctx: context || this, raw: callback });
        }
        return this;
    }

    once(names, callback, context) {
        if (!callback) return this;
        const self = this;
        const wrapper = function (...args) {
            self.off(names, wrapper, context);
            return callback.apply(this, args);
        };
        wrapper._original = callback;
        return this.on(names, wrapper, context);
    }

    off(names, callback, context) {
        if (!this._events) return this;
        if (!names && !callback && !context) {
            this._events.clear();
            return this;
        }
        const keys = names
            ? (names.includes(' ') ? names.split(/\s+/) : [names])
            : Array.from(this._events.keys());
        for (let i = 0; i < keys.length; i++) {
            const ev = keys[i];
            const list = this._events.get(ev);
            if (!list) continue;
            if (!callback && !context) {
                this._events.delete(ev);
                continue;
            }
            const remaining = list.filter(
                (entry) =>
                    (callback && entry.fn !== callback && entry.fn._original !== callback) ||
                    (context && entry.ctx !== context)
            );
            if (remaining.length) this._events.set(ev, remaining);
            else this._events.delete(ev);
        }
        return this;
    }

    trigger(names, ...args) {
        if (!this._events || !names) return this;
        const parts = names.includes(' ') ? names.split(/\s+/) : [names];
        for (let i = 0; i < parts.length; i++) {
            const ev = parts[i];
            const list = this._events.get(ev);
            if (list && list.length) {
                const snap = list.slice();
                for (let j = 0; j < snap.length; j++) {
                    snap[j].fn.apply(snap[j].ctx, args);
                }
            }
            const allList = this._events.get('all');
            if (allList && allList.length) {
                const snap = allList.slice();
                for (let j = 0; j < snap.length; j++) {
                    snap[j].fn.apply(snap[j].ctx, [ev, ...args]);
                }
            }
        }
        return this;
    }

    listenTo(other, names, callback) {
        if (!other || typeof other.on !== 'function') return this;
        if (!this._listeningTo) this._listeningTo = new Set();
        this._listeningTo.add(other);
        other.on(names, callback, this);
        return this;
    }

    listenToOnce(other, names, callback) {
        if (!other || typeof other.once !== 'function') return this;
        if (!this._listeningTo) this._listeningTo = new Set();
        this._listeningTo.add(other);
        other.once(names, callback, this);
        return this;
    }

    stopListening(other, names, callback) {
        if (!this._listeningTo) return this;
        if (other) {
            if (typeof other.off === 'function') other.off(names, callback, this);
            if (!names && !callback) this._listeningTo.delete(other);
        } else {
            for (const target of this._listeningTo) {
                if (typeof target.off === 'function') target.off(null, null, this);
            }
            this._listeningTo.clear();
        }
        return this;
    }
}

function backboneExtend(protoProps, staticProps) {
    const Parent = this;
    class Child extends Parent {}
    if (staticProps) Object.assign(Child, staticProps);
    if (protoProps) Object.assign(Child.prototype, protoProps);
    Child.__super__ = Parent.prototype;
    return Child;
}

let cidCounter = 0;

export class WidgetModel extends Events {
    static serializers = {};
    static extend = backboneExtend;

    constructor(attributes, options) {
        super();
        this.cid = 'lc' + ++cidCounter;
        this.attributes = {};
        this._previousAttributes = {};
        this.changed = {};
        this._buffered_state_diff = {};
        this._pending_msgs = 0;
        this._msg_buffer = null;
        this._msg_buffer_callbacks = null;
        this.state_change = Promise.resolve();
        this.views = Object.create(null);
        this.comm_live = false;

        const opts = options || {};
        this.widget_manager = opts.widget_manager;
        this.model_id = opts.model_id || uuid();
        this.comm = opts.comm;
        this.name = (attributes && attributes._model_name) || '';
        this.module = (attributes && attributes._model_module) || '';

        const defs = typeof this.defaults === 'function' ? this.defaults() : this.defaults;
        if (defs) Object.assign(this.attributes, defs);
        if (attributes) Object.assign(this.attributes, attributes);
        this._previousAttributes = Object.assign({}, this.attributes);

        this.initialize(this.attributes, opts);
    }

    defaults() {
        return {
            _model_module: '@jupyter-widgets/base',
            _model_name: 'WidgetModel',
            _model_module_version: JUPYTER_WIDGETS_VERSION,
            _view_module: '@jupyter-widgets/base',
            _view_name: null,
            _view_module_version: JUPYTER_WIDGETS_VERSION,
            _view_count: null,
        };
    }

    initialize(attributes, options) {
        const opts = options || {};
        this.widget_manager = opts.widget_manager || this.widget_manager;
        this.model_id = opts.model_id || this.model_id;
        this.comm = opts.comm || this.comm;
        if (this.comm) {
            this.comm_live = true;
            this.comm.on_msg(this._handle_comm_msg.bind(this));
            this.comm.on_close(this._handle_comm_closed.bind(this));
        }
    }

    get(attr) {
        return this.attributes[attr];
    }

    has(attr) {
        return this.attributes[attr] !== undefined && this.attributes[attr] !== null;
    }

    keys() {
        return Object.keys(this.attributes);
    }

    toJSON() {
        return Object.assign({}, this.attributes);
    }

    get_state(_drop_defaults) {
        return Object.assign({}, this.attributes);
    }

    previous(attr) {
        return this._previousAttributes[attr];
    }

    previousAttributes() {
        return Object.assign({}, this._previousAttributes);
    }

    hasChanged(attr) {
        if (attr == null) return Object.keys(this.changed).length > 0;
        return Object.prototype.hasOwnProperty.call(this.changed, attr);
    }

    changedAttributes(diff) {
        if (!diff) {
            return this.hasChanged() ? Object.assign({}, this.changed) : false;
        }
        let changed = false;
        for (const k of Object.keys(diff)) {
            if (!deepEqual(this.attributes[k], diff[k])) {
                if (!changed) changed = {};
                changed[k] = diff[k];
            }
        }
        return changed;
    }

    on_some_change(keys, callback, context) {
        this.on(
            'change',
            (...args) => {
                if (keys.some(this.hasChanged, this)) {
                    callback.apply(context || this, args);
                }
            },
            context || this
        );
    }

    unset(attr, options) {
        return this.set(attr, undefined, options);
    }

    sync(method, model, options = {}) {
        if (!this.comm_live || !this.comm) return false;
        const attrs = method === 'patch' ? options.attrs : (model || this).get_state(options.drop_defaults);
        if (attrs && Object.keys(attrs).length > 0) {
            this._send_sync_message(attrs, options.callbacks);
        }
        return true;
    }

    set(key, val, options) {
        if (key == null) return this;
        let attrs;
        let opts;
        if (typeof key === 'object') {
            attrs = key;
            opts = val || {};
        } else {
            attrs = { [key]: val };
            opts = options || {};
        }
        const silent = Boolean(opts.silent);
        const fromServer = Boolean(opts._fromServer);
        const changes = [];
        this._previousAttributes = Object.assign({}, this.attributes);
        this.changed = {};

        for (const k of Object.keys(attrs)) {
            const nextVal = attrs[k];
            const prevVal = this.attributes[k];
            if (!deepEqual(prevVal, nextVal)) {
                this.attributes[k] = nextVal;
                this.changed[k] = nextVal;
                changes.push(k);
                if (!fromServer) {
                    this._buffered_state_diff[k] = nextVal;
                }
            }
        }

        if (!silent && changes.length > 0) {
            for (let i = 0; i < changes.length; i++) {
                const k = changes[i];
                this.trigger('change:' + k, this, this.attributes[k], opts);
            }
            this.trigger('change', this, opts);
        }
        return this;
    }

    set_state(state) {
        this.set(state, { _fromServer: true });
    }

    _handle_comm_msg(msg) {
        const data = msg && msg.content && msg.content.data;
        if (!data) return Promise.resolve();
        const method = data.method;
        if (method === 'update' || method === 'echo_update') {
            if (!data.state) return Promise.resolve();
            const state = Object.assign({}, data.state);
            put_buffers(state, data.buffer_paths || [], msg.buffers || []);
            this.state_change = this.state_change
                .then(() => this.constructor._deserialize_state(state, this.widget_manager))
                .then((deserialized) => {
                    if (method === 'echo_update') {
                        // Drop echoed updates when newer local edits are buffered or in flight
                        for (const k of Object.keys(deserialized)) {
                            if (
                                (this._msg_buffer && Object.prototype.hasOwnProperty.call(this._msg_buffer, k)) ||
                                Object.prototype.hasOwnProperty.call(this._buffered_state_diff, k)
                            ) {
                                delete deserialized[k];
                            }
                        }
                        if (this._pending_msgs > 0) {
                            return;
                        }
                    }
                    if (Object.keys(deserialized).length > 0) {
                        this.set(deserialized, { _fromServer: true });
                    }
                })
                .catch((err) => {
                    console.error('WidgetModel state update failed:', err);
                });
            return this.state_change;
        } else if (method === 'custom') {
            this.trigger('msg:custom', data.content, msg.buffers || []);
        }
        return Promise.resolve();
    }

    _handle_comm_closed() {
        this.trigger('comm:close');
        this.close(true);
    }

    serialize(state) {
        const serializers = this.constructor.serializers || {};
        const out = {};
        for (const k of Object.keys(state)) {
            const v = state[k];
            const serializeFn = serializers[k] && serializers[k].serialize;
            if (serializeFn) {
                out[k] = serializeFn(v, this);
            } else if (v && typeof v === 'object' && v.model_id && v.widget_manager) {
                out[k] = 'IPY_MODEL_' + v.model_id;
            } else {
                out[k] = v;
            }
        }
        return out;
    }

    _send_sync_message(attrs, callbacks) {
        if (!this.comm_live || !this.comm) return;
        const serialized = this.serialize(attrs);
        const { state, buffers, buffer_paths } = remove_buffers(serialized);
        const baseCb = callbacks || this.callbacks() || {};
        const origStatus = baseCb.iopub && baseCb.iopub.status;
        this._pending_msgs++;
        const wrappedCb = Object.assign({}, baseCb, {
            iopub: Object.assign({}, baseCb.iopub || {}, {
                status: (msg) => {
                    if (origStatus) origStatus(msg);
                    if (msg && msg.content && msg.content.execution_state === 'idle') {
                        this._pending_msgs = Math.max(0, this._pending_msgs - 1);
                        if (this._pending_msgs === 0 && this._msg_buffer !== null) {
                            const nextAttrs = this._msg_buffer;
                            const nextCb = this._msg_buffer_callbacks;
                            this._msg_buffer = null;
                            this._msg_buffer_callbacks = null;
                            this._send_sync_message(nextAttrs, nextCb);
                        }
                    }
                },
            }),
        });
        this.comm.send(
            { method: 'update', state, buffer_paths },
            wrappedCb,
            { version: JUPYTER_WIDGETS_VERSION },
            buffers
        );
    }

    save_changes(callbacks) {
        if (!this.comm_live) return;
        const diff = this._buffered_state_diff;
        if (!diff || Object.keys(diff).length === 0) return;
        this._buffered_state_diff = {};
        if (this._pending_msgs > 0) {
            this._msg_buffer = Object.assign(this._msg_buffer || {}, diff);
            this._msg_buffer_callbacks = callbacks || this._msg_buffer_callbacks;
            return;
        }
        this._send_sync_message(diff, callbacks);
    }

    send(content, callbacks, buffers) {
        if (!this.comm_live || !this.comm) return;
        this.comm.send(
            { method: 'custom', content },
            callbacks || this.callbacks(),
            {},
            buffers || []
        );
    }

    callbacks(view) {
        return (this.widget_manager && this.widget_manager.callbacks(view)) || {};
    }

    close(comm_closed = false) {
        if (this._closed) return Promise.resolve();
        this._closed = true;
        if (this.comm && !comm_closed) {
            try {
                this.comm.close();
            } catch (_e) {}
        }
        this.comm_live = false;
        this.comm = undefined;
        this.trigger('destroy', this);
        this.stopListening();
        this.off();
        const viewPromises = Object.values(this.views || {});
        this.views = Object.create(null);
        return Promise.all(
            viewPromises.map((vp) =>
                Promise.resolve(vp).then((v) => {
                    if (v && typeof v.remove === 'function') v.remove();
                }).catch(() => {})
            )
        ).then(() => undefined);
    }

    static _deserialize_state(state, manager) {
        const serializers = this.serializers || {};
        const promises = {};
        for (const k of Object.keys(state)) {
            const deser = serializers[k] && serializers[k].deserialize;
            promises[k] = deser ? deser(state[k], manager) : state[k];
        }
        return resolvePromisesDict(promises);
    }
}

export class DOMWidgetModel extends WidgetModel {
    static serializers = {
        ...WidgetModel.serializers,
        layout: { deserialize: unpack_models },
        style: { deserialize: unpack_models },
    };

    defaults() {
        return {
            ...super.defaults(),
            _dom_classes: [],
            tabbable: null,
            tooltip: null,
            layout: null,
        };
    }
}

export class LayoutModel extends WidgetModel {
    defaults() {
        return {
            ...super.defaults(),
            _model_name: 'LayoutModel',
            _view_name: 'LayoutView',
        };
    }
}

export class StyleModel extends WidgetModel {
    defaults() {
        return {
            ...super.defaults(),
            _model_name: 'StyleModel',
            _view_name: 'StyleView',
        };
    }
}

export class WidgetView extends Events {
    static extend = backboneExtend;

    constructor(parameters) {
        super();
        const params = parameters || {};
        this.cid = 'lv' + ++cidCounter;
        this.model = params.model;
        this.options = params.options || params;
        this.tagName = this.tagName || 'div';
        this.el = document.createElement(this.tagName);
        if (this.className) this.el.className = this.className;
        this._resolveDisplayed = null;
        this.displayed = new Promise((resolve) => {
            this._resolveDisplayed = resolve;
        });
        this.initialize(params);
    }

    initialize(_options) {}
    render() {
        return this;
    }
    update() {}
    send(content, buffers) {
        this.model.send(content, this.callbacks(), buffers);
    }
    touch() {
        this.model.save_changes(this.callbacks());
    }
    callbacks() {
        return this.model.callbacks(this);
    }
    create_child_view(childModel, options) {
        const opts = Object.assign({ parent: this }, options);
        return this.model.widget_manager.create_view(childModel, opts);
    }
    trigger_displayed() {
        if (this._resolveDisplayed) {
            this._resolveDisplayed(this);
            this._resolveDisplayed = null;
        }
        this.trigger('displayed', this);
    }
    remove() {
        this.trigger('remove', this);
        this.stopListening();
        this.off();
        if (this.el && this.el.parentNode) {
            this.el.parentNode.removeChild(this.el);
        }
        return this;
    }
}

export class DOMWidgetView extends WidgetView {
    initialize(options) {
        super.initialize(options);
        const view = this;
        if (typeof globalThis !== 'undefined' && typeof globalThis.__solaraCreateLuminoWidget === 'function') {
            this.luminoWidget = globalThis.__solaraCreateLuminoWidget(view);
            this.pWidget = this.luminoWidget;
            this.lmWidget = this.luminoWidget;
            if (this.luminoWidget && this.luminoWidget.node) {
                this.el = this.luminoWidget.node;
            }
        } else {
            const el = this.el;
            if (el && el.classList) {
                el.classList.add('lm-Widget', 'p-Widget');
            }
            this.pWidget = {
                node: el,
                isAttached: false,
                isDisposed: false,
                title: { label: '', iconClass: '', closable: false, caption: '', className: '', dataset: {} },
                _solaraView: view,
                addClass(name) {
                    if (el && name) el.classList.add(name);
                },
                removeClass(name) {
                    if (el && name) el.classList.remove(name);
                },
                hasClass(name) {
                    return Boolean(el && name && el.classList.contains(name));
                },
                show() {
                    if (el) el.style.display = '';
                },
                hide() {
                    if (el) el.style.display = 'none';
                },
                dispose() {
                    if (this.isDisposed) return;
                    this.isDisposed = true;
                    view.remove();
                },
            };
            this.luminoWidget = this.pWidget;
            this.lmWidget = this.pWidget;
        }
        this._layoutModel = null;
        this._appliedLayoutProps = new Set();
        this.el.classList.add('jupyter-widgets');
        this.listenTo(this.model, 'change:_dom_classes', this.update_classes);
        this.listenTo(this.model, 'change:layout', this.setLayout);
        this.update_classes();
        this.setLayout();
    }

    update_classes() {
        const classes = this.model.get('_dom_classes') || [];
        const prev = this.model.previous('_dom_classes') || [];
        for (const c of prev) {
            if (c) this.el.classList.remove(c);
        }
        for (const c of classes) {
            if (c) this.el.classList.add(c);
        }
    }

    setLayout() {
        if (this._layoutModel) {
            this.stopListening(this._layoutModel);
            for (const cssProp of this._appliedLayoutProps) {
                if (this.el && this.el.style) this.el.style.removeProperty(cssProp);
            }
            this._appliedLayoutProps.clear();
            this._layoutModel = null;
        }
        const layout = this.model.get('layout');
        if (!layout) return;
        this._layoutModel = layout;
        const applyLayout = () => {
            if (!this.el || !this.el.style) return;
            for (const k of layout.keys()) {
                if (k.startsWith('_')) continue;
                const cssProp = k.replace(/_/g, '-');
                const val = layout.get(k);
                if (val == null || val === '') {
                    this.el.style.removeProperty(cssProp);
                    this._appliedLayoutProps.delete(cssProp);
                } else {
                    this.el.style.setProperty(cssProp, String(val));
                    this._appliedLayoutProps.add(cssProp);
                }
            }
        };
        applyLayout();
        this.listenTo(layout, 'change', applyLayout);
    }

    processLuminoMessage(msg) {
        if (!msg) return;
        switch (msg.type) {
            case 'after-attach':
            case 'after-show':
                this.trigger_displayed();
                break;
            case 'resize':
                this.trigger('resize', msg);
                break;
        }
    }

    processPhosphorMessage(msg) {
        this.processLuminoMessage(msg);
    }

    remove() {
        if (this._removing) return this;
        this._removing = true;
        try {
            if (this.luminoWidget && typeof this.luminoWidget.dispose === 'function' && !this.luminoWidget.isDisposed) {
                this.luminoWidget.dispose();
            }
            return super.remove();
        } finally {
            this._removing = false;
        }
    }
}

export class LayoutView extends WidgetView {
    initialize(parameters) {
        this._traitNames = [];
        super.initialize(parameters);
        for (const key of this.model.keys()) {
            if (key.startsWith('_')) continue;
            this.registerTrait(key);
        }
        this.listenTo(this.model, 'change', () => {
            const changed = this.model.changedAttributes();
            if (!changed) return;
            for (const key of Object.keys(changed)) {
                if (key.startsWith('_')) continue;
                if (!this._traitNames.includes(key)) {
                    this.registerTrait(key);
                    this.handleChange(key, changed[key]);
                }
            }
        });
        this.layout();
    }

    registerTrait(trait) {
        this._traitNames.push(trait);
        this.listenTo(this.model, 'change:' + trait, (_model, value) => {
            this.handleChange(trait, value);
        });
    }

    css_name(trait) {
        return trait.replace(/_/g, '-');
    }

    handleChange(trait, value) {
        const parent = this.options && this.options.parent;
        if (!parent || !parent.el || !parent.el.style) return;
        const cssProp = this.css_name(trait);
        if (value == null || value === '') {
            parent.el.style.removeProperty(cssProp);
        } else {
            parent.el.style.setProperty(cssProp, String(value));
        }
    }

    layout() {
        for (const trait of this._traitNames) {
            this.handleChange(trait, this.model.get(trait));
        }
    }

    unlayout() {
        const parent = this.options && this.options.parent;
        if (!parent || !parent.el || !parent.el.style) return;
        for (const trait of this._traitNames) {
            parent.el.style.removeProperty(this.css_name(trait));
        }
    }
}

export class StyleView extends WidgetView {
    initialize(parameters) {
        this._traitNames = [];
        super.initialize(parameters);
        const styleProperties = (this.model && this.model.constructor && this.model.constructor.styleProperties) || {};
        for (const key of Object.keys(styleProperties)) {
            this.registerTrait(key);
        }
        this.style();
    }

    registerTrait(trait) {
        this._traitNames.push(trait);
        this.listenTo(this.model, 'change:' + trait, (_model, value) => {
            this.handleChange(trait, value);
        });
    }

    handleChange(trait, value) {
        const parent = this.options && this.options.parent;
        if (!parent || !parent.el) return;
        const styleProperties = (this.model && this.model.constructor && this.model.constructor.styleProperties) || {};
        const spec = styleProperties[trait];
        if (!spec) return;
        const elements = spec.selector ? parent.el.querySelectorAll(spec.selector) : [parent.el];
        for (let i = 0; i < elements.length; i++) {
            if (!elements[i] || !elements[i].style) continue;
            if (value == null) {
                elements[i].style.removeProperty(spec.attribute);
            } else {
                elements[i].style.setProperty(spec.attribute, String(value));
            }
        }
    }

    style() {
        for (const trait of this._traitNames) {
            this.handleChange(trait, this.model.get(trait));
        }
    }

    unstyle() {
        const parent = this.options && this.options.parent;
        if (!parent || !parent.el) return;
        const styleProperties = (this.model && this.model.constructor && this.model.constructor.styleProperties) || {};
        for (const trait of this._traitNames) {
            const spec = styleProperties[trait];
            if (!spec) continue;
            const elements = spec.selector ? parent.el.querySelectorAll(spec.selector) : [parent.el];
            for (let i = 0; i < elements.length; i++) {
                if (elements[i] && elements[i].style) {
                    elements[i].style.removeProperty(spec.attribute);
                }
            }
        }
    }
}

export class ViewList {
    constructor(create_view, remove_view, context) {
        this.initialize(create_view, remove_view, context);
    }
    initialize(create_view, remove_view, context) {
        this._handler_context = context;
        this._models = [];
        this.views = [];
        this._create_view = create_view;
        this._remove_view = remove_view || ((view) => view.remove());
    }
    update(new_models, create_view, remove_view, context) {
        const remove = remove_view || this._remove_view;
        const create = create_view || this._create_view;
        const ctx = context || this._handler_context;
        let i = 0;
        for (; i < new_models.length; i++) {
            if (i >= this._models.length || new_models[i] !== this._models[i]) break;
        }
        const first_removed = i;
        const removed = this.views.splice(first_removed, this.views.length - first_removed);
        for (let j = 0; j < removed.length; j++) {
            Promise.resolve(removed[j]).then((v) => remove.call(ctx, v));
        }
        for (; i < new_models.length; i++) {
            this.views.push(Promise.resolve(create.call(ctx, new_models[i], i)));
        }
        this._models = new_models.slice();
        return Promise.all(this.views);
    }
    remove() {
        return Promise.all(this.views).then((views) => {
            views.forEach((v) => this._remove_view.call(this._handler_context, v));
            this.views = [];
            this._models = [];
        });
    }
    dispose() {
        this.views = null;
        this._models = null;
    }
}

export const JupyterLuminoWidget = {
    attach(widget, host) {
        if (!widget || !host) return;
        if (
            typeof globalThis !== 'undefined' &&
            typeof globalThis.__solaraLuminoAttach === 'function' &&
            typeof widget.processMessage === 'function'
        ) {
            globalThis.__solaraLuminoAttach(widget, host);
            return;
        }
        const node = widget.node || widget;
        if (node && node.nodeType) {
            host.appendChild(node);
            widget.isAttached = true;
            if (widget._solaraView && typeof widget._solaraView.trigger_displayed === 'function') {
                widget._solaraView.trigger_displayed();
            }
        }
    },
    detach(widget) {
        if (!widget) return;
        if (
            typeof globalThis !== 'undefined' &&
            typeof globalThis.__solaraLuminoDetach === 'function' &&
            typeof widget.processMessage === 'function'
        ) {
            globalThis.__solaraLuminoDetach(widget);
            return;
        }
        const node = widget.node || widget;
        if (node && node.parentNode) {
            node.parentNode.removeChild(node);
        }
        widget.isAttached = false;
    },
};
export const JupyterPhosphorWidget = JupyterLuminoWidget;

export class ClassicCommShim {
    constructor(jsServicesComm) {
        this.jsServicesComm = jsServicesComm;
    }
    get comm_id() {
        return this.jsServicesComm.commId;
    }
    get target_name() {
        return this.jsServicesComm.targetName;
    }
    open(data, callbacks, metadata, buffers) {
        return this.jsServicesComm.open(data, metadata, buffers, callbacks) || '';
    }
    send(data, callbacks, metadata, buffers) {
        if (this.jsServicesComm.isDisposed) return '';
        return this.jsServicesComm.send(data, metadata, buffers, callbacks) || '';
    }
    close(data, callbacks, metadata, buffers) {
        if (this.jsServicesComm.isDisposed) return '';
        return this.jsServicesComm.close(data, metadata, buffers, callbacks) || '';
    }
    on_msg(callback) {
        this.jsServicesComm.onMsg = callback;
    }
    on_close(callback) {
        this.jsServicesComm.onClose = callback;
    }
}

export const shims = {
    services: {
        Comm: ClassicCommShim,
    },
};
