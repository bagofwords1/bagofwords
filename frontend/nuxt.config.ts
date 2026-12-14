import { defineNuxtConfig } from "nuxt/config"
import { createHash } from "node:crypto"
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs"
import { join } from "node:path"

// Content hash per vendored /libs file, baked into the bundle as
// __BOW_LIB_HASHES__ (utils/artifactIframe.ts libUrl). The libs are
// downloaded before `nuxt generate` (Dockerfile, boot_stack.sh), so a hashed
// URL changes exactly when the file does — which is what lets the backend
// serve hashed /libs URLs with an immutable Cache-Control (app/core/spa.py).
function artifactLibHashes(): Record<string, string> {
  const root = typeof __dirname !== "undefined" ? __dirname : process.cwd()
  const dir = join(root, "public", "libs")
  const out: Record<string, string> = {}
  if (!existsSync(dir)) return out
  for (const name of readdirSync(dir)) {
    if (!/\.(js|css)$/.test(name)) continue
    const file = join(dir, name)
    if (!statSync(file).isFile()) continue
    out[name] = createHash("sha256").update(readFileSync(file)).digest("hex").slice(0, 16)
  }
  return out
}

export default defineNuxtConfig({
  devtools: { enabled: true },
  ssr: false,

  // Security (CVE-2026-128070 / SNYK-JS-NUXTSCHEMA-22552450 + -22552451):
  // @nuxt/schema's findWorkspaceDir can resolve the workspace root to a PARENT
  // directory (triggered by a stray lockfile or settings-only workspace file
  // above the package), and Nuxt then adds that wider tree to the Vite dev
  // server's file-system allow-list — letting `nuxt dev`, when reachable from
  // an untrusted network, serve files from it via `/_nuxt/@fs/`. Pinning the
  // workspace to this frontend package is the advisory's own non-breaking
  // mitigation (the upstream fix is the Nuxt 4 upgrade, deferred — see .snyk).
  // Production is unaffected: it ships a static `nuxt generate` .output served
  // by FastAPI, with no Vite dev server. Paired with `vite.server.fs.allow`
  // (['.'] + optional node_modules) below for defence in depth.
  workspaceDir: typeof __dirname !== "undefined" ? __dirname : process.cwd(),

  modules: [
    "@nuxt/ui",
    "@sidebase/nuxt-auth",
    'nuxt-tiptap-editor',
    '@nuxtjs/mdc',
    '@nuxt-alt/proxy',
    'nuxt-3-intercom',
    'nuxt-echarts',
    'nuxt-monaco-editor'
  ],

  echarts: {
    charts: [
      'BarChart',
      'LineChart',
      'PieChart',
      'ScatterChart',
      'EffectScatterChart',
      'BoxplotChart',
      'CandlestickChart',
      'GaugeChart',
      'FunnelChart',
      'HeatmapChart',
      'LinesChart',
      'MapChart',
      'ParallelChart',
      'RadarChart',
      'SunburstChart',
      'TreeChart',
      'TreemapChart'
    ],
    components: [
      'AriaComponent',
      'AxisPointerComponent',
      'BrushComponent',
      'CalendarComponent',
      'DataZoomComponent',
      'DataZoomInsideComponent',
      'DataZoomSliderComponent',
      'DatasetComponent',
      'GridComponent',
      'LegendComponent',
      'MarkLineComponent',
      'MarkPointComponent',
      'ParallelComponent',
      'RadarComponent'
    ]
  },

  intercom: {
    appId: 'ocwih86k',
    autoBoot: false
  },

  tiptap: {
    prefix: 'Tiptap'
  },

  plugins: [
    '~/plugins/vue-draggable-resizable.client.js',
    '~/plugins/vue-flow.client.js',
    '~/plugins/i18n.ts',
  ],

  css: [
    // tokens.css first: it defines the CSS variables (and the global
    // baseline) that the sheets below, and tailwind.config.ts, resolve
    // against. Order matters — anything that overrides a token must load
    // after it.
    '~/assets/css/tokens.css',
    '~/assets/css/instruction-prose.css',
    '~/assets/css/chat-prose.css',
    '~/assets/css/rtl.css',
    '~/assets/css/transitions.css',
    '~/assets/css/data-table.css',
    '~/assets/css/mobile.css',
    '~/assets/css/layout.css',
  ],

  imports: {
    dirs: ['ee/composables'],
    presets: [
      { from: 'vue-i18n', imports: ['useI18n'] },
    ],
  },

  icon: {
    // Render icons as true inline <svg> instead of the default CSS mask-image
    // ('css') mode. CSS mode rasterizes the icon's mask at the element's
    // device-pixel resolution, so on Retina/HiDPI displays (DPR 2-3) icons look
    // crisp, but on DPR 1 monitors and fractional OS scaling (125%/150%) the
    // mask is sampled at too low a resolution and the heroicons (bug-ant,
    // thumbs up/down, etc.) appear pixelated. SVG mode lets the browser
    // rasterize the vector per-frame at the real composited resolution.
    mode: 'svg',
    localApiEndpoint: '/_nuxt_icon',
    serverBundle: {
      collections: ['heroicons', 'lucide'],
    },
    clientBundle: {
      scan: true,
    },
    fallbackToApi: false,
  },

  // NOTE: no `app.pageTransition` / `app.layoutTransition` here, deliberately.
  //
  // They were added in 710c22b and reverted in the same PR after they blanked
  // the home route. Vue's <Transition> can only animate a component whose
  // template has a SINGLE ELEMENT root; anything else renders a Fragment and
  // Vue bails with "node that cannot be animated". A leading HTML comment
  // counts as a root node, so `<!-- … --> <div>` is already a fragment.
  //
  // 15 of this app's 68 pages are fragments today, among them the ones that
  // matter most: index.vue, reports/[id]/index.vue, r/[id]/index.vue and all
  // four users/* auth pages. Enabling route transitions would mean giving
  // every one of them a single wrapper element — restructuring the DOM of the
  // app's most important routes for a 160ms fade — and any new page that
  // starts with a comment would silently break again.
  //
  // If you want this back, the prerequisite is a lint rule or test that
  // enforces a single element root on every page component. Until then the
  // trade is not worth it.

  colorMode: {
    preference: 'system'
  },

  proxy: {
    debug: true,
    experimental: {
        listener: true
    },
    proxies: {
        '/.well-known': {
            target: process.env.BOW_API_TARGET || 'http://127.0.0.1:8000',
            changeOrigin: true,
            secure: false,
            rewrite: (path) => path
        },
        '/mcp': {
            target: process.env.BOW_API_TARGET || 'http://127.0.0.1:8000',
            changeOrigin: true,
            secure: false,
            rewrite: (path) => `/api${path}`
        },
        '/swagger': {
            target: process.env.BOW_API_TARGET || 'http://127.0.0.1:8000',
            changeOrigin: true,
            secure: false,
            rewrite: (path) => path
        },
        '/openapi.json': {
            target: process.env.BOW_API_TARGET || 'http://127.0.0.1:8000',
            changeOrigin: true,
            secure: false,
            rewrite: (path) => path
        },
        '/excel': {
            target: process.env.BOW_API_TARGET || 'http://127.0.0.1:8000',
            changeOrigin: true,
            secure: false,
            rewrite: (path) => `/api${path}`
        },
        '/api': {
            xfwd: true, // Append the actual client address; backend trusts only configured proxy peers.
            target: process.env.BOW_API_TARGET || 'http://127.0.0.1:8000',
            changeOrigin: true,
            secure: false,
            rewrite: (path) => path,
            headers: {
                'Connection': 'keep-alive'
            },
            // changeOrigin rewrites Host to the upstream, so the backend would
            // otherwise derive OAuth redirect_uri from 127.0.0.1:8000. Pass the
            // X-Forwarded-Host/Proto of a proxy in front of us (ingress, tunnel)
            // through unchanged, and preserve the incoming Host for direct
            // local dev (including non-default ports). Set on proxyReq because
            // static `headers` would overwrite the incoming values.
            configure: (proxy) => {
                proxy.on('proxyReq', (proxyReq, req) => {
                    proxyReq.setHeader('X-Forwarded-Host', req.headers['x-forwarded-host'] || req.headers.host || 'localhost:3000')
                    proxyReq.setHeader('X-Forwarded-Proto', req.headers['x-forwarded-proto'] || 'http')
                })
            }
        }
    }
},

  auth: {
    baseURL: '/api/', // Proxy now handled by NGINX
    provider: {
      type: 'local',
      pages: {
        login: '/users/sign-in',
        signup: '/users/sign-up'
      },
      endpoints: {
        signIn: { path: '/auth/jwt/login', method: 'post' },
        signOut: { path: '/auth/jwt/logout', method: 'post' },
        signUp: { path: '/auth/jwt/register', method: 'post' },
        getSession: { path: '/users/whoami', method: 'get' }
      },
      token: {
        signInResponseTokenPointer: '/access_token',
        type: 'Bearer',
        maxAgeInSeconds: 60 * 60 * 24 * 7, // 7 days
        // nuxt-auth 0.9 reads these flat keys; the cookie keeps its default
        // name (auth.token) so existing sessions survive. `Secure` is turned on
        // at runtime for HTTPS origins by plugins/00.auth-cookie-secure.client.ts,
        // because one build serves both HTTPS and plain-HTTP self-hosted installs.
        sameSiteAttribute: 'lax',
        secureCookieAttribute: false
      },
      session: {
        dataType: {
          id: 'string',
          name: 'string',
          email: 'string',
          is_superuser: 'boolean',
          organizations: '{ name: string, description: string | null, id: string, role: string, roles?: string[], permissions?: string[], resource_permissions?: Record<string, string[]>, is_enterprise?: boolean, usage_quota?: any }[]'
        }
      },
    },
    // nuxt-auth 0.9 reads `sessionRefresh`; the older `session.enableRefresh*`
    // keys are silently ignored. Re-checking on focus is safe because a failed
    // check only signs the user out on a 401 (patches/@sidebase+nuxt-auth+0.9.3.patch).
    sessionRefresh: {
      enableOnWindowFocus: true,
      enablePeriodically: false
    },
    globalAppMiddleware: {
      isEnabled: true
    },
    rewriteRedirects: true,
    fullPathRedirect: true
  },

  runtimeConfig: {
    public: {
      baseURL: '/api',
      environment: process.env.NODE_ENV,
    }
  },

  nitro: {
    experimental: {
      websocket: false
    }
  },

  // Allow ngrok domains to access the dev server (for Slack webhooks via frontend proxy)
  vite: {
    define: {
      __BOW_LIB_HASHES__: JSON.stringify(artifactLibHashes()),
    },
    server: {
      // Vite rejects requests whose Host header is not listed here (dev only).
      // Set BOW_ALLOWED_HOSTS (comma-separated, leading dot = any subdomain) to
      // allow specific hosts, e.g., ".ngrok-free.app,.sndbx.bow.ai".
      allowedHosts: process.env.BOW_ALLOWED_HOSTS
        ? process.env.BOW_ALLOWED_HOSTS.split(',').map(h => h.trim()).filter(Boolean)
        : [],
      // Dev only. Devboxes keep node_modules outside the checkout (a symlink
      // to a hard-linked tree on the node's dependency cache). Vite serves
      // raw ESM from node_modules for the excluded tiptap packages below and
      // refuses paths outside its allow list, so add that directory.
      fs: {
        allow: ['.', ...(process.env.BOW_NODE_MODULES_DIR ? [process.env.BOW_NODE_MODULES_DIR] : [])],
      },
      // Dev only. Pre-transform the app's own modules when the dev server
      // starts instead of on the first browser visit, which otherwise has
      // Vite compile several hundred files on demand (slow first page, and the
      // single Node process stops answering health probes meanwhile). Runs in
      // the background after the server is listening; HMR is unaffected.
      warmup: {
        clientFiles: [
          './layouts/**/*.vue',
          './pages/**/*.vue',
          './components/**/*.vue',
          './composables/**/*.ts',
        ],
      },
    },
    optimizeDeps: {
      // Heavy libraries that only load behind lazy component imports. Listing
      // them pre-bundles them at startup, so opening the first page that uses
      // one does not trigger a "new dependencies optimized, reloading" stall.
      // Must stay out of the exclude list below (not tiptap/prosemirror).
      entries: ['./pages/**/*.vue'],
      // nuxt-tiptap-editor puts the tiptap packages it registers into
      // build.transpile, which excludes them from Vite's dev pre-bundling —
      // they are served as raw ESM. The app's own tiptap deps
      // (@tiptap/extension-mention, @tiptap/suggestion) were NOT excluded, so
      // Vite pre-bundled them with a second, inlined copy of prosemirror-state.
      // Two prosemirror-state instances run separate auto-key counters, and
      // their unkeyed plugins collide ("RangeError: Adding different instances
      // of a keyed plugin (plugin$…)"), which aborts Editor creation and leaves
      // every instruction editor blank in dev. Exclude the whole
      // tiptap/prosemirror family so dev resolves exactly one copy of each
      // module. Production builds are unaffected (single Rollup graph).
      // CJS deps of excluded packages still need prebundling for ESM interop
      include: [
        'tiptap-markdown > markdown-it-task-lists',
        'monaco-editor',
        'mermaid',
        'ag-grid-vue3',
        '@vue-flow/core',
        'dagre-d3-es',
      ],
      exclude: [
        '@tiptap/extension-mention',
        '@tiptap/suggestion',
        '@tiptap/extension-link',
        '@tiptap/extension-image',
        '@tiptap/extension-table',
        '@tiptap/extension-table-row',
        '@tiptap/extension-table-cell',
        '@tiptap/extension-table-header',
        'tiptap-markdown',
        '@tiptap/pm',
        'prosemirror-changeset',
        'prosemirror-collab',
        'prosemirror-commands',
        'prosemirror-dropcursor',
        'prosemirror-gapcursor',
        'prosemirror-history',
        'prosemirror-inputrules',
        'prosemirror-keymap',
        'prosemirror-markdown',
        'prosemirror-menu',
        'prosemirror-model',
        'prosemirror-schema-basic',
        'prosemirror-schema-list',
        'prosemirror-state',
        'prosemirror-tables',
        'prosemirror-trailing-node',
        'prosemirror-transform',
        'prosemirror-view',
      ]
    }
  },

  routeRules: {
    '/libs/fonts/**': { headers: { 'Access-Control-Allow-Origin': '*' } },
    // Artifact/MCP shells must never be framed by URL (an attacker page would
    // become their parent and feed them artifact code in the app origin).
    // Mirrors ARTIFACT_SHELL_HEADERS in backend/app/core/spa.py, which serves
    // these files in production.
    '/mcp-artifact-app.html': { headers: { 'Content-Security-Policy': "frame-ancestors 'none'", 'X-Frame-Options': 'DENY' } },
    '/mcp-visualization-app.html': { headers: { 'Content-Security-Policy': "frame-ancestors 'none'", 'X-Frame-Options': 'DENY' } },
    '/artifact-sandbox.html': { headers: { 'Content-Security-Policy': "frame-ancestors 'none'", 'X-Frame-Options': 'DENY' } },
    '/data': { redirect: '/agents' },
    '/data/**': { redirect: '/agents/**' },
    // The org-wide evals page is gone — evals live in the Agents explorer, under
    // each agent's Evals group and under Global Evals. Redirected rather than
    // deleted because /evals has been linked from chat transcripts, docs and
    // bookmarks, and a 404 for those is worse than a hop.
    //
    // NOT '/evals/**': the run-detail route stays. A run spans cases that may
    // target different agents, so there is no single agent to nest it under,
    // and every run link already in an old transcript keeps working.
    '/evals': { redirect: '/agents' },
  },

  compatibilityDate: '2025-08-03',
})
