import assert from 'node:assert/strict';
import test from 'node:test';

import { amdDefine, amdRequire, loadModule, registerLazyAmd } from './amd.js';
import {
    ClassicCommShim,
    DOMWidgetModel,
    DOMWidgetView,
    Events,
    LayoutModel,
    LayoutView,
    StyleModel,
    StyleView,
    ViewList,
    WidgetModel,
    WidgetView,
    debounce,
    deepEqual,
    put_buffers,
    remove_buffers,
    unpack_models,
} from './base.js';
import { LiteKernelConnection, deserializeBinaryMessage, serializeBinaryMessage } from './kernel.js';
import { WidgetManager } from './manager.js';

// --- AMD tests ---

test('amd: synchronous 0-dep define, relative deps, map, toUrl, and re-definition', async () => {
    amdDefine('mod/a', [], () => ({ val: 1 }));
    assert.equal(amdRequire.defined('mod/a'), true);
    assert.deepEqual(amdRequire('mod/a'), { val: 1 });

    amdDefine('mod/b', ['./a'], (a) => ({ val: a.val + 1 }));
    const b = await loadModule('mod/b');
    assert.deepEqual(b, { val: 2 });

    // Re-defining a module (as echarts.vue does for "vue") replaces exports cleanly
    amdDefine('mod/a', [], () => ({ val: 42 }));
    assert.deepEqual(amdRequire('mod/a'), { val: 42 });

    amdRequire.config({
        baseUrl: '/jupyter',
        map: { '*': { 'alias-mod': 'mod/b' } },
        paths: { 'cdn-pkg': 'https://example.invalid/pkg' },
    });
    assert.deepEqual(await loadModule('alias-mod'), { val: 2 });
    assert.equal(amdRequire.toUrl('cdn-pkg/file.wasm'), 'https://example.invalid/pkg/file.wasm');

    let lazyCalls = 0;
    registerLazyAmd('lazy/chunk', async () => {
        lazyCalls++;
        return { loaded: true };
    });
    assert.equal(amdRequire.defined('lazy/chunk'), true);
    assert.equal(lazyCalls, 0);
    const [r1, r2] = await Promise.all([loadModule('lazy/chunk'), loadModule('lazy/chunk')]);
    assert.equal(lazyCalls, 1);
    assert.deepEqual(r1, { loaded: true });
    assert.equal(r1, r2);
});

// --- Base tests ---

test('base: Events on/once/off/trigger/all/listenTo/stopListening', () => {
    const src = new Events();
    const listener = new Events();
    const seen = [];

    src.on('ping', (x) => seen.push(['ping', x]));
    src.once('ping', (x) => seen.push(['once', x]));
    src.on('all', (ev, x) => seen.push(['all', ev, x]));
    listener.listenTo(src, 'ping', (x) => seen.push(['listen', x]));

    src.trigger('ping', 1);
    src.trigger('ping', 2);
    listener.stopListening(src);
    src.trigger('ping', 3);

    assert.deepEqual(seen, [
        ['ping', 1],
        ['once', 1],
        ['listen', 1],
        ['all', 'ping', 1],
        ['ping', 2],
        ['listen', 2],
        ['all', 'ping', 2],
        ['ping', 3],
        ['all', 'ping', 3],
    ]);
});

test('base: remove_buffers and put_buffers round-trip nested binary views', () => {
    const bytes = new Uint8Array([10, 20, 30, 40]);
    const original = { a: 1, nested: { arr: [0, bytes] } };
    const { state, buffers, buffer_paths } = remove_buffers(original);

    assert.equal(buffers.length, 1);
    assert.deepEqual(buffer_paths, [['nested', 'arr', 1]]);
    assert.equal(state.nested.arr[1], null);
    // Original object must not be mutated
    assert.equal(original.nested.arr[1], bytes);

    put_buffers(state, buffer_paths, buffers);
    assert.ok(state.nested.arr[1] instanceof DataView);
    assert.deepEqual(Array.from(new Uint8Array(state.nested.arr[1].buffer)), [10, 20, 30, 40]);
});

test('base: unpack_models resolves nested IPY_MODEL_ references', async () => {
    const fakeManager = {
        get_model: async (id) => ({ resolvedId: id }),
    };
    const res = await unpack_models(
        { child: 'IPY_MODEL_abc', list: ['IPY_MODEL_def', 'plain'], num: 7 },
        fakeManager
    );
    assert.deepEqual(res, {
        child: { resolvedId: 'abc' },
        list: [{ resolvedId: 'def' }, 'plain'],
        num: 7,
    });
});

test('base: WidgetModel state_change queue, pending_msgs, echo_update suppression, and changedAttributes', async () => {
    const sent = [];
    let onMsgCb = null;
    const fakeComm = {
        comm_id: 'm1',
        target_name: 'jupyter.widget',
        send(data, callbacks) {
            sent.push({ data, callbacks });
        },
        close() {},
        on_msg(cb) {
            onMsgCb = cb;
        },
        on_close() {},
    };

    class AsyncModel extends WidgetModel {
        static serializers = {
            value: {
                deserialize: async (v) => {
                    await new Promise((r) => setTimeout(r, v === 'slow' ? 20 : 1));
                    return v;
                },
            },
        };
    }

    const model = new AsyncModel({ value: 'init' }, { model_id: 'm1', comm: fakeComm });
    assert.equal(model.hasChanged(), false);
    assert.equal(model.changedAttributes(), false);

    // Rapid client edits: second edit buffers while first is in flight
    model.set('value', 'a');
    assert.deepEqual(model.changedAttributes(), { value: 'a' });
    model.save_changes();
    assert.equal(sent.length, 1);
    assert.equal(model._pending_msgs, 1);

    model.set('value', 'ab');
    model.save_changes();
    assert.equal(sent.length, 1); // buffered until idle

    // Stale echo_update from server while _pending_msgs > 0 must be ignored
    await onMsgCb({ content: { data: { method: 'echo_update', state: { value: 'a' } } }, buffers: [] });
    assert.equal(model.get('value'), 'ab');

    // Status idle for first msg flushes buffered second edit
    sent[0].callbacks.iopub.status({ content: { execution_state: 'idle' } });
    assert.equal(sent.length, 2);
    assert.deepEqual(sent[1].data.state, { value: 'ab' });
    assert.equal(model._pending_msgs, 1);
    sent[1].callbacks.iopub.status({ content: { execution_state: 'idle' } });
    assert.equal(model._pending_msgs, 0);

    // Out-of-order async deserialization still applies in arrival order
    const p1 = onMsgCb({ content: { data: { method: 'update', state: { value: 'slow' } } }, buffers: [] });
    const p2 = onMsgCb({ content: { data: { method: 'update', state: { value: 'fast' } } }, buffers: [] });
    await Promise.all([p1, p2]);
    assert.equal(model.get('value'), 'fast');
});

test('base: WidgetView.remove triggers remove event and ViewList cleans up removed items', async () => {
    const prevDoc = globalThis.document;
    globalThis.document = {
        createElement: (tag) => ({ tagName: tag, className: '', parentNode: null }),
    };
    try {
        const removedEvents = [];
        const view = new WidgetView({ model: {} });
        view.once('remove', () => removedEvents.push('removed'));
        view.remove();
        assert.deepEqual(removedEvents, ['removed']);

        const removedViews = [];
        const vl = new ViewList(
            (m) => ({ m, remove: () => removedViews.push(m) }),
            (v) => v.remove()
        );
        await vl.update(['a', 'b', 'c']);
        await vl.update(['a', 'd']);
        assert.deepEqual(removedViews, ['b', 'c']);
        await vl.remove();
        assert.deepEqual(removedViews, ['b', 'c', 'a', 'd']);
    } finally {
        globalThis.document = prevDoc;
    }
});

// --- Kernel tests ---

test('kernel: binary message serialize/deserialize round-trip', () => {
    const b1 = new Uint8Array([1, 2, 3]);
    const b2 = new Uint8Array([250, 251, 252, 253]);
    const msg = {
        header: { msg_id: 'id1', msg_type: 'comm_msg' },
        content: { comm_id: 'c1', data: { ok: true } },
        buffers: [b1, b2],
    };
    const wire = serializeBinaryMessage(msg);
    const decoded = deserializeBinaryMessage(wire);
    assert.equal(decoded.header.msg_id, 'id1');
    assert.deepEqual(decoded.content, msg.content);
    assert.equal(decoded.buffers.length, 2);
    assert.deepEqual(
        Array.from(new Uint8Array(decoded.buffers[0].buffer, decoded.buffers[0].byteOffset, decoded.buffers[0].byteLength)),
        [1, 2, 3]
    );
    assert.deepEqual(
        Array.from(new Uint8Array(decoded.buffers[1].buffer, decoded.buffers[1].byteOffset, decoded.buffers[1].byteLength)),
        [250, 251, 252, 253]
    );
});

test('kernel: zero-delay first reconnect and pending status callback flush on close', async () => {
    const sockets = [];
    class FakeWebSocket {
        constructor(url) {
            this.url = url;
            this.readyState = 0;
            this.sent = [];
            this._listeners = {};
            sockets.push(this);
        }
        addEventListener(type, fn) {
            (this._listeners[type] = this._listeners[type] || []).push(fn);
        }
        send(data) {
            this.sent.push(data);
        }
        close() {
            this.readyState = 3;
        }
        _emit(type, ev = {}) {
            if (type === 'open') this.readyState = 1;
            if (type === 'close') this.readyState = 3;
            for (const fn of this._listeners[type] || []) fn(ev);
        }
    }

    const prevWin = globalThis.window;
    globalThis.window = { location: { href: 'http://localhost:8765/' }, WebSocket: FakeWebSocket };
    try {
        const kernel = new LiteKernelConnection('/jupyter/', 'k1', { WebSocket: FakeWebSocket });
        assert.equal(sockets.length, 1);
        sockets[0]._emit('open');
        assert.equal(kernel.connectionStatus, 'connected');

        // Send a WidgetModel update, then drop socket before server sends idle status
        const comm = kernel.createComm('jupyter.widget', 'c1');
        const model = new WidgetModel({ val: 0 }, { model_id: 'c1', comm: new ClassicCommShim(comm) });
        model.set('val', 1);
        model.save_changes();
        assert.equal(model._pending_msgs, 1);

        // Drop socket: pending status callback flushes so _pending_msgs drops to 0, and reconnect runs with 0ms delay
        sockets[0]._emit('close', { code: 1006 });
        assert.equal(model._pending_msgs, 0);
        await new Promise((r) => setTimeout(r, 20));
        assert.equal(sockets.length, 2);

        // Once kernel reports status 'dead', closing the socket must not reconnect
        sockets[1]._emit('open');
        await kernel._handleMessage({
            channel: 'iopub',
            header: { msg_id: 's_dead', msg_type: 'status' },
            parent_header: {},
            content: { execution_state: 'dead' },
        });
        sockets[1]._emit('close', { code: 1000 });
        await new Promise((r) => setTimeout(r, 20));
        assert.equal(sockets.length, 2);
        assert.equal(kernel.connectionStatus, 'disconnected');

        kernel.dispose();
    } finally {
        globalThis.window = prevWin;
    }
});

// --- Manager fetchAll test ---

test('manager: fetchAll uses single-RTT jupyter.widget.control request_states and updates existing models', async () => {
    const sent = [];
    class FakeWebSocket {
        constructor() {
            this.readyState = 1;
            this._listeners = {};
            setTimeout(() => this._emit('open'), 0);
        }
        addEventListener(type, fn) {
            (this._listeners[type] = this._listeners[type] || []).push(fn);
        }
        send(raw) {
            const msg = JSON.parse(raw);
            sent.push(msg);
            if (msg.header.msg_type === 'comm_msg' && msg.content.data.method === 'request_states') {
                const commId = msg.content.comm_id;
                const reply = {
                    header: { msg_id: 'r1', msg_type: 'comm_msg' },
                    content: {
                        comm_id: commId,
                        data: {
                            method: 'update_states',
                            states: {
                                m_existing: {
                                    model_name: 'WidgetModel',
                                    model_module: '@jupyter-widgets/base',
                                    model_module_version: '2.0.0',
                                    state: {
                                        _model_name: 'WidgetModel',
                                        _model_module: '@jupyter-widgets/base',
                                        _model_module_version: '2.0.0',
                                        val: 100,
                                    },
                                },
                                m_new: {
                                    model_name: 'WidgetModel',
                                    model_module: '@jupyter-widgets/base',
                                    model_module_version: '2.0.0',
                                    state: {
                                        _model_name: 'WidgetModel',
                                        _model_module: '@jupyter-widgets/base',
                                        _model_module_version: '2.0.0',
                                        val: 42,
                                    },
                                },
                            },
                            buffer_paths: [],
                        },
                    },
                    buffers: [],
                };
                setTimeout(() => this._emit('message', { data: JSON.stringify(reply) }), 0);
            }
        }
        close() {
            this.readyState = 3;
        }
        _emit(type, ev = {}) {
            for (const fn of this._listeners[type] || []) fn(ev);
        }
    }

    const prevWin = globalThis.window;
    globalThis.window = { location: { href: 'http://localhost:8765/' }, WebSocket: FakeWebSocket };
    try {
        const kernel = new LiteKernelConnection('/jupyter/', 'k2', { WebSocket: FakeWebSocket });
        const manager = new WidgetManager(
            { sessionContext: { session: { kernel } } },
            { latexTypesetter: { typeset() {} } },
            {}
        );
        const existing = await manager.new_model(
            {
                model_name: 'WidgetModel',
                model_module: '@jupyter-widgets/base',
                model_module_version: '2.0.0',
                model_id: 'm_existing',
            },
            { val: 1 }
        );
        assert.equal(existing.get('val'), 1);

        await manager.fetchAll();
        assert.equal(existing.get('val'), 100);
        const created = await manager.get_model('m_new');
        assert.equal(created.get('val'), 42);
        assert.equal(manager.kernel, kernel);

        kernel.dispose();
    } finally {
        globalThis.window = prevWin;
    }
});

test('manager: fetchAll resolves forward IPY_MODEL references across existing and new models', async () => {
    class FakeWebSocket {
        constructor() {
            this.readyState = 1;
            this._listeners = {};
            setTimeout(() => this._emit('open'), 0);
        }
        addEventListener(type, fn) {
            (this._listeners[type] = this._listeners[type] || []).push(fn);
        }
        send(raw) {
            const msg = JSON.parse(raw);
            if (msg.header.msg_type === 'comm_msg' && msg.content.data.method === 'request_states') {
                const commId = msg.content.comm_id;
                const reply = {
                    header: { msg_id: 'r2', msg_type: 'comm_msg' },
                    content: {
                        comm_id: commId,
                        data: {
                            method: 'update_states',
                            states: {
                                // Parent appears BEFORE new child in key order
                                m_parent: {
                                    model_name: 'DOMWidgetModel',
                                    model_module: '@jupyter-widgets/base',
                                    model_module_version: '2.0.0',
                                    state: {
                                        _model_name: 'DOMWidgetModel',
                                        _model_module: '@jupyter-widgets/base',
                                        _model_module_version: '2.0.0',
                                        layout: 'IPY_MODEL_m_layout_new',
                                    },
                                },
                                m_layout_new: {
                                    model_name: 'LayoutModel',
                                    model_module: '@jupyter-widgets/base',
                                    model_module_version: '2.0.0',
                                    state: {
                                        _model_name: 'LayoutModel',
                                        _model_module: '@jupyter-widgets/base',
                                        _model_module_version: '2.0.0',
                                        width: '320px',
                                    },
                                },
                            },
                            buffer_paths: [],
                        },
                    },
                    buffers: [],
                };
                setTimeout(() => this._emit('message', { data: JSON.stringify(reply) }), 0);
            }
        }
        close() {
            this.readyState = 3;
        }
        _emit(type, ev = {}) {
            for (const fn of this._listeners[type] || []) fn(ev);
        }
    }

    const prevWin = globalThis.window;
    globalThis.window = { location: { href: 'http://localhost:8765/' }, WebSocket: FakeWebSocket };
    try {
        const kernel = new LiteKernelConnection('/jupyter/', 'k3', { WebSocket: FakeWebSocket });
        const manager = new WidgetManager(
            { sessionContext: { session: { kernel } } },
            { latexTypesetter: { typeset() {} } },
            {}
        );
        await manager.fetchAll();
        const parent = await manager.get_model('m_parent');
        const layout = parent.get('layout');
        assert.equal(layout.model_id, 'm_layout_new');
        assert.equal(layout.get('width'), '320px');

        // Also test registerMessageHook / removeMessageHook on iopub messages without swallowing status/comm
        const hooked = [];
        const hook = (m) => {
            hooked.push(m.header.msg_type);
            return false;
        };
        kernel.registerMessageHook('parent-1', hook);
        let statusSeen = false;
        kernel._msgCallbacks.set('parent-1', {
            iopub: {
                status: () => {
                    statusSeen = true;
                },
            },
        });
        await kernel._handleMessage({
            channel: 'iopub',
            header: { msg_id: 'iop_status', msg_type: 'status' },
            parent_header: { msg_id: 'parent-1' },
            content: { execution_state: 'idle' },
        });
        assert.equal(statusSeen, true);
        assert.deepEqual(hooked, []);

        let commMsgSeen = false;
        const testComm = kernel.createComm('jupyter.widget', 'comm_hook_test');
        testComm.onMsg = () => {
            commMsgSeen = true;
        };
        await kernel._handleMessage({
            channel: 'iopub',
            header: { msg_id: 'iop_comm', msg_type: 'comm_msg' },
            parent_header: { msg_id: 'parent-1' },
            content: { comm_id: 'comm_hook_test', data: { method: 'update', state: {} } },
        });
        assert.equal(commMsgSeen, true);
        assert.deepEqual(hooked, []);

        await kernel._handleMessage({
            channel: 'iopub',
            header: { msg_id: 'iop1', msg_type: 'display_data' },
            parent_header: { msg_id: 'parent-1' },
            content: { data: { 'text/plain': 'hi' } },
        });
        assert.deepEqual(hooked, ['display_data']);
        kernel.removeMessageHook('parent-1', hook);
        await kernel._handleMessage({
            channel: 'iopub',
            header: { msg_id: 'iop2', msg_type: 'display_data' },
            parent_header: { msg_id: 'parent-1' },
            content: { data: { 'text/plain': 'hi2' } },
        });
        assert.deepEqual(hooked, ['display_data']);

        kernel.dispose();
    } finally {
        globalThis.window = prevWin;
    }
});

test('amd: relative dep isolation, CommonJS wrapper, throwing factory, and retry after failure', async () => {
    amdDefine('pkg-a/helper', [], () => ({ from: 'a' }));
    amdDefine('pkg-b/helper', [], () => ({ from: 'b' }));
    amdDefine('pkg-a/main', ['./helper'], (h) => ({ pkg: 'a', h }));
    amdDefine('pkg-b/main', ['./helper'], (h) => ({ pkg: 'b', h }));

    const ma = await loadModule('pkg-a/main');
    const mb = await loadModule('pkg-b/main');
    assert.deepEqual(ma, { pkg: 'a', h: { from: 'a' } });
    assert.deepEqual(mb, { pkg: 'b', h: { from: 'b' } });

    // Named CommonJS wrapper with unloaded relative require('./...') dependency
    registerLazyAmd('cjs-pkg/helper', () => Promise.resolve({ ok: 19 }));
    amdDefine('cjs-pkg/main', function (require) {
        return { got: require('./helper').ok };
    });
    const cjs = await loadModule('cjs-pkg/main');
    assert.deepEqual(cjs, { got: 19 });

    // Throwing 0-dep factory rejects cleanly rather than throwing synchronously
    amdDefine('boom-mod', [], () => {
        throw new Error('factory-boom');
    });
    await assert.rejects(() => loadModule('boom-mod'), /factory-boom/);

    // Lazy AMD loader AND its named consumer both retry after a transient rejection
    let attempts = 0;
    registerLazyAmd('flaky-lazy', () => {
        attempts += 1;
        if (attempts === 1) return Promise.reject(new Error('transient'));
        return Promise.resolve({ recovered: true });
    });
    amdDefine('flaky-consumer', ['flaky-lazy'], (dep) => ({ wrapped: dep.recovered }));
    await assert.rejects(() => loadModule('flaky-consumer'), /transient/);
    const recovered = await loadModule('flaky-consumer');
    assert.deepEqual(recovered, { wrapped: true });
    assert.equal(attempts, 2);

    // Script-backed named define whose dependency rejects BEFORE script.onload must reject (not resolve undefined) and allow retry
    let scriptDepAttempts = 0;
    registerLazyAmd('script-flaky-dep', () => {
        scriptDepAttempts += 1;
        if (scriptDepAttempts === 1) return Promise.reject(new Error('dep-down'));
        return Promise.resolve({ ok: 99 });
    });
    const prevDoc = globalThis.document;
    globalThis.document = {
        createElement: () => ({ dataset: {} }),
        head: {
            appendChild(script) {
                // Simulate script executing define(...) and its dependency rejecting before onload fires
                amdDefine(script.dataset.amdId, ['script-flaky-dep'], (d) => ({ viaScript: d.ok }));
                setTimeout(() => script.onload && script.onload(), 5);
            },
        },
    };
    try {
        await assert.rejects(() => loadModule('script-named-mod'), /dep-down/);
        const retried = await loadModule('script-named-mod');
        assert.deepEqual(retried, { viaScript: 99 });
        assert.equal(scriptDepAttempts, 2);
    } finally {
        globalThis.document = prevDoc;
    }
});

test('base: deepEqual, debounce, LayoutView/StyleView, DOMWidgetView null cleanup, and comm msg IDs', async () => {
    // deepEqual suppresses redundant WidgetModel change events on deep-equal objects/arrays
    const model = new WidgetModel({ items: [1, { a: 2 }] });
    let changes = 0;
    model.on('change:items', () => {
        changes += 1;
    });
    model.set('items', [1, { a: 2 }]);
    assert.equal(changes, 0);
    assert.deepEqual(model._buffered_state_diff, {});
    model.set('items', [1, { a: 3 }]);
    assert.equal(changes, 1);

    // on_some_change fires only when one of the named keys changes
    let someCalls = 0;
    model.on_some_change(['x', 'y'], () => {
        someCalls += 1;
    });
    model.set('z', 1);
    assert.equal(someCalls, 0);
    model.set('y', 2);
    assert.equal(someCalls, 1);

    // debounce coalesces calls and supports flush/cancel
    let debouncedCalls = [];
    const fn = debounce((v) => debouncedCalls.push(v), 20);
    fn('a');
    fn('b');
    fn.flush();
    assert.deepEqual(debouncedCalls, ['b']);
    fn('c');
    fn.cancel();
    await new Promise((r) => setTimeout(r, 35));
    assert.deepEqual(debouncedCalls, ['b']);

    // Fake minimal DOM element for LayoutView / StyleView / DOMWidgetView tests
    const makeEl = () => {
        const props = new Map();
        const classes = new Set();
        return {
            classList: {
                add: (...cs) => cs.forEach((c) => classes.add(c)),
                remove: (...cs) => cs.forEach((c) => classes.delete(c)),
                contains: (c) => classes.has(c),
            },
            style: {
                setProperty: (k, v) => props.set(k, v),
                removeProperty: (k) => props.delete(k),
                _props: props,
            },
            querySelectorAll: () => [],
        };
    };

    const prevDoc = globalThis.document;
    globalThis.document = { createElement: () => makeEl() };
    try {
        // LayoutView applies CSS, clears null values, and unlayout removes them
        const layoutModel = new LayoutModel({ width: '300px', min_height: '40px' });
        const parentView = { el: makeEl() };
        const layoutView = new LayoutView({ model: layoutModel, options: { parent: parentView } });
        assert.equal(parentView.el.style._props.get('width'), '300px');
        assert.equal(parentView.el.style._props.get('min-height'), '40px');
        layoutModel.set('width', null);
        assert.equal(parentView.el.style._props.has('width'), false);
        layoutView.unlayout();
        assert.equal(parentView.el.style._props.has('min-height'), false);

        // StyleView applies styleProperties and unstyle removes them
        class CustomStyleModel extends StyleModel {}
        CustomStyleModel.styleProperties = {
            handle_color: { selector: '', attribute: 'background-color', default: null },
        };
        const styleModel = new CustomStyleModel({ handle_color: 'red' });
        const styleView = new StyleView({ model: styleModel, options: { parent: parentView } });
        assert.equal(parentView.el.style._props.get('background-color'), 'red');
        styleModel.set('handle_color', null);
        assert.equal(parentView.el.style._props.has('background-color'), false);
        styleModel.set('handle_color', 'blue');
        styleView.unstyle();
        assert.equal(parentView.el.style._props.has('background-color'), false);

        // DOMWidgetView clears CSS property when layout trait becomes null, adds Lumino classes, and handles Lumino lifecycle
        const domLayout = new LayoutModel({ width: '120px' });
        const domModel = new DOMWidgetModel({ layout: domLayout });
        const domView = new DOMWidgetView({ model: domModel });
        assert.equal(domView.el.classList.contains('lm-Widget'), true);
        assert.equal(domView.el.classList.contains('p-Widget'), true);
        assert.equal(domView.el.style._props.get('width'), '120px');
        assert.equal(typeof domView.luminoWidget.title.label, 'string');
        let displayedResolved = false;
        domView.displayed.then(() => {
            displayedResolved = true;
        });
        domView.processLuminoMessage({ type: 'after-attach' });
        await domView.displayed;
        assert.equal(displayedResolved, true);
        domLayout.set('width', null);
        assert.equal(domView.el.style._props.has('width'), false);
        domView.remove();
        assert.equal(domView.luminoWidget.isDisposed, true);
    } finally {
        globalThis.document = prevDoc;
    }

    // ClassicCommShim propagates message IDs from LiteComm
    const fakeRaw = {
        commId: 'c_id',
        targetName: 'jupyter.widget',
        isDisposed: false,
        open: () => 'msg-open-1',
        send: () => 'msg-send-2',
        close: () => 'msg-close-3',
    };
    const shim = new ClassicCommShim(fakeRaw);
    assert.equal(shim.open({}), 'msg-open-1');
    assert.equal(shim.send({}), 'msg-send-2');
    assert.equal(shim.close({}), 'msg-close-3');
});

test('manager: inline_sanitize escapes by default, fetchAll closes control comm and emits restored, new_widget opens comm', async () => {
    const sent = [];
    class FakeWebSocket {
        constructor() {
            this.readyState = 1;
            this._listeners = {};
            setTimeout(() => this._emit('open'), 0);
        }
        addEventListener(type, fn) {
            (this._listeners[type] = this._listeners[type] || []).push(fn);
        }
        send(raw) {
            const msg = JSON.parse(raw);
            sent.push(msg);
            if (msg.header.msg_type === 'comm_msg' && msg.content.data.method === 'request_states') {
                const reply = {
                    header: { msg_id: 'r_close', msg_type: 'comm_msg' },
                    content: {
                        comm_id: msg.content.comm_id,
                        data: { method: 'update_states', states: {}, buffer_paths: [] },
                    },
                    buffers: [],
                };
                setTimeout(() => this._emit('message', { data: JSON.stringify(reply) }), 0);
            }
        }
        close() {
            this.readyState = 3;
        }
        _emit(type, ev = {}) {
            for (const fn of this._listeners[type] || []) fn(ev);
        }
    }

    const prevWin = globalThis.window;
    globalThis.window = { location: { href: 'http://localhost:8765/' }, WebSocket: FakeWebSocket };
    try {
        const kernel = new LiteKernelConnection('/jupyter/', 'k4', { WebSocket: FakeWebSocket });
        const manager = new WidgetManager(
            { sessionContext: { session: { kernel } } },
            { latexTypesetter: { typeset() {} } },
            {}
        );

        // Fail-closed HTML escaping before classic chunk loads
        assert.equal(
            manager.inline_sanitize('<img src=x onerror=alert(1)>'),
            '&lt;img src=x onerror=alert(1)&gt;'
        );

        // restored signal supports (fn, thisArg) and fires on fetchAll; control comm sends comm_close
        const ctx = { fired: 0 };
        manager.restored.connect(function () {
            this.fired += 1;
        }, ctx);
        await manager.fetchAll();
        assert.equal(ctx.fired, 1);
        assert.equal(manager.restoredStatus, true);
        assert.ok(
            sent.some((m) => m.header.msg_type === 'comm_close'),
            'fetchAll must send comm_close for snapshot control comm'
        );

        // new_widget opens a jupyter.widget comm AND syncs initial state to the backend
        const created = await manager.new_widget(
            {
                model_name: 'LayoutModel',
                model_module: '@jupyter-widgets/base',
                model_module_version: '2.0.0',
                view_name: 'LayoutView',
                view_module: '@jupyter-widgets/base',
                view_module_version: '2.0.0',
                model_id: 'fe_created_1',
            },
            { width: '321px' }
        );
        assert.equal(created.get('width'), '321px');
        assert.ok(
            sent.some(
                (m) =>
                    m.header.msg_type === 'comm_open' &&
                    m.content.target_name === 'jupyter.widget' &&
                    m.content.comm_id === 'fe_created_1'
            )
        );
        assert.ok(
            sent.some(
                (m) =>
                    m.header.msg_type === 'comm_msg' &&
                    m.content.comm_id === 'fe_created_1' &&
                    m.content.data.method === 'update' &&
                    m.content.data.state &&
                    m.content.data.state.width === '321px'
            ),
            'new_widget must sync initial state to the backend'
        );

        kernel.dispose();
    } finally {
        globalThis.window = prevWin;
    }
});

test('manager: lazy vuetify loads on VuetifyTemplateModel, syncs theme/colors, and retries failed models', async () => {
    const prevWin = globalThis.window;
    let ensureCalls = 0;
    let failFirstEnsure = true;
    const appliedThemes = [];
    const liveColors = { light: { primary: '#1976d2' } };

    let manager;
    globalThis.window = {
        location: { protocol: 'http:', host: 'localhost:8765', href: 'http://localhost:8765/' },
        vuetifyThemes: { light: { primary: '#1976d2' } },
        matchMedia: () => ({ matches: true, addEventListener() {}, removeEventListener() {} }),
        app: {
            $vuetify: null,
            _setVuetifyTheme: (d) => appliedThemes.push(d),
        },
        solara: {
            vuetifyLoading: 'lazy',
            ensureVuetify: async () => {
                ensureCalls += 1;
                if (failFirstEnsure) {
                    failFirstEnsure = false;
                    throw new Error('transient vuetify chunk failure');
                }
                globalThis.window.Vuetify = { version: 'test' };
                globalThis.window.app.$vuetify = { theme: { themes: liveColors } };
                manager.register({ name: 'jupyter-vuetify', exports: { VuetifyTemplateModel: WidgetModel } });
                WidgetManager.applyBufferedThemeColors();
            },
        },
    };
    try {
        const kernel = {
            registerCommTarget() {},
            createComm() {
                return { open() {}, send() {}, close() {} };
            },
            dispose() {},
        };
        manager = new WidgetManager(
            { sessionContext: { session: { kernel } } },
            { latexTypesetter: { typeset() {} } },
            { saveState: false }
        );

        // 1. ThemeModel with dark=null resolves system dark (true) and syncs dark_effective
        const themeSent = [];
        const fakeThemeComm = {
            send(data) {
                themeSent.push(data);
                return 'mid';
            },
            on_msg() {},
            on_close() {},
            close() {},
        };
        const themeModel = await manager.new_model(
            {
                model_name: 'ThemeModel',
                model_module: 'jupyter-vuetify',
                model_module_version: '1.0.0',
                model_id: 'theme_1',
                comm: fakeThemeComm,
            },
            { dark: null, dark_effective: false }
        );
        assert.equal(themeModel.get('dark_effective'), true);
        assert.equal(appliedThemes[appliedThemes.length - 1], true);
        assert.ok(themeSent.some((d) => d.state && d.state.dark_effective === true));

        // 2. ThemeColorsModel buffers color updates before Vuetify loads and replays them on load
        await manager.new_model(
            {
                model_name: 'ThemeColorsModel',
                model_module: 'jupyter-vuetify',
                model_module_version: '1.0.0',
                model_id: 'colors_1',
            },
            { _theme_name: 'light', primary: '#ff0000' }
        );
        assert.equal(globalThis.window.vuetifyThemes.light.primary, '#ff0000');

        // 3. VuetifyTemplateModel triggers ensureVuetify(); transient failure clears _models[id]
        // so retry succeeds and replays buffered theme colors
        await assert.rejects(
            () =>
                manager.new_model(
                    {
                        model_name: 'VuetifyTemplateModel',
                        model_module: 'jupyter-vuetify',
                        model_module_version: '1.0.0',
                        model_id: 'vtfy_tpl_1',
                    },
                    {}
                ),
            /transient vuetify chunk failure/
        );
        await assert.rejects(() => manager.get_model('vtfy_tpl_1'), /not found/);

        const recovered = await manager.new_model(
            {
                model_name: 'VuetifyTemplateModel',
                model_module: 'jupyter-vuetify',
                model_module_version: '1.0.0',
                model_id: 'vtfy_tpl_1',
            },
            {}
        );
        assert.ok(recovered);
        assert.equal(ensureCalls, 2);
        assert.equal(liveColors.light.primary, '#ff0000');

        themeModel.close(true);
        kernel.dispose();
    } finally {
        globalThis.window = prevWin;
    }
});

test('manager: lazy vuetify converts Vue 3 colors and respects configured dark preference', async () => {
    const prevWin = globalThis.window;
    let ensureCalls = 0;
    const appliedThemes = [];
    const mqListeners = [];
    let osDark = false;
    let configuredDark = true;
    const v3Themes = { light: { colors: { primary: '#1976d2', 'surface-bright': '#ffffff' } } };

    let manager;
    globalThis.window = {
        Vue: { version: '3.5.0' },
        location: { protocol: 'http:', host: 'localhost:8765', href: 'http://localhost:8765/' },
        inDarkMode: () => configuredDark,
        vuetifyThemes: { light: { colors: { primary: '#1976d2' } } },
        matchMedia: () => ({
            get matches() {
                return osDark;
            },
            addEventListener(_ev, fn) {
                mqListeners.push(fn);
            },
            removeEventListener(_ev, fn) {
                const idx = mqListeners.indexOf(fn);
                if (idx !== -1) mqListeners.splice(idx, 1);
            },
        }),
        app: {
            $vuetify: null,
            _setVuetifyTheme: (d) => appliedThemes.push(d),
        },
        solara: {
            vuetifyLoading: 'lazy',
            ensureVuetify: async () => {
                ensureCalls += 1;
                globalThis.window.Vuetify = { version: '3.12.9' };
                globalThis.window.solara.vuetifyColors = {
                    red: { base: '#f44336' },
                    blue: { base: '#2196f3', darken1: '#1e88e5' },
                };
                globalThis.window.vuetifyPlugin = { theme: { themes: { value: v3Themes } } };
                manager.register({ name: 'jupyter-vuetify', exports: { VuetifyTemplateModel: WidgetModel } });
                WidgetManager.applyBufferedThemeColors();
            },
        },
    };
    try {
        const kernel = {
            registerCommTarget() {},
            createComm() {
                return { open() {}, send() {}, close() {} };
            },
            dispose() {},
        };
        manager = new WidgetManager(
            { sessionContext: { session: { kernel } } },
            { latexTypesetter: { typeset() {} } },
            { saveState: false }
        );

        // 1. Configured dark preference (inDarkMode=true) wins over light OS (osDark=false) when dark=null
        const themeModel = await manager.new_model(
            {
                model_name: 'ThemeModel',
                model_module: 'jupyter-vuetify',
                model_module_version: '3.1.1',
                model_id: 'theme_v3',
            },
            { dark: null, dark_effective: false }
        );
        assert.equal(themeModel.get('dark_effective'), true);
        assert.equal(globalThis.window.solara._explicitThemeDark, null);

        // Explicit dark=true records _explicitThemeDark so OS change does not override it
        configuredDark = false;
        themeModel.set('dark', true);
        assert.equal(globalThis.window.solara._explicitThemeDark, true);
        assert.equal(themeModel.get('dark_effective'), true);
        mqListeners.forEach((fn) => fn());
        assert.equal(appliedThemes[appliedThemes.length - 1], true);

        // 2. ThemeColorsModel converts Vue 3 keys, merges custom_theme_colors, and resolves colors.* on Vuetify load
        await manager.new_model(
            {
                model_name: 'ThemeColorsModel',
                model_module: 'jupyter-vuetify',
                model_module_version: '3.1.1',
                model_id: 'colors_v3',
            },
            {
                _theme_name: 'light',
                primary: 'colors.red.base',
                secondary: 'colors.blue',
                surface_bright: '#fafafa',
                surface_variant: '#eeeeee',
                accent: '#000000',
                custom_theme_colors: { brand: '#123456' },
            }
        );
        // Before Vuetify loads, hex/custom/kebab keys are buffered and unresolved colors.* are not written literally
        assert.equal(globalThis.window.vuetifyThemes.light.colors['surface-bright'], '#fafafa');
        assert.equal(globalThis.window.vuetifyThemes.light.colors['surface-variant'], '#eeeeee');
        assert.equal(globalThis.window.vuetifyThemes.light.colors.brand, '#123456');
        assert.equal(globalThis.window.vuetifyThemes.light.colors.primary, '#1976d2');
        assert.equal(globalThis.window.vuetifyThemes.light.colors.accent, undefined);

        // 3. Loading a Vuetify model triggers ensureVuetify and replays resolved colors into Vue 3 theme
        await manager.new_model(
            {
                model_name: 'VuetifyTemplateModel',
                model_module: 'jupyter-vuetify',
                model_module_version: '3.1.1',
                model_id: 'vtfy_v3',
            },
            {}
        );
        assert.equal(ensureCalls, 1);
        assert.equal(v3Themes.light.colors.primary, '#f44336');
        assert.equal(v3Themes.light.colors.secondary, '#2196f3');
        assert.equal(v3Themes.light.colors['surface-bright'], '#fafafa');
        assert.equal(v3Themes.light.colors['surface-variant'], '#eeeeee');
        assert.equal(v3Themes.light.colors.brand, '#123456');
        assert.equal(v3Themes.light.colors.surface_bright, undefined);

        themeModel.close(true);
        assert.equal(globalThis.window.solara._explicitThemeDark, null);
        kernel.dispose();
    } finally {
        globalThis.window = prevWin;
    }
});

test('manager: jupyter-vue templates never trigger ensureVuetify while jupyter-vuetify templates and widgets do', async () => {
    const prevWin = globalThis.window;
    const ensureReasons = [];
    globalThis.window = {
        location: { protocol: 'http:', host: 'localhost:8765', href: 'http://localhost:8765/' },
        solara: {
            vuetifyLoading: 'lazy',
            ensureVuetify: async (reason) => {
                ensureReasons.push(reason);
                throw new Error(`Vuetify loading is disabled (SOLARA_SERVER_VUETIFY_LOADING=off): requested by ${reason}`);
            },
        },
    };
    try {
        const kernel = {
            registerCommTarget() {},
            createComm() {
                return { open() {}, send() {}, close() {} };
            },
            dispose() {},
        };
        const manager = new WidgetManager(
            { sessionContext: { session: { kernel } } },
            { latexTypesetter: { typeset() {} } },
            { saveState: false }
        );
        manager.register({
            name: 'jupyter-vue',
            exports: { TemplateModel: WidgetModel, VueTemplateModel: WidgetModel, VueComponentModel: WidgetModel },
        });

        // Plain jupyter-vue models never trigger ensureVuetify regardless of template string contents
        await manager.new_model(
            {
                model_name: 'TemplateModel',
                model_module: 'jupyter-vue',
                model_module_version: '1.0.0',
                model_id: 'tpl_plain',
            },
            { template: '<template><div>ok</div></template><script>const css = "/* <v-expand-transition> $vuetify */";</script>' }
        );
        await manager.new_model(
            {
                model_name: 'VueTemplateModel',
                model_module: 'jupyter-vue',
                model_module_version: '1.0.0',
                model_id: 'vue_tpl_plain',
            },
            {}
        );
        assert.deepEqual(ensureReasons, []);

        // VuetifyTemplateModel and Vuetify widget classes trigger ensureVuetify with module/class reason
        await assert.rejects(
            () => manager.loadClass('VuetifyTemplateModel', 'jupyter-vuetify', '^1.0.0'),
            /requested by jupyter-vuetify\/VuetifyTemplateModel/
        );
        await assert.rejects(
            () => manager.loadClass('BtnModel', 'jupyter-vuetify', '^1.0.0'),
            /requested by jupyter-vuetify\/BtnModel/
        );
        assert.deepEqual(ensureReasons, [
            'jupyter-vuetify/VuetifyTemplateModel',
            'jupyter-vuetify/BtnModel',
        ]);

        kernel.dispose();
    } finally {
        globalThis.window = prevWin;
    }
});
