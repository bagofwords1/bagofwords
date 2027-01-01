// A new conversation has the side panel a started one has: Summary, Dashboard and
// Agent, with "No dashboard here yet". Picking an existing dashboard makes the
// conversation, brings the dashboard into it and keeps the typed text.
//
//   tools/agent/boot_stack.sh --dev
//   (cd backend && uv run python ../tools/agent/seed_org.py --invite dana@example.com)
//   cd frontend && node tests/reports/draft-side-panel.mjs
//
// CHROME_CHANNEL=chrome uses the installed Chrome. SHOT_DIR=<dir outside the repo> writes screenshots.
import { chromium } from '@playwright/test'
import { mkdirSync } from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const base = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:3000'
const api = process.env.BOW_BASE_URL || 'http://localhost:8000'
const out = process.env.SHOT_DIR
const password = process.env.BOW_TEST_PASSWORD || 'Password123!'
if (out) mkdirSync(out, { recursive: true })

async function signIn(username) {
  const r = await fetch(`${api}/api/auth/jwt/login`, { method: 'POST', body: new URLSearchParams({ username, password }) })
  assert(r.ok, `login ${username}`)
  const token = (await r.json()).access_token
  const [org] = await (await fetch(`${api}/api/organizations`, { headers: { Authorization: `Bearer ${token}` } })).json()
  const call = async (method, url, body) => {
    const res = await fetch(`${api}/api${url}`, {
      method, body: body && JSON.stringify(body),
      headers: { Authorization: `Bearer ${token}`, 'X-Organization-Id': org.id, 'Content-Type': 'application/json' },
    })
    assert(res.ok, `${method} ${url}: ${res.status} ${res.ok ? '' : await res.text()}`)
    return res.json()
  }
  return { token, call, me: await call('GET', '/users/whoami') }
}
const admin = await signIn(process.env.BOW_TEST_EMAIL || 'admin@example.com')
const dana = await signIn('dana@example.com')
await admin.call('PUT', '/organization/onboarding', { completed: true, dismissed: true })

const run = Date.now().toString(36)
async function dashboard(owner, title) {
  const report = await owner.call('POST', '/reports', { title, data_sources: [] })
  const a = await owner.call('POST', '/artifacts', {
    report_id: report.id, title, mode: 'page',
    content: { code: `<script type="text/babel">function App(){return <h1 style={{padding:32}}>${title}</h1>}\nReactDOM.createRoot(document.getElementById('root')).render(<App />)</script>`, visualization_ids: [] },
  })
  return { id: a.artifact_id || a.id, title, report: report.id }
}
const mine = await dashboard(admin, `Sales overview ${run}`)
const hebrew = await dashboard(admin, `מכירות לפי אזור ${run}`)
const sharedEdit = await dashboard(dana, `Inventory ${run}`)
const notShared = await dashboard(dana, `Payroll ${run}`)
await dana.call('PUT', `/artifacts/${sharedEdit.id}/sharing`, { visibility: 'none', editor_user_ids: [admin.me.id] })

const browser = await chromium.launch(process.env.CHROME_CHANNEL ? { channel: process.env.CHROME_CHANNEL } : {})
// Signed in once; every check starts from that session.
const signInContext = await browser.newContext()
const form = await signInContext.newPage()
await form.goto(`${base}/users/sign-in`, { timeout: 120000 })
await form.locator('#email').fill(process.env.BOW_TEST_EMAIL || 'admin@example.com')
await form.locator('#password').fill(password)
await form.locator('button[type="submit"]').click()
await form.waitForURL(url => !url.pathname.includes('sign-in'), { timeout: 40000 })
const session = await signInContext.storageState()
await signInContext.close()

async function open(locale, options = {}) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 860 }, storageState: session, ...options })
  await context.addInitScript((l) => { localStorage.setItem('bow.locale', l) }, locale)
  const page = await context.newPage()
  await page.goto(`${base}/reports/new`, { timeout: 120000 })
  await page.getByTestId('composer-surface').waitFor({ timeout: 90000 })
  return page
}
const toggle = (page) => page.locator('header button:has(.i-heroicons\\:view-columns), header button:has([class*="view-columns"])').first()
const shot = (page, name) => out && page.screenshot({ path: path.join(out, `${name}.png`) })

// The words and boxes of the panel, to hold a draft's against a started conversation's.
const layout = (page) => page.evaluate(() => {
  const start = document.querySelector('[data-testid="dashboard-start"]')
  const box = (el) => { const r = el.getBoundingClientRect(); return [r.x, r.y, r.width, r.height].map(Math.round) }
  return {
    tabs: [...document.querySelectorAll('[data-testid^="panel-tab-"]')].map(e => [e.innerText.trim(), ...box(e)]),
    start: box(start), cards: [...start.querySelectorAll('.grid > div')].map(box),
    headings: [start.querySelector('h3').innerText, start.querySelector('[data-testid="dashboard-start-existing"]').firstElementChild.innerText],
  }
})

async function desktop(locale) {
  const page = await open(locale)
  assert.equal(await page.getByTestId('dashboard-start').count(), 0, 'closed until asked for, as in a started conversation')
  await shot(page, `${locale}-closed`)
  await page.getByTestId('composer-surface').locator('.mention-input-field').first().click()
  await page.keyboard.type('Add a monthly trend')
  await toggle(page).click()
  const items = page.getByTestId('dashboard-start-item')
  await items.filter({ hasText: mine.title }).waitFor({ timeout: 15000 })
  for (const d of [mine, hebrew, sharedEdit]) assert.equal(await items.filter({ hasText: d.title }).count(), 1, `lists ${d.title}`)
  assert.equal(await items.filter({ hasText: notShared.title }).count(), 0, 'not a dashboard they have no access to')
  await page.waitForTimeout(500)
  const draft = await layout(page)
  await shot(page, `${locale}-draft`)

  // The same panel in a conversation that exists.
  const started = await admin.call('POST', '/reports', { title: 'Hello', data_sources: [] })
  const other = await page.context().newPage()
  await other.goto(`${base}/reports/${started.id}`, { timeout: 120000 })
  await toggle(other).click({ timeout: 60000 })
  await other.getByTestId('dashboard-start-item').first().waitFor({ timeout: 30000 })
  await other.waitForTimeout(500)
  await shot(other, `${locale}-started`)
  assert.deepEqual(draft, await layout(other), 'the draft panel is laid out as in a started conversation')
  await other.close()

  await page.getByTestId('panel-tab-summary').click()
  await shot(page, `${locale}-summary`)
  await page.getByTestId('panel-tab-agent').click()
  await page.waitForTimeout(500)
  await shot(page, `${locale}-agent`)
  await page.getByTestId('panel-tab-artifact').click()

  const pick = locale === 'he' ? sharedEdit : mine
  await page.getByTestId('dashboard-start-search').fill(pick.title)
  await items.filter({ hasText: pick.title }).click()
  await page.waitForURL(/\/reports\/[0-9a-f-]{36}\?.*dashboard=/, { timeout: 60000 })
  assert(!page.url().includes(pick.report), 'brought into this new conversation')
  await page.getByText('Add a monthly trend').first().waitFor({ timeout: 60000 })
  await page.frameLocator('iframe').first().getByRole('heading', { name: pick.title }).waitFor({ timeout: 30000 })
  await shot(page, `${locale}-opened`)
  await page.context().close()
  console.log(`ok ${locale}`)
}
async function phone() {
  const page = await open('en', { viewport: { width: 390, height: 800 } })
  assert.equal(await page.getByTestId('dashboard-start').count(), 0)
  assert(!(await toggle(page).isVisible()), 'no side panel button on a phone')
  await page.context().close()
  console.log('ok phone')
}
const results = await Promise.allSettled([desktop('en').then(() => desktop('he')), phone()])
await browser.close()
for (const r of results) if (r.status === 'rejected') { console.error(r.reason); process.exitCode = 1 }
