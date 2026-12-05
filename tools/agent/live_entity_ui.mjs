// Loop B of docs/feedback-loops/2026-12-04-live-saved-queries.md.
// Usage: node tools/agent/<this file> <state.json from live_entity_setup.py> <outdir> [before|after]
// Cloud sandbox: BOW_CHROMIUM=/opt/pw-browsers/chromium (the project pins its own Playwright).
import { createRequire } from 'module'
import fs from 'fs'
import { execFileSync } from 'child_process'
const require = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { chromium } = require('playwright')

const [stateFile, outDir, tag] = process.argv.slice(2)
const st = JSON.parse(fs.readFileSync(stateFile, 'utf8'))
const BASE = 'http://localhost:3000'
const liveId = st.ids['Meter readings (live)']
const storedId = st.ids['Meter readings (stored)']
fs.mkdirSync(outDir, { recursive: true })

function setSource(north, south) {
  execFileSync('python3', ['-c', `
import sqlite3; c=sqlite3.connect(${JSON.stringify(st.db)})
c.execute("DELETE FROM readings"); c.executemany("INSERT INTO readings VALUES (?,?)", [("north",${north}),("south",${south})]); c.commit()`])
}

async function login(browser, email, video) {
  const ctx = await browser.newContext({ viewport: { width: 1360, height: 860 }, deviceScaleFactor: 2,
    ...(video ? { recordVideo: { dir: outDir, size: { width: 1360, height: 860 } } } : {}) })
  const page = await ctx.newPage()
  page.on('console', m => { if (m.type() === 'error') console.log(`[console ${email}]`, m.text().slice(0, 200)) })
  await page.goto(`${BASE}/users/sign-in`)
  await page.fill('#email', email)
  await page.fill('#password', 'Password123!')
  await page.keyboard.press('Enter')
  await page.waitForURL(u => !u.pathname.includes('sign-in'), { timeout: 60000 })
  await page.waitForTimeout(2500)
  if (page.url().includes('onboarding')) {
    await page.getByText('Skip onboarding').click()
    await page.waitForURL(u => !u.pathname.includes('onboarding'), { timeout: 60000 })
  }
  return { ctx, page }
}

async function openQuery(page, id) {
  const runs = []
  const onReq = r => { if (r.url().includes(`/entities/${id}/run`)) runs.push(r.postData()) }
  page.on('request', onReq)
  await page.goto(`${BASE}/agents/queries/${id}`)
  try {
    await page.getByText('Meter readings', { exact: false }).first().waitFor({ timeout: 30000 })
  } catch (e) {
    await page.screenshot({ path: `${outDir}/debug-${id}.png` })
    console.log('URL', page.url(), (await page.locator('body').innerText()).slice(0, 800))
    throw e
  }
  // The page-open run (if any) settles: the refreshing note goes away.
  await page.waitForTimeout(1500)
  await page.getByTestId('entity-live-refreshing').waitFor({ state: 'detached', timeout: 60000 }).catch(() => {})
  await page.waitForTimeout(500)
  page.off('request', onReq)
  return runs
}

async function cells(page) {
  const text = await page.locator('main').innerText().catch(() => page.locator('body').innerText())
  return ['100', '200', '111', '222', '333', '444'].filter(v => new RegExp(`(^|\\D)${v}(\\D|$)`).test(text))
}

const browser = await chromium.launch(process.env.BOW_CHROMIUM ? { executablePath: process.env.BOW_CHROMIUM } : {})
const report = { tag }

// The source changes after both queries stored their rows (100 / 200).
setSource(111, 222)

const { ctx, page } = await login(browser, 'admin@example.com', tag === 'after')
report.adminLiveRuns = await openQuery(page, liveId)
report.adminLiveBadge = await page.getByTestId('entity-live-badge').count()
report.adminLiveValues = await cells(page)
await page.screenshot({ path: `${outDir}/${tag}-live-query.png` })

report.adminStoredRuns = await openQuery(page, storedId)
report.adminStoredBadge = await page.getByTestId('entity-live-badge').count()
report.adminStoredValues = await cells(page)
await page.screenshot({ path: `${outDir}/${tag}-stored-query.png` })

// The edit dialog of the live query (the setting).
await openQuery(page, liveId)
await page.getByRole('button', { name: /^Edit$/ }).first().click()
await page.waitForTimeout(1200)
report.editHasLive = await page.getByTestId('entity-form-live').count()
await page.screenshot({ path: `${outDir}/${tag}-edit-dialog.png` })
await ctx.close()

// A member (no rights to rewrite the shared rows) opens it after another change.
setSource(333, 444)
const m = await login(browser, 'member@example.com', false)
report.memberLiveRuns = await openQuery(m.page, liveId)
report.memberLiveValues = await cells(m.page)
report.memberRunScope = await m.page.getByTestId('entity-run-scope').innerText().catch(() => null)
await m.page.screenshot({ path: `${outDir}/${tag}-member-live-query.png` })
await m.ctx.close()
await browser.close()
fs.writeFileSync(`${outDir}/${tag}-report.json`, JSON.stringify(report, null, 2))
console.log(JSON.stringify(report, null, 2))
