// A pasted payload with no spaces (JSON from a ticketing system, a URL, a
// token) wraps inside the user's bubble instead of stretching the whole
// transcript sideways. Runs the real report page against a seeded stack (dev
// server) with an injected transcript, in en and he, at desktop and phone width.
//
//   tools/agent/boot_stack.sh --dev && (cd backend && uv run python ../tools/agent/seed_org.py)
//   cd frontend && node tests/reports/user-bubble-wrap.mjs after
//
// `before` only measures and captures (run it on the base branch); `after` also
// asserts. SHOT_DIR=<dir outside the repo> writes screenshots.
import { chromium } from '@playwright/test'
import { mkdirSync } from 'node:fs'
import path from 'node:path'
import assert from 'node:assert/strict'

const phase = process.argv[2] || 'after'
const base = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:3000'
const api = process.env.BOW_BASE_URL || 'http://localhost:8000'
const out = process.env.SHOT_DIR
const email = process.env.BOW_TEST_EMAIL || 'admin@example.com'
const password = process.env.BOW_TEST_PASSWORD || 'Password123!'
if (out) mkdirSync(out, { recursive: true })

const login = await fetch(`${api}/api/auth/jwt/login`, { method: 'POST', body: new URLSearchParams({ username: email, password }) })
assert(login.ok, 'login')
const { access_token } = await login.json()
const auth = { Authorization: `Bearer ${access_token}` }
const orgs = await (await fetch(`${api}/api/organizations`, { headers: auth })).json()
const created = await fetch(`${api}/api/reports`, {
  method: 'POST',
  headers: { ...auth, 'X-Organization-Id': orgs[0].id, 'Content-Type': 'application/json' },
  body: JSON.stringify({ title: 'Support ticket review', data_sources: [] }),
})
assert(created.ok, 'create report')
const report = await created.json()

const FIELDS = Object.fromEntries(Array.from({ length: 24 }, (_, i) => [`CustomField${i + 1}`, 'None']))
const PROMPTS = {
  en: [
    `{"TicketId":"T-1001","Description":"The order arrived damaged.\\r\\nCan it be replaced?\\r\\n",${JSON.stringify(FIELDS).slice(1)}`,
    `https://example.com/tickets?token=${'a1b2c3d4'.repeat(40)}`,
    'Show revenue by region',
  ],
  he: [
    `{"TicketId":"T-1001","Description":"ההזמנה הגיעה פגומה.\\r\\nהאם אפשר להחליף אותה?\\r\\n",${JSON.stringify(FIELDS).slice(1)}`,
    `https://example.com/tickets?token=${'a1b2c3d4'.repeat(40)}`,
    'הצג הכנסות לפי אזור',
  ],
}

async function openReport(page, locale) {
  await page.addInitScript(l => { try { localStorage.setItem('bow.locale', l) } catch {} }, locale)
  await page.goto(`${base}/users/sign-in`, { timeout: 180000 })
  await page.locator('#email').fill(email)
  await page.locator('#password').fill(password)
  await page.locator('button[type="submit"]').click()
  await page.waitForURL(url => !url.pathname.includes('sign-in'), { timeout: 90000 })
  // A freshly seeded org lands on onboarding, which guards every other page.
  await page.waitForTimeout(1500)
  if (page.url().includes('/onboarding')) {
    await page.locator('button', { hasText: /skip|דלג/i }).first().click()
    await page.waitForURL(url => !url.pathname.includes('/onboarding'), { timeout: 30000 })
  }
  await page.goto(`${base}/reports/${report.id}`, { timeout: 180000 })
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

const browser = await chromium.launch(process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {})
try {
  for (const locale of ['en', 'he']) {
    for (const [size, viewport] of [['desktop', { width: 1280, height: 800 }], ['phone', { width: 390, height: 844 }]]) {
      const name = `${locale}-${size}`
      const context = await browser.newContext({ viewport })
      const page = await context.newPage()
      await openReport(page, locale)
      await page.evaluate((prompts) => {
        const s = window.__report
        s.stopWatchStream(); s.stopPollingInProgressCompletion()
        s.messages = prompts.flatMap((content, i) => [
          { id: `wrap-user-${i}`, role: 'user', status: 'success', prompt: { content } },
          { id: `wrap-answer-${i}`, role: 'system', status: 'success', completion_blocks: [{ id: `wrap-block-${i}`, block_index: 0, status: 'completed', content: 'OK' }] },
        ])
      }, PROMPTS[locale])
      await page.waitForTimeout(800)
      const g = await page.evaluate(() => {
        const c = document.querySelector('.chat-messages')
        const t = document.querySelector('[data-testid="transcript"]').getBoundingClientRect()
        c.scrollTop = 0
        return {
          dir: document.documentElement.dir,
          sideways: c.scrollWidth - c.clientWidth,
          transcript: Math.round(t.width),
          bubbles: [...c.querySelectorAll('.user-bubble')].map((b) => {
            const r = b.getBoundingClientRect()
            return { width: Math.round(r.width), inside: r.left >= t.left - 1 && r.right <= t.right + 1, spill: b.scrollWidth - b.clientWidth, height: Math.round(r.height) }
          }),
        }
      })
      console.log(phase, name, JSON.stringify(g))
      if (out) await page.screenshot({ path: path.join(out, `${phase}-${name}.png`) })
      if (phase === 'after') {
        assert.equal(g.dir, locale === 'he' ? 'rtl' : 'ltr', `${name}: document direction`)
        assert.equal(g.bubbles.length, 3, `${name}: every prompt rendered`)
        assert(g.sideways <= 0, `${name}: transcript does not scroll sideways (got ${g.sideways}px)`)
        for (const [i, b] of g.bubbles.entries()) {
          assert(b.inside, `${name}: bubble ${i} stays in the transcript`)
          assert(b.spill <= 0, `${name}: bubble ${i} text stays in the bubble (got ${b.spill}px)`)
        }
        // A short prompt keeps hugging its text on one line.
        const short = g.bubbles[2]
        assert(short.width < g.transcript * 0.7 && short.height < 60, `${name}: short prompt is still a one-line bubble`)
      }
      await context.close()
    }
  }
} finally {
  await browser.close()
}
console.log(`${phase}: done`)
