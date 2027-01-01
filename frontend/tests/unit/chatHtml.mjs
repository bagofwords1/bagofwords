// HTML inside a chat answer (utils/chatHtml.ts), rendered by the real markdown
// renderer in Chromium: formatting survives, nothing in it can run, load a
// frame, collect input or cover the page, streaming or finished.
//
// Run: cd frontend && node tests/unit/chatHtml.mjs
import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { chromium } from 'playwright'
import { CHROME_PATH } from './support/chromium.mjs'

const bundle = await build({
  stdin: {
    resolveDir: new URL('../..', import.meta.url).pathname,
    contents: `
      import { createApp, h, reactive } from 'vue'
      import { MarkdownRender, setCustomComponents } from 'markstream-vue'
      import { chatHtmlComponents, ChatSafeLink } from './utils/chatHtml.ts'
      setCustomComponents({ ...chatHtmlComponents, link: ChatSafeLink, 'bow-figure': { props: ['node'], render: () => h('i', { 'data-figure': '' }, 'figure') } })
      window.show = (content, final = true) => {
        window.ran = 0
        window.state = reactive({ content, final })
        document.body.innerHTML = '<div id="app"></div>'
        createApp({ render: () => h(MarkdownRender, { content: state.content, final: state.final, typewriter: false, renderCodeBlocksAsPre: true, customHtmlTags: ['bow-figure'] }) }).mount('#app')
      }`,
  },
  // The app has one Vue (Vite dedupes it); node_modules holds several copies.
  alias: { vue: new URL('../../node_modules/vue/dist/vue.runtime.esm-bundler.js', import.meta.url).pathname },
  bundle: true, write: false, format: 'iife', logLevel: 'error',
  define: { 'process.env.NODE_ENV': '"production"', __VUE_OPTIONS_API__: 'true', __VUE_PROD_DEVTOOLS__: 'false', __VUE_PROD_HYDRATION_MISMATCH_DETAILS__: 'false' },
  // Diagrams, editors and math load on demand; this test shows none.
  plugins: [{ name: 'on-demand', setup: b => b.onResolve({ filter: /.*/ }, a => a.kind === 'dynamic-import' ? { path: a.path, external: true } : null) }],
})

const RUN = 'window.ran++'
const ACTIVE = `Inline <img src=x onerror="${RUN}"> and <video src=x onerror="${RUN}"></video> and <input autofocus onfocus="${RUN}"> text.

<img src=x onerror="${RUN}">

<details open ontoggle="${RUN}"><summary>More</summary>Body</details>

<div onclick="${RUN}" id="hit">Block</div>

<iframe srcdoc="<script>parent.ran++</script>"></iframe>

<svg onload="${RUN}"><image href=x onerror="${RUN}"/></svg>

<form action="https://example.test/"><input name="q"><button>Go</button></form>

::: panel {"onclick":"${RUN}","style":"position:fixed"}
Container
:::

- item <img src=x onerror="${RUN}">

| a | b |
|---|---|
| 1 | <img src=x onerror="${RUN}"> |

<a href="javascript:${RUN}">raw link</a> and [link](javascript:${RUN})

<div class="fixed inset-0" style="position:fixed;inset:0;z-index:9999;color:red;background-image:url(https://example.test/x)">Cover</div>

End.
`

const browser = await chromium.launch({ headless: true, executablePath: CHROME_PATH })
try {
  const page = await browser.newPage()
  await page.route('**/*', r => r.request().url() === 'http://chat.test/' ? r.fulfill({ contentType: 'text/html', body: '<!doctype html><body></body>' }) : r.abort())
  await page.goto('http://chat.test/')
  await page.addScriptTag({ content: bundle.outputFiles[0].text })

  const inspect = () => page.evaluate(async () => {
    const app = document.querySelector('#app')
    for (const el of app.querySelectorAll('div, a, span')) if (!el.children.length) el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }))
    await new Promise(r => setTimeout(r, 300))
    const all = [...app.querySelectorAll('*')]
    return {
      ran: window.ran,
      handlers: all.filter(e => [...e.attributes].some(a => /^on/i.test(a.name))).map(e => e.outerHTML),
      controls: app.querySelectorAll('iframe, form, input, button, video, svg').length,
      scriptLinks: all.filter(e => /^\s*javascript:/i.test(e.getAttribute('href') || '')).length,
      covering: all.filter(e => getComputedStyle(e).position === 'fixed' || /fixed/.test(e.getAttribute('class') || '')).length,
      text: app.innerText,
    }
  })
  const assertInert = (seen, when) => {
    assert.equal(seen.ran, 0, `${when}: no code in the answer runs`)
    assert.deepEqual(seen.handlers, [], `${when}: no event handlers reach the page`)
    assert.equal(seen.controls, 0, `${when}: no frames or form controls`)
    assert.equal(seen.scriptLinks, 0, `${when}: no script links`)
    assert.equal(seen.covering, 0, `${when}: nothing covers the page`)
    for (const kept of ['Body', 'Block', 'Container', 'Cover', 'raw link', 'End.']) assert.ok(seen.text.includes(kept), `${when}: keeps the text "${kept}"`)
  }

  await page.evaluate(md => window.show(md), ACTIVE)
  assertInert(await inspect(), 'finished answer')

  await page.evaluate(async (md) => {
    window.show('', false)
    for (let i = 0; i <= md.length; i += 7) { window.state.content = md.slice(0, i); await new Promise(r => requestAnimationFrame(r)) }
    window.state.content = md
    window.state.final = true
  }, ACTIVE)
  assertInert(await inspect(), 'streamed answer')

  await page.evaluate(() => window.show(`<b>12%</b> H<sub>2</sub>O <kbd>Ctrl</kbd> one<br>two <span style="color: rgb(1, 2, 3)">late</span> <a href="https://example.test/a">site</a> [mail](mailto:a@example.test) [page](/reports)

<details><summary>How</summary>Grouped by quarter.</details>

<table><tbody><tr><td colspan="2">North</td></tr></tbody></table>

\`<b>code</b>\`
`))
  const kept = await page.evaluate(() => {
    const app = document.querySelector('#app')
    const link = app.querySelector('a[href="https://example.test/a"]')
    return {
      tags: ['b', 'sub', 'kbd', 'br', 'details > summary', 'td[colspan="2"]', 'a[href="mailto:a@example.test"]', 'a[href="/reports"]'].filter(s => !app.querySelector(s)),
      color: getComputedStyle([...app.querySelectorAll('span')].find(e => e.style.color)).color,
      link: [link.target, link.rel],
      code: app.innerText.includes('<b>code</b>'),
    }
  })
  assert.deepEqual(kept, { tags: [], color: 'rgb(1, 2, 3)', link: ['_blank', 'noopener noreferrer'], code: true })

  // A cited figure (useCitations) is a tag of the app's own, and still draws its component.
  await page.evaluate(() => window.show('Before\n\n<bow-figure source="s1" number="1"></bow-figure>\n\n<details><summary>More</summary><bow-figure source="s2" number="2"></bow-figure></details>'))
  assert.equal(await page.locator('[data-figure]').count(), 2)
  console.log('PASS: HTML in a chat answer keeps its formatting and stays inert')
} finally {
  await browser.close()
}
