// A PDF shown in an answer opens with the page fitted to the frame's width, on
// a phone as on a desktop, and can be zoomed with the buttons. Runs the real
// report page against a seeded stack (dev server) with a generated PDF and an
// injected transcript.
//
//   tools/agent/boot_stack.sh --dev && (cd backend && uv run python ../tools/agent/seed_org.py)
//   cd frontend && node tests/reports/pdf-preview-fit.mjs
//
// BROWSER=webkit runs it in Safari's engine. CHROME_CHANNEL=chrome uses the
// installed Chrome. SHOT_DIR=<dir outside the repo> writes screenshots.
import { chromium, webkit } from '@playwright/test'
import { mkdirSync } from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const base = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:3000'
const api = process.env.BOW_BASE_URL || 'http://localhost:8000'
const out = process.env.SHOT_DIR
const email = process.env.BOW_TEST_EMAIL || 'admin@example.com'
const password = process.env.BOW_TEST_PASSWORD || 'Password123!'
const engine = process.env.BROWSER === 'webkit' ? 'webkit' : 'chromium'
const channel = process.env.CHROME_CHANNEL ? { channel: process.env.CHROME_CHANNEL } : {}
if (out) mkdirSync(out, { recursive: true })

const login = await fetch(`${api}/api/auth/jwt/login`, { method: 'POST', body: new URLSearchParams({ username: email, password }) })
assert(login.ok, 'login')
const { access_token } = await login.json()
const orgs = await (await fetch(`${api}/api/organizations`, { headers: { Authorization: `Bearer ${access_token}` } })).json()
const auth = { Authorization: `Bearer ${access_token}`, 'X-Organization-Id': orgs[0].id }
const created = await fetch(`${api}/api/reports`, {
  method: 'POST',
  headers: { ...auth, 'Content-Type': 'application/json' },
  body: JSON.stringify({ title: 'Product brochure', data_sources: [] }),
})
assert(created.ok, 'create report')
const report = await created.json()

// A wide Hebrew brochure: at its natural size it is far wider than a phone.
const chrome = await chromium.launch(channel)
const COLUMNS = ['מחיר חודשי', 'דגם', 'לוח מקשים', 'ניתוק', 'תיאור המערכת']
const sheet = (n) => `<section><header>ACME · עמוד ${n}</header><table><tr>${COLUMNS.map(c => `<th>${c}</th>`).join('')}</tr>${
  Array.from({ length: 9 }, (_, i) => `<tr><td>${20 + i}.50 ₪</td><td>דגם ${i + 1}</td><td>ללא</td><td>יש</td><td>מערכת לדוגמה עם תיאור ארוך מספיק</td></tr>`).join('')}</table></section>`
const maker = await chrome.newPage()
await maker.setContent(`<html dir="rtl"><style>
  @page { size: 297mm 420mm; margin: 0 } body { margin: 0; font: 26px Arial }
  section { height: 419mm; break-after: page; border-inline: 6px solid #c00; box-sizing: border-box }
  header { background: #1f2f55; color: #fff; padding: 60px; font-size: 48px }
  table { width: 100%; border-collapse: collapse } td, th { border: 1px solid #555; padding: 22px }
</style>${[1, 2, 3].map(sheet).join('')}</html>`)
const pdf = await maker.pdf({ preferCSSPageSize: true, printBackground: true })
await maker.close()

async function upload(bytes, name) {
  const form = new FormData()
  form.append('file', new Blob([bytes], { type: 'application/pdf' }), name)
  const response = await fetch(`${api}/api/files`, { method: 'POST', headers: auth, body: form })
  assert(response.ok, `upload ${name}`)
  return (await response.json()).id
}
const fileId = await upload(pdf, 'brochure.pdf')
const brokenId = await upload(new TextEncoder().encode('%PDF-1.4\nnot really a document'), 'broken.pdf')

async function openReport(page, locale) {
  await page.addInitScript(l => { try { localStorage.setItem('bow.locale', l) } catch {} }, locale)
  await page.goto(`${base}/users/sign-in`, { timeout: 180000 })
  await page.locator('#email').fill(email)
  await page.locator('#password').fill(password)
  await page.locator('button[type="submit"]').click()
  await page.waitForURL(url => !url.pathname.includes('sign-in'), { timeout: 90000 })
  await page.waitForTimeout(1500)
  if (page.url().includes('/onboarding')) {
    await page.locator('button', { hasText: /skip|דלג/i }).first().click()
    await page.waitForURL(url => !url.pathname.includes('/onboarding'), { timeout: 30000 })
  }
  await page.goto(`${base}/reports/${report.id}`, { timeout: 180000 })
  await openTranscript(page)
}

// The page's own state, so a transcript can be put in without a model.
async function openTranscript(page) {
  await page.locator('.mention-input-field').first().waitFor({ timeout: 90000 })
  await page.waitForFunction(() => {
    for (const el of document.querySelectorAll('*')) {
      let c = el.__vueParentComponent
      while (c) {
        if (c.setupState?.forceScrollToBottom && c.setupState?.messages) { window.__report = c.setupState; return true }
        c = c.parent
      }
    }
    return false
  })
}

const show = (page, id, targetPage, pagesTotal) => page.evaluate(({ id, targetPage, pagesTotal }) => {
  const s = window.__report
  s.stopWatchStream(); s.stopPollingInProgressCompletion()
  s.messages = [
    { id: `q-${id}-${targetPage}`, role: 'user', status: 'success', prompt: { content: 'תראה לי את העלון' } },
    { id: `a-${id}-${targetPage}`, role: 'system', status: 'success', prompt: { response_locale: 'he' }, completion_blocks: [
      { id: 'b-tool', block_index: 0, status: 'completed', content: '', tool_execution: {
        id: 'x', tool_name: 'read_file', status: 'success', arguments_json: { file_id: id, show_in_answer: true },
        result_json: { success: true, file_id: id, file_name: 'brochure.pdf', preview: { kind: 'pdf', file_id: id, target_page: targetPage, pages_total: pagesTotal } } } },
      { id: 'b-text', block_index: 1, status: 'completed', content: 'הנה העלון:' },
    ] },
  ]
}, { id, targetPage, pagesTotal })

const geometry = (viewer) => viewer.evaluate((el) => {
  const scroll = el.querySelector('[data-testid="pdf-viewer-scroll"]')
  const pages = [...el.querySelectorAll('.pdf-page')]
  const canvas = el.querySelector('canvas')
  let ink = 0
  if (canvas) {
    const d = canvas.getContext('2d').getImageData(0, 0, canvas.width, Math.min(canvas.height, 200)).data
    for (let i = 0; i < d.length; i += 400) if (d[i] < 200) ink++
  }
  return {
    frame: el.clientHeight, view: scroll.clientWidth, content: scroll.scrollWidth,
    page: Math.round(pages[0].getBoundingClientRect().width), pageHeight: Math.round(pages[0].getBoundingClientRect().height),
    pages: pages.length, drawn: el.querySelectorAll('canvas').length, canvasWidth: canvas?.width || 0,
    ink, top: scroll.scrollTop, left: scroll.scrollLeft, text: el.querySelector('.pdf-text')?.textContent || '',
  }
})

async function check(browser, name, locale, options) {
  const context = await browser.newContext(options)
  const page = await context.newPage()
  const shot = (step) => out && page.screenshot({ path: path.join(out, `${engine}-${name}-${step}.png`) })
  try {
    await openReport(page, locale)
    await show(page, fileId, 1, 3)
    const viewer = page.getByTestId('pdf-viewer')
    await viewer.locator('.pdf-text span').first().waitFor({ state: 'attached', timeout: 30000 })
    await viewer.scrollIntoViewIfNeeded()
    const fit = await geometry(viewer)
    console.log(name, 'fit', JSON.stringify({ ...fit, text: fit.text.length }))
    await shot('fit')
    assert.equal(fit.pages, 3, `${name}: every page has its place`)
    assert(fit.content <= fit.view && Math.abs(fit.page - fit.view) <= 1, `${name}: the page is exactly as wide as the frame`)
    assert(fit.ink > 0, `${name}: the page is actually drawn`)
    assert(fit.text.includes('דגם'), `${name}: the page's text can be selected`)
    if (options.isMobile || options.hasTouch) assert(fit.frame >= fit.pageHeight, `${name}: the whole first page is visible on a phone`)

    const press = (id, times = 1) => page.getByTestId(id).click({ clickCount: 1 }).then(() => (times > 1 ? press(id, times - 1) : undefined))
    await press('pdf-zoom-in', 3)
    await page.waitForTimeout(900)
    const inside = await geometry(viewer)
    console.log(name, 'in ', JSON.stringify({ ...inside, text: inside.text.length }))
    await shot('zoom-in')
    assert(Math.abs(inside.page - fit.page * 2) <= 2, `${name}: three steps in is 200%`)
    assert(inside.canvasWidth > fit.canvasWidth, `${name}: redrawn sharp, not stretched`)
    assert(inside.left > 0 && inside.content > inside.view, `${name}: zooms around the middle and scrolls`)
    assert.equal(inside.frame, fit.frame, `${name}: zooming does not resize the frame`)

    await press('pdf-zoom-reset')
    await press('pdf-zoom-out')
    await page.waitForTimeout(600)
    const outside = await geometry(viewer)
    assert(Math.abs(outside.page - fit.page * 0.75) <= 2, `${name}: one step out is 75%`)

    // Opened in full: ours again on a touch screen; on a desktop the browser's
    // viewer, which has search and print.
    await viewer.locator('xpath=..').getByRole('button', { name: /side panel|בפאנל הצדדי/ }).click()
    if (options.hasTouch) {
      const full = page.getByTestId('mobile-file-view').getByTestId('pdf-viewer')
      await full.locator('canvas').first().waitFor({ state: 'attached', timeout: 30000 })
      const g = await geometry(full)
      await shot('full')
      assert(g.content <= g.view && Math.abs(g.page - g.view) <= 1, `${name}: the full view fits the width too`)
    } else {
      await page.locator('iframe[src*="/embed"]').first().waitFor({ state: 'attached', timeout: 30000 })
    }
    await page.reload()
    await openTranscript(page)

    await show(page, fileId, 3, 3)
    await page.waitForFunction(() => {
      const el = document.querySelector('[data-testid="pdf-viewer-scroll"]')
      return el && el.scrollTop > 0 && el.querySelector('.pdf-page[data-index="2"] canvas')
    }, null, { timeout: 30000 })
    const third = await viewer.evaluate((el) => el.querySelector('.pdf-page[data-index="2"]').getBoundingClientRect().top - el.getBoundingClientRect().top)
    assert(Math.abs(third) < 4 || options.viewport.width < 768, `${name}: opens at the cited page (off by ${third}px)`)

    // A file pdf.js cannot open still gets the browser's own viewer.
    await show(page, brokenId, 1, 1)
    await page.locator('iframe[src*="/embed"]').first().waitFor({ state: 'attached', timeout: 30000 })
    assert.equal(await viewer.count(), 0, `${name}: falls back for a damaged file`)
    console.log(name, 'ok')
  } finally {
    await context.close()
  }
}

const browser = engine === 'webkit' ? await webkit.launch() : chrome
try {
  const results = await Promise.allSettled([
    check(browser, 'phone', 'he', { viewport: { width: 390, height: 760 }, deviceScaleFactor: 3, hasTouch: true, isMobile: true }),
    check(browser, 'desktop', 'en', { viewport: { width: 1280, height: 800 } }),
  ])
  for (const r of results) if (r.status === 'rejected') { console.error(r.reason); process.exitCode = 1 }
} finally {
  await browser.close()
  await chrome.close()
}
