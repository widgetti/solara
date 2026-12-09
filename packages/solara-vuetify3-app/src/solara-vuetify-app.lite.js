import * as Vue from 'vue';
import * as solaraBase from './solara';

let vuetifyPromise = null;

function loadVuetify() {
    if (!vuetifyPromise) {
        vuetifyPromise = import(/* webpackChunkName: "vuetify" */ './vuetify-chunk')
            .then((mod) => {
                const { Vuetify, vuetifyPlugin } = mod.createVuetifyPlugin();
                if (typeof window !== 'undefined') {
                    window.Vuetify = Vuetify;
                    window.vuetifyPlugin = vuetifyPlugin;
                    if (window.solara) {
                        if (typeof mod.registerVuetifyLayoutProvider === 'function') {
                            window.solara.registerVuetifyLayoutProvider = mod.registerVuetifyLayoutProvider;
                        }
                        if (mod.colors) {
                            window.solara.vuetifyColors = mod.colors;
                        }
                    }
                }
                return {
                    Vuetify,
                    vuetifyPlugin,
                    registerVuetifyLayoutProvider: mod.registerVuetifyLayoutProvider,
                };
            })
            .catch((err) => {
                vuetifyPromise = null;
                throw err;
            });
    }
    return vuetifyPromise;
}

const solara = Object.assign({}, solaraBase, { loadVuetify });

export { solara, Vue };
