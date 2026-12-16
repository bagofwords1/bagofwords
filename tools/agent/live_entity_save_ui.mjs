// Turn Live on for the stored query through the edit dialog, save, reopen; then the he (RTL) form.
// Loop B of docs/feedback-loops/2026-12-04-live-saved-queries.md.
// Usage: node tools/agent/<this file> <state.json from live_entity_setup.py> <outdir> [before|after]
// Cloud sandbox: BOW_CHROMIUM=/opt/pw-browsers/chromium (the project pins its own Playwright).
import { createRequire } from 'module'
import fs from 'fs'
import { execFileSync } from 'child_process'
const require = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium } = require('playwright')
const [stateFile, outDir] = process.argv.slice(2)
const st = JSON.parse(fs.readFileSync(stateFile, 'utf8'))
const id = st.ids['Meter readings (stored)']
const BASE = 'http://localhost:3000'
const browser = await chromium.launch(process.env.BOW_CHROMIUM ? { executablePath: process.env.BOW_CHROMIUM } : {})
const ctx = await browser.newContext({ viewport: { width: 1360, height: 860 }, deviceScaleFactor: 2,
  recordVideo: { dir: outDir, size: { width: 1360, height: 860 } } })
const page = await ctx.newPage()
await page.goto(`${BASE}/users/sign-in`)
await page.fill('#email', 'admin@example.com'); await page.fill('#password', 'Password123!')
await page.keyboard.press('Enter')
await page.waitForURL(u => !u.pathname.includes('sign-in'))
await page.waitForTimeout(2000)
const report = {}
async function kwh() {
  const t = await page.locator('body').innerText()
  const m = t.match(/north\s+(\d+)\s+south\s+(\d+)/)
  return m ? `${m[1]},${m[2]}` : null
}
execFileSync('python3', ['-c', `import sqlite3; c=sqlite3.connect(${JSON.stringify(st.db)}); c.execute("UPDATE readings SET kwh=kwh+5"); c.commit()`])
const src = execFileSync('python3', ['-c', `import sqlite3; print(sqlite3.connect(${JSON.stringify(st.db)}).execute("select group_concat(kwh) from (select kwh from readings order by meter)").fetchone()[0])`]).toString().trim()
report.source = src
await page.goto(`${BASE}/agents/queries/${id}`)
await page.getByText('Meter readings (stored)').first().waitFor()
await page.waitForTimeout(2000)
report.beforeText = await kwh()
await page.getByRole('button', { name: /^Edit$/ }).first().click()
await page.getByTestId('entity-form-live-toggle').waitFor()
await page.waitForTimeout(1500)
await page.getByTestId('entity-form-live-toggle').click()
await page.getByTestId('entity-form-live-reuse').click()
await page.getByRole('option', { name: '5 minutes' }).click()
await page.waitForTimeout(400)
await page.screenshot({ path: `${outDir}/after-edit-turning-live-on.png` })
const put = page.waitForResponse(r => r.url().includes(`/entities/${id}`) && r.request().method() === 'PUT')
await page.getByRole('button', { name: /^Save$/ }).click()
const resp = await put
report.putBody = JSON.parse(resp.request().postData())
report.putStatus = resp.status()
await page.waitForTimeout(1500)
// Reopen the page: a live query now runs on open.
await page.goto(`${BASE}/agents/queries/${id}`)
await page.getByTestId('entity-live-badge').waitFor({ timeout: 30000 })
await page.getByTestId('entity-live-refreshing').waitFor({ state: 'detached', timeout: 60000 }).catch(() => {})
await page.waitForTimeout(1500)
report.afterText = await kwh()
await page.screenshot({ path: `${outDir}/after-saved-live.png` })
// Hebrew (RTL) form.
await page.evaluate(() => localStorage.setItem('bow.locale', 'he'))
await page.reload(); await page.waitForTimeout(2500)
await page.getByRole('button', { name: /^(Edit|ערוך|עריכה)$/ }).first().click().catch(async () => {
  await page.locator('button:has-text("ערו")').first().click() })
await page.getByTestId('entity-form-live').waitFor()
await page.waitForTimeout(1500)
await page.screenshot({ path: `${outDir}/after-edit-dialog-he.png` })
report.dir = await page.evaluate(() => document.documentElement.dir)
await page.evaluate(() => localStorage.removeItem('bow.locale'))
await ctx.close(); await browser.close()
console.log(JSON.stringify(report, null, 1))
