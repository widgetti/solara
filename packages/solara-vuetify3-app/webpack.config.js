var path = require('path');
const MiniCssExtractPlugin = require("mini-css-extract-plugin");

const insertLiteChunkCss = function (linkTag) {
    var ref = document.querySelector('link.solara-template-css');
    if (ref && ref.parentNode) {
        ref.parentNode.insertBefore(linkTag, ref.nextSibling);
    } else {
        document.head.appendChild(linkTag);
    }
};

var rules = [
    { test: /\.css$/, use: [MiniCssExtractPlugin.loader, 'css-loader'] },
    // required to load font-awesome
    {
        test: /\.woff2(\?v=\d+\.\d+\.\d+)?$/,
        type: 'asset',
    },
    {
        test: /\.woff(\?v=\d+\.\d+\.\d+)?$/,
        type: 'asset',
    },
    {
        test: /\.ttf(\?v=\d+\.\d+\.\d+)?$/,
        type: 'asset',
    },
    {
        test: /\.eot(\?v=\d+\.\d+\.\d+)?$/,
        type: 'asset',
    },
    {
        test: /\.svg(\?v=\d+\.\d+\.\d+)?$/,
        type: 'asset',
    }
];

module.exports = [
    {
        plugins: [new MiniCssExtractPlugin({filename: 'fonts.css'})],
        entry: './src/fonts.js',
        output: {
            filename: 'fonts.js',
            path: path.resolve(__dirname, 'dist'),
            libraryTarget: 'umd',
            publicPath: 'auto',
        },
        module: {
            rules: rules
        },
        mode: 'production',
    },
    {
        plugins: [new MiniCssExtractPlugin({filename: 'main7.css'})],
        entry: './src/solara-vuetify-app.js',
        output: {
            filename: 'solara-vuetify-app7.min.js',
            path: path.resolve(__dirname, 'dist'),
            libraryTarget: 'umd',
            publicPath: 'auto',
        },
        module: {
            rules: rules
        },
        resolve: {
            alias: {
                vue$: 'vue/dist/vue.esm-bundler.js',
            }
        },
        mode: 'production',
    },
    {
        plugins: [new MiniCssExtractPlugin({filename: 'main7.css'})],
        entry: './src/solara-vuetify-app.js',
        output: {
            filename: 'solara-vuetify-app7.js',
            path: path.resolve(__dirname, 'dist'),
            libraryTarget: 'umd',
            publicPath: 'auto',
            devtoolModuleFilenameTemplate: `webpack://@widgetti/solara-vuetify3-app`
        },
        module: {
            rules: rules
        },
        resolve: {
            alias: {
                vue$: 'vue/dist/vue.esm-bundler.js',
            }
        },
        mode: 'development',
    },
    {
        plugins: [new MiniCssExtractPlugin({filename: 'main8.css'})],
        entry: './src/solara-vuetify-app.js',
        output: {
            filename: 'solara-vuetify-app8.min.js',
            path: path.resolve(__dirname, 'dist'),
            libraryTarget: 'umd',
            publicPath: 'auto',
        },
        devtool: 'source-map',
        module: {
            rules: rules
        },
        resolve: {
            alias: {
                "@widgetti/solara-widget-manager": "@widgetti/solara-widget-manager8",
                vue$: 'vue/dist/vue.esm-bundler.js',
            }
        },
        mode: 'production',
    }, {
        plugins: [new MiniCssExtractPlugin({filename: 'main8.css'})],
        entry: './src/solara-vuetify-app.js',
        output: {
            filename: 'solara-vuetify-app8.js',
            path: path.resolve(__dirname, 'dist'),
            libraryTarget: 'umd',
            publicPath: 'auto',
            devtoolModuleFilenameTemplate: `webpack://@widgetti/solara-vuetify3-app`
        },
        devtool: 'source-map',
        module: {
            rules: rules
        },
        resolve: {
            alias: {
                "@widgetti/solara-widget-manager": "@widgetti/solara-widget-manager8",
                vue$: 'vue/dist/vue.esm-bundler.js',
            }
        },
        mode: 'development',
    },
    {
        name: 'lite8-dev',
        plugins: [new MiniCssExtractPlugin({filename: 'main8.lite.css', chunkFilename: 'lite.[name].css', insert: insertLiteChunkCss})],
        entry: './src/solara-vuetify-app.lite.js',
        output: {
            filename: 'solara-vuetify-app8.lite.js',
            chunkFilename: 'lite.[name].js',
            path: path.resolve(__dirname, 'dist'),
            libraryTarget: 'umd',
            publicPath: 'auto',
            devtoolModuleFilenameTemplate: `webpack://@widgetti/solara-vuetify3-app`
        },
        devtool: 'source-map',
        module: {
            rules: rules
        },
        optimization: {
            splitChunks: {
                cacheGroups: {
                    defaultVendors: {
                        test: /[\\/]node_modules[\\/](?!vuetify[\\/])/,
                        priority: -10,
                        reuseExistingChunk: true,
                    },
                },
            },
        },
        resolve: {
            alias: {
                "@widgetti/solara-widget-manager": path.resolve(__dirname, "../solara-widget-manager8/lite/index.js"),
                vue$: 'vue/dist/vue.esm-bundler.js',
                '@jupyterlab/codemirror': path.resolve(__dirname, "../solara-vuetify-app/src/empty.js"),
                'postcss': path.resolve(__dirname, "../solara-vuetify-app/src/empty.js"),
                'moment': path.resolve(__dirname, "../solara-vuetify-app/src/empty.js"),
            },
            modules: [
                'node_modules',
                path.resolve(__dirname, '../solara-widget-manager8/node_modules'),
            ],
        },
        mode: 'development',
    },
    {
        name: 'lite8-prod',
        plugins: [new MiniCssExtractPlugin({filename: 'main8.lite.css', chunkFilename: 'lite.[name].min.css', insert: insertLiteChunkCss})],
        entry: './src/solara-vuetify-app.lite.js',
        output: {
            filename: 'solara-vuetify-app8.lite.min.js',
            chunkFilename: 'lite.[name].min.js',
            path: path.resolve(__dirname, 'dist'),
            libraryTarget: 'umd',
            publicPath: 'auto',
        },
        devtool: 'source-map',
        module: {
            rules: rules
        },
        optimization: {
            splitChunks: {
                cacheGroups: {
                    defaultVendors: {
                        test: /[\\/]node_modules[\\/](?!vuetify[\\/])/,
                        priority: -10,
                        reuseExistingChunk: true,
                    },
                },
            },
        },
        resolve: {
            alias: {
                "@widgetti/solara-widget-manager": path.resolve(__dirname, "../solara-widget-manager8/lite/index.js"),
                vue$: 'vue/dist/vue.esm-bundler.js',
                '@jupyterlab/codemirror': path.resolve(__dirname, "../solara-vuetify-app/src/empty.js"),
                'postcss': path.resolve(__dirname, "../solara-vuetify-app/src/empty.js"),
                'moment': path.resolve(__dirname, "../solara-vuetify-app/src/empty.js"),
            },
            modules: [
                'node_modules',
                path.resolve(__dirname, '../solara-widget-manager8/node_modules'),
            ],
        },
        mode: 'production',
    },
];
