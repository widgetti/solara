// Zero-dependency native WebSocket Jupyter v5.3 kernel client.
// Replaces @jupyterlab/services KernelConnection + ServerConnection.

import { uuid } from './base.js';

export class Signal {
    constructor(sender) {
        this._sender = sender;
        this._slots = [];
    }
    connect(fn, thisArg) {
        if (typeof fn !== 'function') return false;
        if (this._slots.some((s) => s.fn === fn && s.thisArg === thisArg)) return false;
        this._slots.push({ fn, thisArg });
        return true;
    }
    disconnect(fn, thisArg) {
        const before = this._slots.length;
        this._slots = this._slots.filter((s) => !(s.fn === fn && (thisArg === undefined || s.thisArg === thisArg)));
        return this._slots.length !== before;
    }
    emit(args) {
        for (const slot of this._slots.slice()) {
            try {
                slot.fn.call(slot.thisArg, this._sender, args);
            } catch (e) {
                console.error('Signal listener error:', e);
            }
        }
    }
}

export function serializeBinaryMessage(msg) {
    const buffers = (msg.buffers || []).map((b) => {
        if (b instanceof ArrayBuffer) return new Uint8Array(b);
        if (ArrayBuffer.isView(b)) return new Uint8Array(b.buffer, b.byteOffset, b.byteLength);
        return new Uint8Array(0);
    });
    const clone = Object.assign({}, msg);
    delete clone.buffers;
    const jsonBytes = new TextEncoder().encode(JSON.stringify(clone));
    const parts = [jsonBytes, ...buffers];
    const nbufs = parts.length;
    const headerLen = 4 * (nbufs + 1);
    let total = headerLen;
    const offsets = new Array(nbufs);
    for (let i = 0; i < nbufs; i++) {
        offsets[i] = total;
        total += parts[i].byteLength;
    }
    const out = new ArrayBuffer(total);
    const view = new DataView(out);
    view.setUint32(0, nbufs, false);
    for (let i = 0; i < nbufs; i++) {
        view.setUint32(4 * (i + 1), offsets[i], false);
    }
    const u8 = new Uint8Array(out);
    for (let i = 0; i < nbufs; i++) {
        u8.set(parts[i], offsets[i]);
    }
    return out;
}

export function deserializeBinaryMessage(buf) {
    const view = new DataView(buf);
    const nbufs = view.getUint32(0, false);
    const offsets = new Array(nbufs + 1);
    for (let i = 0; i < nbufs; i++) {
        offsets[i] = view.getUint32(4 * (i + 1), false);
    }
    offsets[nbufs] = buf.byteLength;
    const jsonSlice = new Uint8Array(buf, offsets[0], offsets[1] - offsets[0]);
    const msg = JSON.parse(new TextDecoder().decode(jsonSlice));
    msg.buffers = [];
    for (let i = 1; i < nbufs; i++) {
        msg.buffers.push(new DataView(buf, offsets[i], offsets[i + 1] - offsets[i]));
    }
    return msg;
}

class LiteComm {
    constructor(kernel, targetName, commId) {
        this._kernel = kernel;
        this.targetName = targetName;
        this.commId = commId;
        this.isDisposed = false;
        this.onMsg = () => {};
        this.onClose = () => {};
    }

    open(data = {}, metadata = {}, buffers = [], callbacks) {
        if (this.isDisposed) return '';
        return this._kernel._sendShell(
            'comm_open',
            { comm_id: this.commId, target_name: this.targetName, data },
            metadata,
            buffers,
            callbacks
        );
    }

    send(data = {}, metadata = {}, buffers = [], callbacks) {
        if (this.isDisposed) return '';
        return this._kernel._sendShell('comm_msg', { comm_id: this.commId, data }, metadata, buffers, callbacks);
    }

    close(data = {}, metadata = {}, buffers = [], callbacks) {
        if (this.isDisposed) return '';
        const msgId = this._kernel._sendShell('comm_close', { comm_id: this.commId, data }, metadata, buffers, callbacks);
        this.dispose();
        return msgId;
    }

    dispose() {
        if (this.isDisposed) return;
        this.isDisposed = true;
        this._kernel._comms.delete(this.commId);
    }
}

export class LiteKernelConnection {
    constructor(baseUrl, kernelId, options = {}) {
        this.id = kernelId;
        this.name = 'solara-name';
        this.clientId = uuid();
        this._username = 'solara';
        this._baseUrl = baseUrl || '/jupyter/';
        this._WebSocket = options.WebSocket || window.WebSocket;
        this._comms = new Map();
        this._commTargets = new Map();
        this._pendingReplies = new Map();
        this._msgCallbacks = new Map();
        this._msgHooks = new Map();
        this._sendQueue = [];
        this._ws = null;
        this._reconnectTimer = null;
        this._reconnectAttempts = 0;
        this._shuttingDown = false;
        this._msgQueue = Promise.resolve();
        this.isDisposed = false;
        this.status = 'unknown';
        this.connectionStatus = 'connecting';
        this.statusChanged = new Signal(this);
        this.connectionStatusChanged = new Signal(this);

        this._connect();
    }

    _wsUrl() {
        const base = this._baseUrl.endsWith('/') ? this._baseUrl : this._baseUrl + '/';
        const httpUrl = new URL(
            `${base}api/kernels/${encodeURIComponent(this.id)}/channels?session_id=${encodeURIComponent(this.clientId)}`,
            window.location.href
        );
        httpUrl.protocol = httpUrl.protocol === 'https:' ? 'wss:' : 'ws:';
        return httpUrl.href;
    }

    _flushPendingStatusCallbacks() {
        if (this._msgCallbacks.size === 0) return;
        const callbacks = Array.from(this._msgCallbacks.values());
        this._msgCallbacks.clear();
        const syntheticIdle = { content: { execution_state: 'idle' } };
        for (let i = 0; i < callbacks.length; i++) {
            const cb = callbacks[i];
            if (cb && cb.iopub && typeof cb.iopub.status === 'function') {
                try {
                    cb.iopub.status(syntheticIdle);
                } catch (e) {
                    console.error('status callback error:', e);
                }
            }
        }
    }

    _connect() {
        if (this.isDisposed) return;
        this._setConnectionStatus('connecting');

        const ws = new this._WebSocket(this._wsUrl());
        ws.binaryType = 'arraybuffer';
        this._ws = ws;

        const onOpen = () => {
            if (this._ws !== ws || this.isDisposed) return;
            this._reconnectAttempts = 0;
            this._setConnectionStatus('connected');
            while (this._sendQueue.length > 0 && ws.readyState === 1) {
                ws.send(this._sendQueue.shift());
            }
        };

        const onMessage = (ev) => {
            if (this._ws !== ws || this.isDisposed) return;
            let msg;
            try {
                msg = typeof ev.data === 'string' ? JSON.parse(ev.data) : deserializeBinaryMessage(ev.data);
            } catch (e) {
                console.error('Failed to decode kernel message:', e);
                return;
            }
            if (msg && msg.header) {
                if (!msg.msg_type) msg.msg_type = msg.header.msg_type;
                if (!msg.msg_id) msg.msg_id = msg.header.msg_id;
            }
            if (!msg.buffers) msg.buffers = [];
            this._msgQueue = this._msgQueue
                .then(() => this._handleMessage(msg))
                .catch((e) => console.error('Error handling kernel message:', e));
        };

        const onClose = (evt) => {
            if (this._ws !== ws || this.isDisposed) return;
            // Release any in-flight WidgetModel._pending_msgs counters that will never get an idle reply
            this._flushPendingStatusCallbacks();
            if (this._shuttingDown || (evt && evt.code === 4001)) {
                this._setConnectionStatus('disconnected');
                return;
            }
            this._setConnectionStatus('connecting');
            const attempt = this._reconnectAttempts++;
            const delay = attempt === 0 ? 0 : Math.min(2000, 100 * Math.pow(2, attempt - 1));
            this._reconnectTimer = setTimeout(() => this._connect(), delay);
        };

        ws.addEventListener('open', onOpen);
        ws.addEventListener('message', onMessage);
        ws.addEventListener('close', onClose);

        if (ws.readyState === 1) {
            onOpen();
        }
    }

    _setConnectionStatus(next) {
        if (this.connectionStatus === next) return;
        this.connectionStatus = next;
        this.connectionStatusChanged.emit(next);
    }

    _setStatus(next) {
        if (this.status === next) return;
        this.status = next;
        this.statusChanged.emit(next);
    }

    _createMessage(channel, msgType, content, metadata = {}, buffers = []) {
        const msgId = uuid();
        return {
            header: {
                msg_id: msgId,
                msg_type: msgType,
                username: this._username,
                session: this.clientId,
                date: new Date().toISOString(),
                version: '5.3',
            },
            msg_id: msgId,
            msg_type: msgType,
            parent_header: {},
            metadata: metadata || {},
            content: content || {},
            channel,
            buffers: buffers || [],
        };
    }

    _sendRaw(msg) {
        if (this.isDisposed) return;
        const wire = msg.buffers && msg.buffers.length > 0
            ? serializeBinaryMessage(msg)
            : JSON.stringify(msg);
        if (this._ws && this._ws.readyState === 1) {
            this._ws.send(wire);
        } else {
            this._sendQueue.push(wire);
        }
    }

    _sendShell(msgType, content, metadata, buffers, callbacks) {
        const msg = this._createMessage('shell', msgType, content, metadata, buffers);
        if (callbacks && callbacks.iopub && typeof callbacks.iopub.status === 'function') {
            this._msgCallbacks.set(msg.header.msg_id, callbacks);
        }
        this._sendRaw(msg);
        return msg.header.msg_id;
    }

    sendControlMessage(msg) {
        this._sendRaw(msg);
        return Promise.resolve();
    }

    requestCommInfo(content = {}) {
        const msg = this._createMessage('shell', 'comm_info_request', content);
        const msgId = msg.header.msg_id;
        return new Promise((resolve) => {
            this._pendingReplies.set(msgId, resolve);
            this._sendRaw(msg);
        });
    }

    createComm(targetName, commId) {
        const id = commId || uuid();
        const comm = new LiteComm(this, targetName, id);
        this._comms.set(id, comm);
        return comm;
    }

    registerCommTarget(targetName, callback) {
        this._commTargets.set(targetName, callback);
    }

    registerMessageHook(msgId, hook) {
        if (!msgId || typeof hook !== 'function') return;
        let hooks = this._msgHooks.get(msgId);
        if (!hooks) {
            hooks = [];
            this._msgHooks.set(msgId, hooks);
        }
        if (!hooks.includes(hook)) {
            hooks.push(hook);
        }
    }

    removeMessageHook(msgId, hook) {
        const hooks = this._msgHooks.get(msgId);
        if (!hooks) return;
        const idx = hooks.indexOf(hook);
        if (idx !== -1) hooks.splice(idx, 1);
        if (hooks.length === 0) this._msgHooks.delete(msgId);
    }

    async _handleMessage(msg) {
        const msgType = msg.header ? msg.header.msg_type : msg.msg_type;
        if (msgType === 'status') {
            const state = msg.content && msg.content.execution_state;
            const parentId = msg.parent_header && msg.parent_header.msg_id;
            if (parentId && this._msgCallbacks.has(parentId)) {
                const cb = this._msgCallbacks.get(parentId);
                if (state === 'idle') {
                    this._msgCallbacks.delete(parentId);
                }
                if (cb && cb.iopub && typeof cb.iopub.status === 'function') {
                    try {
                        cb.iopub.status(msg);
                    } catch (e) {
                        console.error('status callback error:', e);
                    }
                }
            }
            if (state === 'dead') {
                this._shuttingDown = true;
            }
            if (state) this._setStatus(state);
            return;
        }
        if (msgType === 'comm_info_reply') {
            const parentId = msg.parent_header && msg.parent_header.msg_id;
            const resolver = parentId && this._pendingReplies.get(parentId);
            if (resolver) {
                this._pendingReplies.delete(parentId);
                resolver(msg);
            }
            return;
        }
        if (msgType === 'comm_open') {
            const { comm_id, target_name } = msg.content || {};
            const target = this._commTargets.get(target_name);
            if (!target) return;
            const comm = this.createComm(target_name, comm_id);
            await target(comm, msg);
            return;
        }
        if (msgType === 'comm_msg') {
            const comm_id = msg.content && msg.content.comm_id;
            const comm = this._comms.get(comm_id);
            if (comm && typeof comm.onMsg === 'function') {
                await comm.onMsg(msg);
            }
            return;
        }
        if (msgType === 'comm_close') {
            const comm_id = msg.content && msg.content.comm_id;
            const comm = this._comms.get(comm_id);
            if (comm) {
                if (typeof comm.onClose === 'function') {
                    await comm.onClose(msg);
                }
                comm.dispose();
            }
            return;
        }
        // Only dispatch iopub message hooks for output/display messages, never swallowing status or comm traffic
        if (msg.channel === 'iopub' && msg.parent_header && msg.parent_header.msg_id) {
            const hooks = this._msgHooks.get(msg.parent_header.msg_id);
            if (hooks && hooks.length > 0) {
                for (let i = hooks.length - 1; i >= 0; i--) {
                    const keep = await hooks[i](msg);
                    if (keep === false) return;
                }
            }
        }
    }

    dispose() {
        if (this.isDisposed) return;
        this.isDisposed = true;
        if (this._reconnectTimer) {
            clearTimeout(this._reconnectTimer);
            this._reconnectTimer = null;
        }
        this._flushPendingStatusCallbacks();
        for (const comm of Array.from(this._comms.values())) {
            comm.dispose();
        }
        this._comms.clear();
        for (const resolver of this._pendingReplies.values()) {
            try {
                resolver({ content: {} });
            } catch (_e) {}
        }
        this._pendingReplies.clear();
        this._msgHooks.clear();
        if (this._ws) {
            try {
                this._ws.close();
            } catch (_e) {}
            this._ws = null;
        }
        this._setConnectionStatus('disconnected');
    }
}

export async function connectKernel(baseUrl, kernelId, options) {
    return new LiteKernelConnection(baseUrl, kernelId, options);
}

export async function shutdownKernel(kernel) {
    if (!kernel || kernel.isDisposed) return;
    kernel._shuttingDown = true;
    const msg = kernel._createMessage('control', 'shutdown_request', { restart: false });
    await kernel.sendControlMessage(msg);
}
