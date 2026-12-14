// Verify copy buttons on a plain-http, non-localhost origin (how self-hosted
// enterprise installs are usually served). There navigator.clipboard is
// undefined, so a copy has to go through the execCommand fallback.
//
//   cd frontend
//   node ../tools/agent/clipboard_http_flow.mjs <report_id> <out_dir> <label>
//
// Opens http://bow.corp.local:3000 (mapped to 127.0.0.1, so not a secure
// context), clicks the "Copy" button under a user prompt and the share
// modal's "Copy link", and after each click reads the real clipboard back from
// a secure localhost page. Prints one JSON line with the results.
import { createRequire } from 'node:module'
import { mkdirSync } from 'node:fs'
const require = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium } = require('@playwright/test')

const [reportId, outDir, label] = process.argv.slice(2)
mkdirSync(outDir, { recursive: true })
const HOST = 'bow.corp.local'
const origin = `http://${HOST}:3000`
const email = process.env.BOW_EMAIL || 'admin@example.com'
const password = process.env.BOW_PASSWORD || 'Password123!'

const browser = await chromium.launch({ args: [`--host-resolver-rules=MAP ${HOST} 127.0.0.1`] })
const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, deviceScaleFactor: 2 })
await context.grantPermissions(['clipboard-read', 'clipboard-write'], { origin: 'http://localhost:3000' })
const page = await context.newPage()
const errors = []
page.on('pageerror', (e) => errors.push(String(e.message)))
page.on('console', (m) => { if (m.type() === 'error' && /clipboard|writeText/i.test(m.text())) errors.push(m.text()) })

// A secure page that reads/writes the shared browser clipboard.
const probe = await context.newPage()
await probe.goto('http://localhost:3000/users/sign-in', { waitUntil: 'domcontentloaded' })
const setClip = (t) => probe.evaluate((t) => navigator.clipboard.writeText(t), t)
const getClip = () => probe.evaluate(() => navigator.clipboard.readText())

await page.goto(`${origin}/users/sign-in`, { waitUntil: 'networkidle' })
await page.fill('#email', email)
await page.fill('#password', password)
await Promise.all([page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 30000 }), page.click('button[type=submit]')])
const secure = await page.evaluate(() => ({ isSecureContext: window.isSecureContext, hasClipboardApi: !!navigator.clipboard }))

await page.goto(`${origin}/reports/${reportId}`, { waitUntil: 'networkidle' })
await page.waitForTimeout(2500)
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
result.copyPrompt = { buttonText: (await msg.getByRole('button', { name: /Cop(y|ied)/ }).first().innerText()).trim(), clipboard: await getClip() }

// 2. Share modal "Copy link"
await setClip('SENTINEL')
const share = page.getByRole('button', { name: /^Share$/ }).first()
if (await share.count()) {
  await share.click()
  await page.waitForTimeout(800)
  const copyLink = page.locator('[data-testid="share-copy-link"]')
  if (await copyLink.count()) {
    await copyLink.click()
    await page.waitForTimeout(500)
    await page.locator('[role="dialog"]').last().screenshot({ path: `${outDir}/share-copy-link-${label}.png` })
    result.shareCopyLink = { clipboard: await getClip() }
  } else {
    result.shareCopyLink = 'no copy-link button (report not shared yet)'
  }
}
result.errors = errors
console.log(JSON.stringify(result))
await browser.close()
