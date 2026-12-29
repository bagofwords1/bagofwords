// Edge cases of the Custom API "Import OpenAPI" flow, in the real UI.
//
//   node tools/agent/openapi_import_ui_edge.cjs <out_dir> [report_id]
//
// 1. Paste a non-spec → a localized error, no summary.
// 2. Paste a YAML Swagger 2.0 spec → summary + picker (multipart op disabled).
// 3. Re-import the same spec into the same form → the operations already in
//    the builder show "Already added" and can't be picked twice.
// 4. The picker in Hebrew (RTL).
// 5. With report_id: the chat where the LLM used the imported tools.
// Env: BOW_ORIGIN, BOW_EMAIL, BOW_PASSWORD, BOW_SPEC_URL.
const { chromium } = require('playwright')
const fs = require('fs')
const path = require('path')

const out = process.argv[2]
const reportId = process.argv[3]
fs.mkdirSync(out, { recursive: true })
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000'
const specUrl = process.env.BOW_SPEC_URL || 'http://localhost:8000/openapi.json'
const SWAGGER_YAML = `swagger: "2.0"
info: {title: Legacy Orders, version: "0.9"}
host: legacy.example
basePath: /api
securityDefinitions:
  key: {type: apiKey, in: header, name: X-Api-Key}
security: [{key: []}]
paths:
  /orders:
    get:
      operationId: listOrders
      tags: [orders]
      parameters: [{name: status, in: query, type: string, enum: [open, closed]}]
    post:
      operationId: createOrder
      tags: [orders]
      parameters: [{name: body, in: body, schema: {type: object, required: [sku], properties: {sku: {type: string}}}}]
  /orders/{id}/attachment:
    post:
      operationId: uploadAttachment
      tags: [orders]
      parameters: [{name: id, in: path, required: true, type: string}, {name: file, in: formData, type: file}]
`
const results = {}
const ok = (name, cond, detail) => { results[name] = !!cond; console.log((cond ? 'PASS ' : 'FAIL ') + name + (detail ? ` — ${detail}` : '')) }

;(async () => {
  const browser = await chromium.launch()
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, deviceScaleFactor: 2 })
  const page = await context.newPage()
  await page.goto(`${origin}/users/sign-in`, { waitUntil: 'networkidle' }).catch(() => {})
  await page.fill('#email', process.env.BOW_EMAIL || 'admin@example.com')
  await page.fill('#password', process.env.BOW_PASSWORD || 'Password123!')
  await Promise.all([page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 30000 }), page.click('button[type=submit]')])
  await page.waitForTimeout(2000)

  const openForm = async () => {
    await page.goto(`${origin}/agents/new?mode=new_connection`, { waitUntil: 'domcontentloaded' })
    await page.getByRole('button', { name: /Custom API/ }).first().click({ timeout: 90000 })
    await page.getByTestId('import-openapi').waitFor()
  }
  const panel = () => page.locator('[role=dialog] div.relative.flex-col.bg-white', { has: page.getByTestId('import-openapi') }).last()

  // 1 + 2: paste
  await openForm()
  await page.getByTestId('import-openapi').click()
  await page.getByTestId('openapi-tab-paste').click()
  await page.getByTestId('openapi-paste').fill('{"hello": "world"}')
  await page.getByTestId('openapi-load').click()
  await page.getByTestId('openapi-error').waitFor({ timeout: 30000 })
  const err = await page.getByTestId('openapi-error').innerText()
  ok('invalid spec shows a localized error', /Can't import this spec/.test(err), err)
  await panel().screenshot({ path: path.join(out, 'edge-1-invalid.png') })

  await page.getByTestId('openapi-paste').fill(SWAGGER_YAML)
  await page.getByTestId('openapi-load').click()
  await page.getByTestId('openapi-summary').waitFor({ timeout: 30000 })
  const summary = await page.getByTestId('openapi-summary').innerText()
  ok('YAML Swagger 2.0 summary', /Swagger 2\.0/.test(summary) && /legacy\.example\/api/.test(summary), summary.replace(/\s+/g, ' ').slice(0, 160))
  await page.getByTestId('openapi-next').click()
  const disabled = await page.getByTestId('openapi-op-uploadAttachment').locator('input[type=checkbox]').isDisabled()
  ok('form-data operation is disabled', disabled)
  await page.getByTestId('openapi-select-all').click()
  ok('select all picks only importable ops', (await page.getByTestId('openapi-count').innerText()).startsWith('2 of 2'))
  await panel().screenshot({ path: path.join(out, 'edge-2-swagger2-picker.png') })
  await page.getByTestId('openapi-add').click()
  await page.getByTestId('openapi-imported').waitFor()
  const baseUrl = await page.locator('[role=dialog] input[placeholder="https://api.example.com/v1"]').inputValue()
  ok('base URL applied from swagger host+basePath', baseUrl === 'https://legacy.example/api', baseUrl)
  const authSel = await page.locator('[role=dialog] select').first().inputValue()
  ok('auth set to API key from securityDefinitions', authSel === 'api_key', authSel)
  ok('api key header name applied', (await page.locator('[role=dialog] input[placeholder="X-API-Key"]').inputValue()) === 'X-Api-Key')
  await panel().screenshot({ path: path.join(out, 'edge-3-swagger2-imported.png') })

  // 3: re-import the same spec — operations already in the builder can't be picked twice
  await page.getByTestId('import-openapi').click()
  await page.getByTestId('openapi-tab-paste').click()
  await page.getByTestId('openapi-paste').fill(SWAGGER_YAML)
  await page.getByTestId('openapi-load').click()
  await page.getByTestId('openapi-next').click({ timeout: 30000 })
  const rowText = await page.getByTestId('openapi-op-listOrders').innerText()
  const reDisabled = await page.getByTestId('openapi-op-listOrders').locator('input[type=checkbox]').isDisabled()
  ok('re-import marks existing operations "Already added"', reDisabled && /Already added/.test(rowText))
  ok('nothing left to pick on re-import', (await page.getByTestId('openapi-count').innerText()).startsWith('0 of 0'))
  await panel().screenshot({ path: path.join(out, 'edge-5-reimport.png') })

  // 4: Hebrew picker
  await page.evaluate(() => localStorage.setItem('bow.locale', 'he'))
  await openForm()
  await page.getByTestId('import-openapi').click()
  await page.getByTestId('openapi-tab-url').click()
  await page.getByTestId('openapi-url').fill(specUrl)
  await page.getByTestId('openapi-load').click()
  await page.getByTestId('openapi-summary').waitFor({ timeout: 60000 })
  await page.getByTestId('openapi-next').click()
  await page.getByTestId('openapi-search').fill('report')
  await page.getByTestId('openapi-op-get_reports').locator('input[type=checkbox]').check()
  const dir = await page.evaluate(() => document.documentElement.getAttribute('dir'))
  ok('Hebrew renders RTL', dir === 'rtl', dir)
  await panel().screenshot({ path: path.join(out, 'edge-4-picker-he.png') })
  await page.evaluate(() => localStorage.setItem('bow.locale', 'en'))

  if (reportId) {
    await page.goto(`${origin}/sessions/${reportId}`, { waitUntil: 'domcontentloaded' })
    await page.waitForTimeout(8000)
    await page.screenshot({ path: path.join(out, 'chat-haiku.png') })
  }
  await browser.close()
  fs.writeFileSync(path.join(out, 'edge-results.json'), JSON.stringify(results, null, 2))
  process.exit(Object.values(results).every(Boolean) ? 0 : 1)
})().catch((e) => { console.error(e); process.exit(1) })
