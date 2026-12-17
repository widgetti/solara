<template>
    <div
        v-if="!widgets || widgets.length === 0"
        class="solara-markdown rendered_html jp-RenderedHTMLCommon"
        :style="style"
        v-html="html"
    ></div>
    <div
        v-else
        class="solara-markdown rendered_html jp-RenderedHTMLCommon"
        :style="style"
    >
        <div ref="content" v-html="html"></div>
        <div ref="widgetStaging" class="solara-markdown-widget-staging" style="display: none">
            <div
                v-for="item in widgets"
                :key="item.slot_id"
                :data-solara-widget-source="item.slot_id"
            >
                <jupyter-widget :widget="item.widget">loading widget...</jupyter-widget>
            </div>
        </div>
    </div>
</template>

<script>
module.exports = {
    mounted() {
        this._renderGen = 0;
        this._isDestroyed = false;
        this._lastHtml = this.html;
        this._lastWidgetsKey = this.widgetsKey();
        this._mountedSources = new Map();
        this.latexSettings = {
            delimiters: [
                { left: "$$", right: "$$", display: true },
                { left: "$", right: "$", display: false },
                { left: "\\[", right: "\\]", display: true },
                { left: "\\(", right: "\\)", display: false },
            ],
            ignoredClasses: ["solara-markdown-output", "jupyter-widgets", "solara-markdown-widget-staging"],
        };
        this.mountWidgets();
        this.postProcess();
    },
    beforeUpdate() {
        if (this.html !== this._lastHtml || this.widgetsKey() !== this._lastWidgetsKey) {
            this.restoreWidgets();
        }
    },
    updated() {
        this._lastHtml = this.html;
        this._lastWidgetsKey = this.widgetsKey();
        this.mountWidgets();
    },
    beforeDestroy() {
        this._isDestroyed = true;
        this.restoreWidgets();
    },
    beforeUnmount() {
        this._isDestroyed = true;
        this.restoreWidgets();
    },
    watch: {
        html() {
            this.$nextTick(() => {
                this.mountWidgets();
                this.postProcess();
            });
        },
        widgets() {
            this.$nextTick(() => {
                this.mountWidgets();
                this.postProcess();
            });
        },
    },
    methods: {
        widgetsKey() {
            if (!this.widgets || this.widgets.length === 0) {
                return "";
            }
            return this.widgets.map((item) => `${item.slot_id}:${item.widget}`).join(",");
        },
        restoreWidgets() {
            const staging = this.$refs.widgetStaging;
            if (!staging || !this._mountedSources || this._mountedSources.size === 0) {
                return;
            }
            // Only move back sources that this instance itself mounted, never a nested Markdown's sources.
            this._mountedSources.forEach((source) => {
                if (source && source.parentNode !== staging) {
                    staging.appendChild(source);
                }
            });
            this._mountedSources.clear();
        },
        mountWidgets() {
            const content = this.$refs.content;
            const staging = this.$refs.widgetStaging;
            if (!content || !staging || !this.widgets || this.widgets.length === 0) {
                return;
            }
            if (!this._mountedSources) {
                this._mountedSources = new Map();
            }
            for (const item of this.widgets) {
                const slot = content.querySelector(`[data-solara-widget-slot="${item.slot_id}"]`);
                let source = this._mountedSources.get(item.slot_id);
                if (!source) {
                    source = Array.from(staging.children).find(
                        (child) => child.getAttribute && child.getAttribute("data-solara-widget-source") === item.slot_id
                    );
                }
                if (slot && source && source.parentNode !== slot) {
                    slot.textContent = "";
                    slot.appendChild(source);
                    this._mountedSources.set(item.slot_id, source);
                }
            }
        },
        isInsideLiveOutput(node, root) {
            let cur = node;
            while (cur && cur !== root) {
                if (
                    cur.classList &&
                    (cur.classList.contains("solara-markdown-output") ||
                        cur.classList.contains("jupyter-widgets") ||
                        cur.classList.contains("solara-markdown-widget-staging"))
                ) {
                    return true;
                }
                cur = cur.parentElement;
            }
            return false;
        },
        hasMath(el) {
            const text = el.textContent || "";
            return text.includes("$") || text.includes("\\[") || text.includes("\\(");
        },
        getSharedState() {
            const sym = Symbol.for("solara.markdown.state");
            if (!window[sym]) {
                window[sym] = {
                    katexPromise: null,
                    mermaidPromise: null,
                    requirePromise: null,
                    katexRenderFn: null,
                };
            }
            return window[sym];
        },
        getSolaraGlobal() {
            return window.solara && !(window.solara instanceof Element) ? window.solara : null;
        },
        getMathJaxHub() {
            const mj = window.MathJax;
            if (mj && !(mj instanceof Element) && mj.Hub && typeof mj.Hub.Queue === "function") {
                return mj.Hub;
            }
            return null;
        },
        async postProcess() {
            const gen = ++this._renderGen;
            const el = this.$el;
            if (!el || this._isDestroyed) {
                return;
            }
            el.querySelectorAll("a").forEach((a) => {
                if (this.isInsideLiveOutput(a, el)) {
                    return;
                }
                this.setupRouter(a);
            });

            const mermaidNodes = Array.from(el.querySelectorAll(".mermaid")).filter(
                (node) => !this.isInsideLiveOutput(node, el) && !node.getAttribute("data-processed")
            );
            if (mermaidNodes.length > 0) {
                try {
                    if (!this.mermaid) {
                        this.mermaid = await this.loadMermaid();
                    }
                    if (gen !== this._renderGen || this._isDestroyed) {
                        return;
                    }
                    if (this.mermaid.run) {
                        await this.mermaid.run({ nodes: mermaidNodes });
                    } else {
                        this.mermaid.init(undefined, mermaidNodes);
                    }
                } catch (e) {
                    console.warn("Mermaid rendering failed", e);
                }
            }

            if (gen !== this._renderGen || this._isDestroyed) {
                return;
            }

            const mathJaxHub = this.getMathJaxHub();
            if (mathJaxHub) {
                mathJaxHub.Queue(["Typeset", mathJaxHub, el]);
            } else if (this.hasMath(el)) {
                try {
                    const state = this.getSharedState();
                    const renderMath =
                        state.katexRenderFn || (typeof window.renderMathInElement === "function" ? window.renderMathInElement : null);
                    if (renderMath) {
                        renderMath(el, this.latexSettings);
                    } else {
                        const loaded = await this.loadKatexExt();
                        if (gen !== this._renderGen || this._isDestroyed) {
                            return;
                        }
                        if (typeof loaded === "function") {
                            state.katexRenderFn = loaded;
                            loaded(el, this.latexSettings);
                        }
                    }
                } catch (e) {
                    console.warn("KaTeX rendering failed", e);
                }
            }
        },
        setupRouter(a) {
            const hrefAttr = a.attributes["href"];
            if (!hrefAttr) {
                return;
            }
            let href = hrefAttr.value;
            if (href.startsWith("./")) {
                href = location.pathname.replace(/\/$/, "") + href.substr(1);
                a.setAttribute("href", href);
                // The href attribute keeps the root path, but the router takes paths relative to it.
                const sol = this.getSolaraGlobal();
                const rootPath = ((sol && sol.rootPath) || "").replace(/\/$/, "");
                if (rootPath && href.startsWith(rootPath + "/")) {
                    href = href.slice(rootPath.length);
                }
            }
            const authLink = href.startsWith("/_solara/auth/");
            if ((href.startsWith("./") || (href.startsWith("/") && !href.startsWith("//"))) && !authLink) {
                a.onclick = (e) => {
                    const sol = this.getSolaraGlobal();
                    if (sol && sol.router && typeof sol.router.push === "function") {
                        sol.router.push(href);
                        e.preventDefault();
                    }
                };
            } else if (href.startsWith("#")) {
                href = location.pathname + href;
                a.setAttribute("href", href);
            }
        },
        async loadKatex() {
            require.config({
                map: {
                    "*": {
                        katex: `${this.getCdn()}/katex@0.16.9/dist/katex.min.js`,
                    },
                },
            });
            const cssUrl = `${this.getCdn()}/katex@0.16.9/dist/katex.min.css`;
            if (!document.querySelector(`link[href="${cssUrl}"]`)) {
                const link = document.createElement("link");
                link.type = "text/css";
                link.rel = "stylesheet";
                link.href = cssUrl;
                document.head.appendChild(link);
            }
        },
        async loadKatexExt() {
            const state = this.getSharedState();
            if (!(state.katexPromise instanceof Promise)) {
                state.katexPromise = (async () => {
                    await this.loadRequire();
                    await this.loadKatex();
                    return (await this.import([`${this.getCdn()}/katex@0.16.9/dist/contrib/auto-render.min.js`]))[0];
                })().catch((e) => {
                    state.katexPromise = null;
                    throw e;
                });
            }
            return state.katexPromise;
        },
        async loadMermaid() {
            const state = this.getSharedState();
            if (!(state.mermaidPromise instanceof Promise)) {
                state.mermaidPromise = (async () => {
                    const mermaid = (await this.import([`${this.getCdn()}/mermaid@10.8.0/dist/mermaid.min.js`]))[0];
                    if (mermaid && typeof mermaid.initialize === "function") {
                        mermaid.initialize({ startOnLoad: false, securityLevel: "strict" });
                    }
                    return mermaid;
                })().catch((e) => {
                    state.mermaidPromise = null;
                    throw e;
                });
            }
            return state.mermaidPromise;
        },
        import(dependencies) {
            return this.loadRequire().then(() => {
                const jv = window.jupyterVue && !(window.jupyterVue instanceof Element) ? window.jupyterVue : null;
                if (jv && jv.Vue) {
                    // in jupyterlab, we take Vue from ipyvue/jupyterVue
                    define("vue", [], () => jv.Vue);
                } else {
                    define("vue", ["jupyter-vue"], (jupyterVue) => jupyterVue.Vue);
                }
                return new Promise((resolve, reject) => {
                    requirejs(dependencies, (...modules) => resolve(modules), reject);
                });
            });
        },
        loadRequire() {
            if (typeof window.requirejs === "function") {
                return Promise.resolve();
            }
            const state = this.getSharedState();
            if (!(state.requirePromise instanceof Promise)) {
                state.requirePromise = new Promise((resolve, reject) => {
                    const script = document.createElement("script");
                    script.src = `${this.getCdn()}/requirejs@2.3.6/require.min.js`;
                    script.onload = resolve;
                    script.onerror = (e) => {
                        state.requirePromise = null;
                        reject(e);
                    };
                    document.head.appendChild(script);
                });
            }
            return state.requirePromise;
        },
        getJupyterBaseUrl() {
            // if base url is set, we use ./ for relative paths compared to the base url
            if (document.getElementsByTagName("base").length) {
                return "./";
            }
            const labConfigData = document.querySelector("script#jupyter-config-data");
            if (labConfigData) {
                /* lab and Voila */
                try {
                    const parsed = JSON.parse(labConfigData.textContent);
                    if (parsed && typeof parsed.baseUrl === "string") {
                        return parsed.baseUrl;
                    }
                } catch (e) {
                    console.warn("Failed to parse jupyter-config-data", e);
                }
            }
            let base = document.body.dataset.baseUrl || document.baseURI;
            if (!base.endsWith("/")) {
                base += "/";
            }
            return base;
        },
        getCdn() {
            const sol = this.getSolaraGlobal();
            if (this.cdn) {
                return this.cdn;
            }
            if (sol && typeof sol.cdn === "string" && sol.cdn) {
                return sol.cdn;
            }
            return `${this.getJupyterBaseUrl()}_solara/cdn`;
        },
    },
};
</script>
