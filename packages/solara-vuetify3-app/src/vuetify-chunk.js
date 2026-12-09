import { getCurrentInstance, onBeforeUnmount, onMounted } from 'vue';
import * as Vuetify from 'vuetify';
import 'vuetify/dist/vuetify.min.css';
import * as components from 'vuetify/components';
import * as labComponents from 'vuetify/labs/components';
import * as directives from 'vuetify/directives';
import colors from 'vuetify/util/colors';
import { createLayout, VuetifyLayoutKey } from 'vuetify/lib/composables/layout.js';

export { colors };

export function registerVuetifyLayoutProvider(vue3App) {
    if (!vue3App || typeof vue3App.component !== 'function') {
        return;
    }
    if (vue3App.component('solara-vuetify-layout-provider')) {
        return;
    }
    vue3App.component('solara-vuetify-layout-provider', {
        name: 'SolaraVuetifyLayoutProvider',
        setup() {
            const instance = getCurrentInstance();
            const appProvides = vue3App._context && vue3App._context.provides;
            if (appProvides && Object.prototype.hasOwnProperty.call(appProvides, VuetifyLayoutKey)) {
                delete appProvides[VuetifyLayoutKey];
            }
            const { layoutRef } = createLayout({ fullHeight: true });
            const layoutObj = instance && instance.provides && instance.provides[VuetifyLayoutKey];
            if (layoutObj) {
                if (appProvides) {
                    appProvides[VuetifyLayoutKey] = layoutObj;
                } else {
                    vue3App.provide(VuetifyLayoutKey, layoutObj);
                }
            }
            onMounted(() => {
                const rootEl =
                    (instance && instance.parent && instance.parent.vnode && instance.parent.vnode.el) ||
                    (typeof document !== 'undefined' ? document.getElementById('app') : null);
                if (rootEl) {
                    layoutRef.value = rootEl;
                }
            });
            onBeforeUnmount(() => {
                if (appProvides && appProvides[VuetifyLayoutKey] === layoutObj) {
                    delete appProvides[VuetifyLayoutKey];
                }
            });
            return () => null;
        },
    });
}

export function createVuetifyPlugin() {
    const rawThemes = typeof window !== 'undefined' ? window.vuetifyThemes || {} : {};
    const themes = Object.fromEntries(
        Object.entries(rawThemes).map(([name, theme]) => [
            name,
            theme.colors ? theme : { dark: name === 'dark', colors: theme },
        ]),
    );
    const isDark =
        typeof window !== 'undefined'
            ? window.app && typeof window.app.dark === 'boolean'
                ? window.app.dark
                : typeof window.inDarkMode === 'function'
                  ? window.inDarkMode()
                  : false
            : false;
    const vuetifyPlugin = Vuetify.createVuetify({
        components: {
            ...components,
            ...labComponents,
        },
        directives,
        theme: {
            defaultTheme: isDark ? 'dark' : 'light',
            themes,
        },
    });
    return { Vuetify, vuetifyPlugin };
}
