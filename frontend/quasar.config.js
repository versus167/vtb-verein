/* eslint-env node */
import { configure } from 'quasar/wrappers'

export default configure(function (/* ctx */) {
  return {
    boot: ['pinia', 'axios', 'auth', 'theme', 'saison', 'notify', 'zurueck'],

    css: ['app.scss', 'saison.scss'],

    extras: [
      'roboto-font',
      'material-icons',
    ],

    build: {
      target: {
        browser: ['es2019', 'edge88', 'firefox78', 'chrome87', 'safari13.1'],
        node: 'node22',
      },
      vueRouterMode: 'history',
      vitePlugins: [],
    },

    devServer: {
      open: false,
      port: 9000,
      proxy: {
        '/api': {
          target: 'http://localhost:8000',
          changeOrigin: true,
        },
      },
    },

    framework: {
      config: {
        notify: {
          position: 'top-right',
          timeout: 3000,
        },
      },
      iconSet: 'material-icons',
      lang: 'de',
      plugins: [
        'Notify',
        'Dialog',
        'Loading',
        'LocalStorage',
      ],
    },

    animations: [],

    pwa: {
      workboxMode: 'InjectManifest',
      injectPwaMetaTags: true,
      swFilename: 'sw.js',
      manifestFilename: 'manifest.json',
      useCredentialsForManifestTag: false,
      // Der Custom-SW (custom-service-worker.js, enthält die Push-Handler) wird
      // via esbuild gebaut. Standardmäßig gilt das App-Browser-Target (inkl.
      // safari13.1) — dorthin kann esbuild workbox' Destructuring nicht
      // heruntertranspilieren ("not supported yet"). Ein Service Worker läuft
      // ohnehin nur in modernen Browsern, daher hier ein modernes Target.
      extendPWACustomSWConf (esbuildConf) {
        esbuildConf.target = 'es2020'
      },
    },
  }
})
