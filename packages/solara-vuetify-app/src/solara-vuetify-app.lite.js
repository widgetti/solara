import Vue from 'vue';
import { addCompiler } from '@mariobuikhuizen/vue-compiler-addon';
import * as solaraBase from './solara';

addCompiler(Vue);

let vuetifyPromise = null;

function loadVuetify() {
    if (!vuetifyPromise) {
        vuetifyPromise = import(/* webpackChunkName: "vuetify" */ './vuetify-chunk')
            .then((mod) => {
                const Vuetify = mod.default || mod;
                Vue.use(Vuetify);
                if (typeof window !== 'undefined') {
                    window.Vuetify = Vuetify;
                    if (window.solara && mod.colors) {
                        window.solara.vuetifyColors = mod.colors;
                    }
                }
                return Vuetify;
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
