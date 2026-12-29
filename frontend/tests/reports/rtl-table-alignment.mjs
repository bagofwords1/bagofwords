// Cell alignment in chat markdown tables: a Hebrew table reads from the right
// edge (headers, names, numbers and signed numbers alike), an English one from
// the left, and explicit `:-:` / `---:` columns keep their side. Checked on the
// report page, in the expanded dialog and on the shared-link page, by where the
// browser actually paints the text.
//
//   tools/agent/boot_stack.sh --dev && (cd backend && uv run python ../tools/agent/seed_org.py)
//   cd frontend && node tests/reports/rtl-table-alignment.mjs after
//
// `before` only captures screenshots and prints the mismatches; `after` fails on them.
import { chromium } from '@playwright/test'
import { mkdirSync } from 'node:fs'
import assert from 'node:assert/strict'

const phase = process.argv[2] || 'after'
const base = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:3000'
const api = process.env.BOW_BASE_URL || 'http://localhost:8000'
const out = process.env.SHOT_DIR || '../media/pr/rtl-table-alignment'
const email = process.env.BOW_TEST_EMAIL || 'admin@example.com'
const password = process.env.BOW_TEST_PASSWORD || 'Password123!'
const executablePath = process.env.CHROMIUM_PATH || undefined
mkdirSync(out, { recursive: true })

const login = await fetch(`${api}/api/auth/jwt/login`, { method: 'POST', body: new URLSearchParams({ username: email, password }) })
assert(login.ok, 'login')
const { access_token } = await login.json()
const auth = { Authorization: `Bearer ${access_token}` }
const orgs = await (await fetch(`${api}/api/organizations`, { headers: auth })).json()
// A fresh org opens on the onboarding wizard instead of the report.
const skipped = await fetch(`${api}/api/organization/onboarding`, {
  method: 'PUT',
  headers: { ...auth, 'X-Organization-Id': orgs[0].id, 'Content-Type': 'application/json' },
  body: JSON.stringify({ dismissed: true }),
})
assert(skipped.ok, 'skip onboarding')
const created = await fetch(`${api}/api/reports`, {
  method: 'POST',
  headers: { ...auth, 'X-Organization-Id': orgs[0].id, 'Content-Type': 'application/json' },
  body: JSON.stringify({ title: 'Sales by product', data_sources: [] }),
})
assert(created.ok, 'create report')
const report = await created.json()

// Columns: name, number, signed number (no alignment), `:-:`, `---:`.
const SEPARATOR = '|---|---|---|:-:|---:|'
const HE_TABLE = [
  '| מוצר | יחידות שנמכרו | שינוי חודשי | סטטוס | הכנסות (אלפי ₪) |', SEPARATOR,
  '| מחברת | 1,240 | +12% | פעיל | 18.6 |',
  '| עט כדורי | 3,905 | -4.5% | פעיל | 7.8 |',
  '| תיק גב | 310 | +0.7% | אזל | 46.5 |',
].join('\n')
const EN_TABLE = [
  '| Product | Units sold | Monthly change | Status | Revenue (thousands) |', SEPARATOR,
  '| Notebook | 1,240 | +12% | Active | 18.6 |',
  '| Ballpoint pen | 3,905 | -4.5% | Active | 7.8 |',
  '| Backpack | 310 | +0.7% | Sold out | 46.5 |',
].join('\n')
const WANT = {
  he: ['right', 'right', 'right', 'center', 'right'],
  en: ['left', 'left', 'left', 'center', 'right'],
}

const reply = (id, locale, intro, table) => ({
  id, role: 'system', status: 'success', model: { name: 'BoW' }, prompt: { response_locale: locale },
  completion_blocks: [{ id: `${id}-text`, block_index: 0, status: 'completed', content: `${intro}\n\n${table}` }],
})
const transcript = [
  { id: 'q-he', role: 'user', status: 'success', prompt: { content: 'תראה לי מכירות לפי מוצר בחודש האחרון' } },
  reply('a-he', 'he', 'אלה המכירות לפי מוצר בחודש האחרון, כולל השינוי לעומת החודש הקודם:', HE_TABLE),
  { id: 'q-en', role: 'user', status: 'success', prompt: { content: 'Show me sales by product for last month' } },
  reply('a-en', 'en', 'Here are the sales by product for last month, with the change from the month before:', EN_TABLE),
]

// Per column, the side(s) of the cell's content box its text is painted on.
// The scroll box is squeezed by nothing here, so every column has free space
// except where the text fills it; those cells are skipped.
const paintedSides = (table) => {
  const columns = []
  for (const row of table.querySelectorAll('tr')) {
    ;[...row.children].forEach((cell, i) => {
      const range = document.createRange()
      range.selectNodeContents(cell)
      const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT)
      let left = Infinity, right = -Infinity, node
      while ((node = walker.nextNode())) {
        if (!node.textContent.trim()) continue
        range.selectNodeContents(node)
        for (const r of range.getClientRects()) { left = Math.min(left, r.left); right = Math.max(right, r.right) }
      }
      const style = getComputedStyle(cell), box = cell.getBoundingClientRect()
      const gapLeft = left - box.left - parseFloat(style.paddingLeft)
      const gapRight = box.right - parseFloat(style.paddingRight) - right
      columns[i] ||= new Set()
      if (gapLeft + gapRight < 6) return
      columns[i].add(Math.abs(gapLeft - gapRight) < 3 ? 'center' : gapLeft < gapRight ? 'left' : 'right')
    })
  }
  return { dir: getComputedStyle(table).direction, columns: columns.map((s) => [...s].join('+')) }
}

const browser = await chromium.launch({ executablePath })
const failures = []
async function check(where, lang, table) {
  const got = await table.evaluate(paintedSides)
  const wantDir = lang === 'he' ? 'rtl' : 'ltr'
  if (got.dir !== wantDir) failures.push(`${where}: table is ${got.dir}, want ${wantDir}`)
  if (got.columns.join() !== WANT[lang].join()) failures.push(`${where}: ${got.columns} want ${WANT[lang]}`)
}
async function run(locale) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 })
  await context.addInitScript((l) => localStorage.setItem('bow.locale', l), locale)
  const page = await context.newPage()
  await page.goto(`${base}/users/sign-in`, { waitUntil: 'networkidle', timeout: 45000 })
  await page.locator('#email').fill(email)
  await page.locator('#password').fill(password)
  await page.locator('button[type=submit]').click()
  await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 45000 })
  await page.goto(`${base}/sessions/${report.id}`, { waitUntil: 'domcontentloaded', timeout: 45000 })
  await page.locator('.mention-input-field').first().waitFor({ timeout: 45000 })
  await page.waitForFunction(() => {
    for (const el of document.querySelectorAll('*')) {
      let c = el.__vueParentComponent
      while (c) {
        if (c.setupState?.messages && c.setupState?.handleStreamingEvent) { window.rtlReport = c.setupState; return true }
        c = c.parent
      }
    }
    return false
  })
  await page.evaluate((messages) => {
    const s = window.rtlReport
    s.stopWatchStream?.(); s.stopPollingInProgressCompletion?.(); s.isStreaming = false; s.isSplitScreen = false
    s.messages = messages
  }, transcript)
  const hidePill = '[data-testid="jump-to-latest"]{display:none!important}'
  await page.addStyleTag({ content: hidePill })
  for (const lang of ['he', 'en']) {
    const message = page.locator(`[data-message-id="a-${lang}"]`)
    await message.locator('tbody tr').nth(2).waitFor()
    await message.scrollIntoViewIfNeeded()
    await page.waitForTimeout(400)
    await message.screenshot({ path: `${out}/${phase}-ui-${locale}-table-${lang}.png` })
    await check(`${locale} UI, report, ${lang} table`, lang, message.locator('table'))
    await message.locator('.chat-table-tools button').nth(1).click()
    const dialog = page.getByRole('dialog')
    await dialog.locator('tbody tr').nth(2).waitFor()
    await page.waitForTimeout(500)
    await dialog.locator('.chat-table-view').screenshot({ path: `${out}/${phase}-ui-${locale}-expanded-${lang}.png` })
    await check(`${locale} UI, expanded, ${lang} table`, lang, dialog.locator('table'))
    await page.keyboard.press('Escape')
    await dialog.waitFor({ state: 'hidden' })
  }
  await page.route('**/api/c/rtl-fixture*', (route) => route.fulfill({
    contentType: 'application/json',
    body: JSON.stringify({ title: 'Sales by product', user_name: 'Agent Admin', created_at: new Date().toISOString(), has_more: false, completions: transcript }),
  }))
  await page.goto(`${base}/c/rtl-fixture`, { waitUntil: 'domcontentloaded', timeout: 45000 })
  const shared = page.locator('ul > li .markdown-wrapper table')
  await shared.nth(1).locator('tbody tr').nth(2).waitFor({ timeout: 45000 })
  await page.waitForTimeout(400)
  await check(`${locale} UI, shared link, he table`, 'he', shared.nth(0))
  await check(`${locale} UI, shared link, en table`, 'en', shared.nth(1))
  await context.close()
}
try {
  await Promise.all(['en', 'he'].map(run))
} finally {
  await browser.close()
}
if (failures.length) {
  console.error(failures.sort().join('\n'))
  if (phase === 'after') process.exit(1)
}
console.log(`rtl-table-alignment (${phase}): ${failures.length} mismatches → ${out}`)
