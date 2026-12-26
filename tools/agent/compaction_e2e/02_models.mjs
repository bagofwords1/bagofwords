import { open, shot, BASE } from './lib.mjs'
import fs from 'node:fs'
const KEY = process.env.OPENAI_API_KEY
if (!KEY) throw new Error('set OPENAI_API_KEY')
const WANT = 'gpt-5.6-luna'
const CONTEXT = process.env.CTX || '40000'
const { browser, page } = await open()
await page.goto(BASE + '/settings/models')
await page.getByTestId('add-provider-button').click({ timeout: 120000 })
await page.getByTestId('provider-tile-openai').click()
await page.getByTestId('provider-name').fill('OpenAI')
await page.getByTestId('provider-api_key').fill(KEY)
// Models: keep only WANT, set its context window
for (const row of await page.getByTestId('provider-model-row').all()) {
  await row.getByRole('checkbox').first().setChecked(await row.getAttribute('data-model-id') === WANT)
}
const row = page.locator(`[data-testid=provider-model-row][data-model-id="${WANT}"]`)
await row.getByTestId('model-context').fill(CONTEXT)
await row.scrollIntoViewIfNeeded()
await shot(page, '02-luna-context')
const test = page.getByRole('button', { name: /Test Connection/i })
if (await test.count()) { await test.first().click(); await page.waitForTimeout(8000); await shot(page, '02-test-connection') }
await page.getByTestId('provider-submit').click()
await page.waitForTimeout(5000)
await shot(page, '02-saved')
await browser.close()
