// Verify copy buttons on a plain-http, non-localhost origin (how self-hosted
// enterprise installs are usually served). There navigator.clipboard is
// undefined, so a copy has to go through the execCommand fallback.
//
//   cd frontend
//   node ../tools/agent/clipboard_http_flow.mjs <report_id> <out_dir> <label>
//
// Opens the app on a plain-http LAN origin (BOW_HTTP_ORIGIN; not a secure
// context), clicks the "Copy" button under a user prompt and the share
// modal's "Copy link", and after each click reads the real clipboard back from
// a secure localhost page. Prints one JSON line with the results.
import { createRequire } from 'node:module'
import { mkdirSync } from 'node:fs'
const require = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium } = require('@playwright/test')

const [reportId, outDir, label] = process.argv.slice(2)
mkdirSync(outDir, { recursive: true })
// Any plain-http, non-localhost origin is not a secure context, like an
// internal hostname. Point this at a LAN IP or reverse proxy in front of :3000.
const origin = process.env.BOW_HTTP_ORIGIN || 'http://192.0.2.2:3001'
const email = process.env.BOW_EMAIL || 'admin@example.com'
const password = process.env.BOW_PASSWORD || 'Password123!'

const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' })
const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, deviceScaleFactor: 2 })
await context.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: 'http://localhost:3000' })
// A secure page that reads/writes the shared browser clipboard.
const probe = await context.newPage()
await probe.goto('http://localhost:3000/users/sign-in', { waitUntil: 'domcontentloaded' })
// The clipboard API needs a focused document, and a background tab does not
// render: bring whichever page is in use to the front.
const onProbe = async (fn) => { await probe.bringToFront(); try { return await fn() } finally { await page.bringToFront() } }
const setClip = (t) => onProbe(() => probe.evaluate((t) => navigator.clipboard.writeText(t), t))
const getClip = () => onProbe(() => probe.evaluate(() => navigator.clipboard.readText()))
const page = await context.newPage()
const errors = []
page.on('pageerror', (e) => errors.push(String(e.message)))
page.on('console', (m) => { if (m.type() === 'error' && /clipboard|writeText/i.test(m.text())) errors.push(m.text()) })

await page.goto(`${origin}/users/sign-in`, { waitUntil: 'load' })
// A dev server compiles on first hit, so give the form time to appear.
await page.waitForSelector('#email', { timeout: 120000 })
await page.fill('#email', email)
await page.fill('#password', password)
await Promise.all([page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 30000 }), page.click('button[type=submit]')])
// A fresh org lands on the onboarding wizard, which gates app pages.
await page.waitForTimeout(1500)
if (page.url().includes('/onboarding')) {
  await page.getByText('Skip onboarding', { exact: false }).click({ timeout: 60000 }).catch(() => {})
  await page.waitForTimeout(1500)
}
const secure = await page.evaluate(() => ({ isSecureContext: window.isSecureContext, hasClipboardApi: !!navigator.clipboard }))

await page.goto(`${origin}/sessions/${reportId}`, { waitUntil: 'load' })
await page.waitForSelector('.group\\/usermsg', { timeout: 120000 }).catch(async (e) => { await page.screenshot({ path: `${outDir}/fail-${label}.png` }); console.log('URL', page.url()); throw e })
await page.waitForTimeout(1500)
const short = (t) => (t.length > 70 ? `${t.slice(0, 70)}… (${t.length} chars)` : t)
const result = { label, origin, ...secure }

// 1. Copy prompt
await setClip('SENTINEL')
const msg = page.locator('.group\\/usermsg').first()
await msg.scrollIntoViewIfNeeded()
await msg.hover()
const copyBtn = msg.getByRole('button', { name: /^Copy$/ })
await copyBtn.click()
await page.waitForTimeout(400)
await msg.hover()
await msg.screenshot({ path: `${outDir}/copy-prompt-${label}.png` })
result.copyPrompt = { buttonText: (await msg.getByRole('button', { name: /Cop(y|ied)/ }).first().innerText()).trim(), clipboard: short(await getClip()) }

// 2. Share modal "Copy link"
await setClip('SENTINEL')
const share = page.locator('[data-testid="share-open"]').first()
if (await share.count()) {
  await share.click()
  await page.waitForTimeout(800)
  const copyLink = page.locator('[data-testid="share-copy-link"]')
  if (await copyLink.count()) {
    await copyLink.click()
    await page.waitForTimeout(300)
    await page.locator('[data-testid="share-modal"]').screenshot({ path: `${outDir}/share-copy-link-${label}.png` })
    result.shareCopyLink = { buttonText: (await copyLink.innerText()).trim(), clipboard: short(await getClip()) }
  } else {
    result.shareCopyLink = 'no copy-link button (report not shared yet)'
  }
}
result.errors = errors
console.log(JSON.stringify(result))
await browser.close()
