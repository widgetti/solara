// Minimal AMD (define / require / requirejs) loader replacing external require.js.
// Supports jupyter-vue/nodeps.js, jupyter-vuetify/nodeps.js, third-party nbextensions
// (such as jupyter-vuedraggable and echarts.vue), relative deps, shims, and lazy chunks.

const definedModules = Object.create(null); // id -> resolved exports
const modulePromises = Object.create(null); // id -> Promise<exports>
const namedPromises = Object.create(null); // id -> Promise<exports> from named define()
const namedErrors = Object.create(null); // id -> Error from named define() that rejected before script.onload
const namedDefs = Object.create(null); // id -> { deps, factory, cjs } for retry on failed named define()
const lazyLoaders = Object.create(null); // id -> () => Promise<exports>
const pendingAnon = []; // fallback FIFO queue for anonymous define()
const pendingByScript = Object.create(null); // amdId -> { deps, factory, cjs } via document.currentScript

const CJS_COMMENT_RE = /\/\*[\s\S]*?\*\/|([^:\\]|^)\/\/.*$/gm;
const CJS_REQUIRE_RE = /[^.]\s*require\s*\(\s*["']([^'"\s]+)["']\s*\)/g;

function extractCjsDeps(factory) {
    const discovered = [];
    if (typeof factory !== 'function') return discovered;
    const src = Function.prototype.toString.call(factory).replace(CJS_COMMENT_RE, '$1');
    let match;
    CJS_REQUIRE_RE.lastIndex = 0;
    while ((match = CJS_REQUIRE_RE.exec(src)) !== null) {
        if (match[1] && !discovered.includes(match[1])) {
            discovered.push(match[1]);
        }
    }
    return discovered;
}

function isRelativeId(id) {
    return typeof id === 'string' && (id.startsWith('./') || id.startsWith('../'));
}

const cfg = {
    baseUrl: '',
    map: { '*': {} },
    paths: {},
    shim: {},
    urlArgs: null,
};

function normalizeId(relId, parentId) {
    if (!relId.startsWith('./') && !relId.startsWith('../')) {
        return relId;
    }
    const baseParts = parentId ? parentId.split('/').slice(0, -1) : [];
    const relParts = relId.split('/');
    for (let i = 0; i < relParts.length; i++) {
        const part = relParts[i];
        if (part === '.' || part === '') continue;
        if (part === '..') {
            if (baseParts.length > 0) baseParts.pop();
        } else {
            baseParts.push(part);
        }
    }
    return baseParts.join('/');
}

function mapId(id, parentId) {
    const norm = parentId ? normalizeId(id, parentId) : id;
    if (parentId && cfg.map && cfg.map[parentId] && Object.prototype.hasOwnProperty.call(cfg.map[parentId], norm)) {
        return cfg.map[parentId][norm];
    }
    const star = cfg.map && cfg.map['*'];
    if (star && Object.prototype.hasOwnProperty.call(star, norm)) {
        return star[norm];
    }
    return norm;
}

function resolvePathOnly(id, addJsExt) {
    let resolved = mapId(id);
    if (/^(https?:)?\/\//.test(resolved) || resolved.startsWith('/')) {
        let url = !addJsExt || resolved.endsWith('.js') || resolved.includes('?') ? resolved : resolved + '.js';
        if (typeof cfg.urlArgs === 'function') {
            url += cfg.urlArgs(id, url);
        }
        return url;
    }
    if (cfg.paths) {
        if (Object.prototype.hasOwnProperty.call(cfg.paths, resolved)) {
            resolved = cfg.paths[resolved];
        } else {
            const parts = resolved.split('/');
            for (let i = parts.length - 1; i >= 1; i--) {
                const prefix = parts.slice(0, i).join('/');
                if (Object.prototype.hasOwnProperty.call(cfg.paths, prefix)) {
                    resolved = cfg.paths[prefix] + '/' + parts.slice(i).join('/');
                    break;
                }
            }
        }
    }
    let url;
    if (/^(https?:)?\/\//.test(resolved) || resolved.startsWith('/')) {
        url = resolved;
    } else {
        const base = (cfg.baseUrl || '').replace(/\/$/, '');
        url = base ? `${base}/${resolved.replace(/^\//, '')}` : resolved;
    }
    if (addJsExt && !url.endsWith('.js') && !url.includes('?')) {
        url += '.js';
    }
    if (typeof cfg.urlArgs === 'function') {
        url += cfg.urlArgs(id, url);
    }
    return url;
}

function idToUrl(id) {
    return resolvePathOnly(id, true);
}

function getGlobalPath(pathStr) {
    if (typeof window === 'undefined' || !pathStr) return undefined;
    let cur = window;
    const parts = pathStr.split('.');
    for (let i = 0; i < parts.length; i++) {
        if (cur == null) return undefined;
        cur = cur[parts[i]];
    }
    return cur;
}

function makeLocalRequire(parentId) {
    const localReq = function (deps, onLoad, onError) {
        if (typeof deps === 'string') {
            return amdRequire(normalizeId(deps, parentId));
        }
        const list = (Array.isArray(deps) ? deps : []).map((d) => normalizeId(d, parentId));
        return amdRequire(list, onLoad, onError);
    };
    localReq.toUrl = (name) => amdRequire.toUrl(normalizeId(name, parentId));
    localReq.defined = (name) => amdRequire.defined(normalizeId(name, parentId));
    localReq.specified = (name) => amdRequire.specified(normalizeId(name, parentId));
    localReq.config = amdRequire.config;
    localReq.undef = amdRequire.undef;
    return localReq;
}

function evaluateFactory(id, uri, deps, factory, preloadCjs) {
    if (typeof factory !== 'function') {
        definedModules[id] = factory;
        return Promise.resolve(factory);
    }
    const list = deps || [];
    const extraDeps = preloadCjs ? extractCjsDeps(factory) : [];
    if (list.length === 0 && extraDeps.length === 0) {
        try {
            const ret = factory();
            const exports = ret !== undefined ? ret : {};
            definedModules[id] = exports;
            return Promise.resolve(exports);
        } catch (err) {
            return Promise.reject(err);
        }
    }
    const mod = { id, uri: uri || '', exports: {} };
    const localReq = makeLocalRequire(id);
    const depPromises = list.map((dep) => {
        if (dep === 'exports') return Promise.resolve(mod.exports);
        if (dep === 'module') return Promise.resolve(mod);
        if (dep === 'require') return Promise.resolve(localReq);
        return loadModule(dep, id);
    });
    const extraPromises = extraDeps.map((dep) => loadModule(dep, id));
    return Promise.all([Promise.all(depPromises), Promise.all(extraPromises)]).then(([args]) => {
        const ret = factory.apply(null, args);
        const exports = ret !== undefined ? ret : mod.exports;
        definedModules[id] = exports;
        return exports;
    });
}

function loadScript(id) {
    const shim = cfg.shim && cfg.shim[id];
    const shimDeps = shim && Array.isArray(shim.deps) ? shim.deps : [];
    const depsReady = shimDeps.length > 0 ? Promise.all(shimDeps.map((d) => loadModule(d, id))) : Promise.resolve();

    return depsReady.then(() => {
        const url = idToUrl(id);
        const absUri = typeof window !== 'undefined' ? new URL(url, window.location.href).href : url;
        return new Promise((resolve, reject) => {
            const script = document.createElement('script');
            script.async = true;
            script.dataset.amdId = id;
            script.src = url;
            script.onload = () => {
                if (Object.prototype.hasOwnProperty.call(definedModules, id)) {
                    resolve(definedModules[id]);
                    return;
                }
                if (Object.prototype.hasOwnProperty.call(namedPromises, id)) {
                    namedPromises[id].then(resolve, (err) => {
                        delete namedErrors[id];
                        reject(err);
                    });
                    return;
                }
                if (Object.prototype.hasOwnProperty.call(namedErrors, id)) {
                    const err = namedErrors[id];
                    delete namedErrors[id];
                    reject(err);
                    return;
                }
                const directEntry = pendingByScript[id];
                if (directEntry) {
                    delete pendingByScript[id];
                    evaluateFactory(id, absUri, directEntry.deps, directEntry.factory, directEntry.cjs).then(
                        resolve,
                        reject
                    );
                    return;
                }
                if (pendingAnon.length > 0) {
                    const entry = pendingAnon.shift();
                    evaluateFactory(id, absUri, entry.deps, entry.factory, entry.cjs).then(resolve, reject);
                    return;
                }
                const mapped = mapId(id);
                if (Object.prototype.hasOwnProperty.call(definedModules, mapped)) {
                    definedModules[id] = definedModules[mapped];
                    resolve(definedModules[id]);
                    return;
                }
                if (Object.prototype.hasOwnProperty.call(namedPromises, mapped)) {
                    namedPromises[mapped].then(
                        (mod) => {
                            definedModules[id] = mod;
                            resolve(mod);
                        },
                        (err) => {
                            delete namedErrors[mapped];
                            reject(err);
                        }
                    );
                    return;
                }
                if (Object.prototype.hasOwnProperty.call(namedErrors, mapped)) {
                    const err = namedErrors[mapped];
                    delete namedErrors[mapped];
                    reject(err);
                    return;
                }
                if (shim && shim.exports) {
                    const exported = getGlobalPath(shim.exports);
                    definedModules[id] = exported;
                    resolve(exported);
                    return;
                }
                definedModules[id] = undefined;
                resolve(undefined);
            };
            script.onerror = () => {
                delete pendingByScript[id];
                delete modulePromises[id];
                const err = new Error(`Failed to load AMD module '${id}' from ${url}`);
                err.requireModules = [id];
                reject(err);
            };
            document.head.appendChild(script);
        });
    });
}

export function loadModule(rawId, parentId) {
    const relative = isRelativeId(rawId);
    const id = mapId(rawId, parentId);
    if (Object.prototype.hasOwnProperty.call(definedModules, id)) {
        return Promise.resolve(definedModules[id]);
    }
    if (!relative && Object.prototype.hasOwnProperty.call(definedModules, rawId)) {
        return Promise.resolve(definedModules[rawId]);
    }
    if (modulePromises[id]) {
        return modulePromises[id];
    }
    if (Object.prototype.hasOwnProperty.call(namedDefs, id)) {
        const def = namedDefs[id];
        return startNamedFactory(id, def.deps, def.factory, def.cjs);
    }
    if ((!relative && lazyLoaders[rawId]) || lazyLoaders[id]) {
        const loader = (!relative && lazyLoaders[rawId]) || lazyLoaders[id];
        const p = Promise.resolve()
            .then(loader)
            .then(
                (mod) => {
                    if (!relative) definedModules[rawId] = mod;
                    definedModules[id] = mod;
                    return mod;
                },
                (err) => {
                    if (modulePromises[id] === p) delete modulePromises[id];
                    throw err;
                }
            );
        modulePromises[id] = p;
        return p;
    }
    const p = loadScript(id).then(
        (mod) => {
            if (!relative) definedModules[rawId] = mod;
            definedModules[id] = mod;
            return mod;
        },
        (err) => {
            if (modulePromises[id] === p) delete modulePromises[id];
            throw err;
        }
    );
    modulePromises[id] = p;
    return p;
}

export function registerLazyAmd(id, loader) {
    lazyLoaders[id] = loader;
}

function enqueueAnonDefine(entry) {
    const cs = typeof document !== 'undefined' ? document.currentScript : null;
    const amdId = cs && cs.dataset && cs.dataset.amdId;
    if (amdId) {
        pendingByScript[amdId] = entry;
    } else {
        pendingAnon.push(entry);
    }
}

function startNamedFactory(name, deps, factory, cjs) {
    delete namedErrors[name];
    const p = evaluateFactory(name, '', deps, factory, cjs).catch((err) => {
        namedErrors[name] = err;
        if (namedPromises[name] === p) delete namedPromises[name];
        if (modulePromises[name] === p) delete modulePromises[name];
        throw err;
    });
    // Prevent spurious unhandledRejection before a consumer calls loadModule(name)
    p.catch(() => {});
    namedPromises[name] = p;
    modulePromises[name] = p;
    return p;
}

export function amdDefine(name, deps, factory) {
    if (typeof name === 'function') {
        enqueueAnonDefine({
            deps: name.length > 0 ? ['require', 'exports', 'module'].slice(0, name.length) : [],
            factory: name,
            cjs: name.length > 0,
        });
        return;
    }
    if (Array.isArray(name)) {
        enqueueAnonDefine({ deps: name, factory: deps, cjs: false });
        return;
    }
    if (factory === undefined && !Array.isArray(deps)) {
        delete definedModules[name];
        if (typeof deps === 'function') {
            const cjs = deps.length > 0;
            const cjsDeps = cjs ? ['require', 'exports', 'module'].slice(0, deps.length) : [];
            namedDefs[name] = { deps: cjsDeps, factory: deps, cjs };
            startNamedFactory(name, cjsDeps, deps, cjs);
        } else {
            delete namedDefs[name];
            definedModules[name] = deps;
            const p = Promise.resolve(deps);
            namedPromises[name] = p;
            modulePromises[name] = p;
        }
        return;
    }
    // Allow re-defining an already defined module (e.g. echarts.vue re-defining "vue")
    delete definedModules[name];
    namedDefs[name] = { deps, factory, cjs: false };
    startNamedFactory(name, deps, factory, false);
}
amdDefine.amd = {};

export function amdRequire(deps, onLoad, onError) {
    if (typeof deps === 'string') {
        const id = mapId(deps);
        if (Object.prototype.hasOwnProperty.call(definedModules, id)) {
            return definedModules[id];
        }
        if (Object.prototype.hasOwnProperty.call(definedModules, deps)) {
            return definedModules[deps];
        }
        throw new Error(`Module '${deps}' has not been loaded yet`);
    }
    const list = Array.isArray(deps) ? deps : [];
    const p = Promise.all(list.map((d) => loadModule(d)));
    if (onLoad) {
        p.then(
            (mods) => onLoad.apply(null, mods),
            (err) => {
                if (onError) onError(err);
                else console.error('AMD require failed:', err);
            }
        );
    } else if (onError) {
        p.catch(onError);
    }
    return p;
}

amdRequire.config = function (options) {
    if (!options) return;
    if (options.baseUrl !== undefined) cfg.baseUrl = options.baseUrl;
    if (options.urlArgs !== undefined) cfg.urlArgs = options.urlArgs;
    if (options.paths) Object.assign(cfg.paths, options.paths);
    if (options.shim) Object.assign(cfg.shim, options.shim);
    if (options.map) {
        for (const k of Object.keys(options.map)) {
            cfg.map[k] = Object.assign(cfg.map[k] || {}, options.map[k]);
        }
    }
};

amdRequire.toUrl = function (moduleName) {
    return resolvePathOnly(moduleName, false);
};

amdRequire.defined = function (id) {
    const mapped = mapId(id);
    return (
        Object.prototype.hasOwnProperty.call(definedModules, id) ||
        Object.prototype.hasOwnProperty.call(definedModules, mapped) ||
        Boolean(lazyLoaders[id] || lazyLoaders[mapped])
    );
};

amdRequire.specified = function (id) {
    const mapped = mapId(id);
    return (
        amdRequire.defined(id) ||
        Boolean(modulePromises[id] || modulePromises[mapped]) ||
        Boolean(cfg.map && cfg.map['*'] && cfg.map['*'][id]) ||
        Boolean(cfg.paths && (cfg.paths[id] || cfg.paths[mapped]))
    );
};

amdRequire.undef = function (id) {
    const mapped = mapId(id);
    delete definedModules[id];
    delete definedModules[mapped];
    delete modulePromises[id];
    delete modulePromises[mapped];
    delete namedPromises[id];
    delete namedPromises[mapped];
    delete namedErrors[id];
    delete namedErrors[mapped];
    delete namedDefs[id];
    delete namedDefs[mapped];
};

export function installGlobalAmd() {
    if (typeof window === 'undefined') return;
    if (!window.define) {
        window.define = amdDefine;
    }
    if (!window.requirejs) {
        window.requirejs = amdRequire;
    }
    if (!window.require) {
        window.require = amdRequire;
    }
}
