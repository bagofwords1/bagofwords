// Drive the Custom API "Import OpenAPI" flow end to end in the real UI.
//
//   node tools/agent/openapi_import_ui.cjs <out_dir> [--before]
//
// Imports BOW's own /openapi.json (needs `swagger.enabled: true` in the
// bow-config the backend loaded), picks a few read-only operations, applies the
// spec's base URL / bearer auth / X-Organization-ID header hints, fills the
// token from BOW_SELF_API_KEY and the header from BOW_ORG_ID, and saves the
// connection. Screenshots land in <out_dir>. With --before it only captures the
// Custom API form (for the before/after evidence on the base branch).
//
// Env: BOW_ORIGIN (default http://localhost:3000), BOW_EMAIL / BOW_PASSWORD,
//      BOW_SPEC_URL (default http://localhost:8000/openapi.json),
//      BOW_SELF_API_KEY, BOW_ORG_ID, BOW_CONN_NAME.
const { chromium } = require('playwright')
const fs = require('fs')
const path = require('path')

const out = process.argv[2]
const beforeOnly = process.argv.includes('--before')
if (!out) { console.error('usage: openapi_import_ui.cjs <out_dir> [--before]'); process.exit(2) }
fs.mkdirSync(out, { recursive: true })
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000'
const email = process.env.BOW_EMAIL || 'admin@example.com'
const password = process.env.BOW_PASSWORD || 'Password123!'
const specUrl = process.env.BOW_SPEC_URL || 'http://localhost:8000/openapi.json'
const connName = process.env.BOW_CONN_NAME || 'BOW (self, via OpenAPI)'
const PICK = (process.env.BOW_PICK || 'get_reports,get_report,get_data_sources,get_user_profile').split(',')

;(async () => {
  const browser = await chromium.launch()
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, deviceScaleFactor: 2 })
  const page = await context.newPage()
  const shot = async (name, el) => {
    const p = path.join(out, name)
    if (el) await el.screenshot({ path: p })
    else await page.screenshot({ path: p })
    console.log('shot', p)
  }

  await page.goto(`${origin}/users/sign-in`, { waitUntil: 'networkidle' }).catch(() => {})
  await page.fill('#email', email)
  await page.fill('#password', password)
  await Promise.all([page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 30000 }), page.click('button[type=submit]')])

  await page.waitForTimeout(3000)
  if (page.url().includes('/onboarding')) {
    await page.getByRole('button', { name: 'Skip onboarding' }).click()
    await page.waitForTimeout(2000)
  }
  await page.goto(`${origin}/agents/new?mode=new_connection`, { waitUntil: 'domcontentloaded' })
  await page.getByRole('button', { name: /Custom API/ }).first().click({ timeout: 90000 })
  const modal = page.locator('[role=dialog]').last()
  // The role=dialog wrapper is zero-sized (its children are fixed); shoot the panel.
  const panel = page.locator('[role=dialog] div.relative.flex-col.bg-white', { has: page.getByText('Base URL') }).last()
  await modal.getByText('Base URL').first().waitFor()
  await page.waitForTimeout(500)
  await shot(beforeOnly ? 'before-form.png' : 'after-1-form.png', panel)
  if (beforeOnly) { await browser.close(); return }

  // Step 1: load from URL
  await modal.getByTestId('import-openapi').click()
  await modal.getByTestId('openapi-tab-url').click()
  await modal.getByTestId('openapi-url').fill(specUrl)
  await modal.getByTestId('openapi-load').click()
  await modal.getByTestId('openapi-summary').waitFor({ timeout: 60000 })
  await page.waitForTimeout(300)
  await shot('after-2-loaded.png', panel)

  // Step 2: pick
  await modal.getByTestId('openapi-next').click()
  await modal.getByTestId('openapi-list').waitFor()
  await shot('after-3-picker.png', panel)
  for (const name of PICK) {
    await modal.getByTestId('openapi-search').fill(name)
    const row = modal.getByTestId(`openapi-op-${name}`)
    await row.waitFor()
    await row.locator('input[type=checkbox]').check()
  }
  await modal.getByTestId('openapi-search').fill('report')
  await page.waitForTimeout(300)
  await shot('after-4-picked.png', panel)
  const count = await modal.getByTestId('openapi-count').innerText()
  console.log('picker count:', count)
  await modal.getByTestId('openapi-add').click()
  await modal.getByTestId('openapi-imported').waitFor()

  // Fill what a spec never carries: the token and the org header value.
  await modal.getByPlaceholder(/token/i).first().fill(process.env.BOW_SELF_API_KEY || '')
  const headerRow = modal.locator('input[placeholder="Header name"]').filter({ hasNot: page.locator('xx') })
  const n = await headerRow.count()
  for (let i = 0; i < n; i++) {
    if ((await headerRow.nth(i).inputValue()) === 'X-Organization-ID') {
      await headerRow.nth(i).locator('xpath=following-sibling::input[1]').fill(process.env.BOW_ORG_ID || '')
    }
  }
  await modal.getByPlaceholder('e.g., Internal API').fill(connName)
  await page.waitForTimeout(300)
  await shot('after-5-populated.png', panel)

  // Per-tool test against the live API, then save.
  await modal.getByRole('button', { name: 'Connect', exact: true }).click()
  await page.waitForTimeout(4000)
  await shot('after-6-saved.png')
  console.log('url after save:', page.url())
  await browser.close()
})().catch((e) => { console.error(e); process.exit(1) })
