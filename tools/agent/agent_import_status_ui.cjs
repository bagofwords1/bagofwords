// Agent-import status loop, UI half: import ./music-store-export.zip through
// the real Import Agent wizard, then open the new agent's Instructions view.
//
//   node tools/agent/agent_import_status_ui.cjs <tag> "<new agent name>"
//
// Run from a scratch dir holding music-store-export.zip (written by
// agent_import_status_setup.py). Writes <tag>-source.png, <tag>-review.png,
// <tag>-done.png and <tag>-imported.png, and prints each imported
// instruction's status as the API reports it.
// Env: BOW_WEB (default http://localhost:3000), BOW_EMAIL / BOW_PASSWORD.
// See docs/feedback-loops/instruction-import-keeps-status.md.
const { chromium } = require('playwright')

const WEB = process.env.BOW_WEB || 'http://localhost:3000'
const EMAIL = process.env.BOW_EMAIL || 'admin@example.com'
const PASSWORD = process.env.BOW_PASSWORD || 'Password123!'
const [tag, name] = process.argv.slice(2)
if (!tag || !name) { console.error('usage: <tag> "<new agent name>"'); process.exit(2) }

;(async () => {
  const b = await chromium.launch({ executablePath: process.env.BOW_CHROMIUM_EXECUTABLE || undefined })
  const ctx = await b.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 })
  const p = await ctx.newPage()
  const shot = async (n, loc) => { await p.waitForTimeout(1500); await (loc || p).screenshot({ path: `${tag}-${n}.png` }) }

  // Sign in (and get past onboarding on a fresh org).
  await p.goto(`${WEB}/users/sign-in`, { timeout: 180000 })
  await p.fill('input[type=email], #email', EMAIL, { timeout: 120000 })
  await p.fill('input[type=password]', PASSWORD)
  await p.click('button[type=submit]')
  await p.waitForURL(u => !u.toString().includes('sign-in'), { timeout: 120000 })
  if (p.url().includes('/onboarding')) await p.getByText('Skip onboarding').click({ timeout: 120000 })

  // The source agent's instructions.
  await p.goto(`${WEB}/agents`, { timeout: 180000 })
  await p.getByText('Music Store', { exact: true }).first().click({ timeout: 120000 })
  await p.getByText('Instructions', { exact: true }).first().click({ timeout: 60000 })
  await shot('source')

  // Import through the wizard.
  await p.getByText('New', { exact: true }).click()
  await p.getByText('Import agent', { exact: true }).click()
  await p.setInputFiles('[data-testid=import-file-input]', 'music-store-export.zip')
  await p.locator('[data-testid=import-continue]').click({ timeout: 60000 })
  await p.locator('[data-testid=import-name] input, input[data-testid=import-name]').first().fill(name)
  const wiz = p.locator('[data-testid=import-agent-wizard]')
  await shot('review', wiz)
  await p.locator('[data-testid=import-submit]').click()
  await p.locator('[data-testid=import-result]').waitFor({ timeout: 120000 })
  await shot('done', wiz)

  // The imported agent's instructions, via the API and in the UI.
  const tok = (await ctx.cookies()).find(c => c.name === 'auth.token').value
  const orgs = await (await p.request.get(`${WEB}/api/organizations`, { headers: { Authorization: `Bearer ${tok}` } })).json()
  const h = { Authorization: `Bearer ${tok}`, 'X-Organization-Id': orgs[0].id }
  const ds = (await (await p.request.get(`${WEB}/api/data_sources`, { headers: h })).json()).find(d => d.name === name)
  const items = await (await p.request.get(
    `${WEB}/api/instructions?data_source_ids=${ds.id}&include_global=false&include_drafts=true`, { headers: h })).json()
  console.log(JSON.stringify((items.items || items).map(i => [i.title || i.text.slice(0, 30), i.status])))
  await p.goto(`${WEB}/agents/${ds.id}`, { timeout: 180000 })
  await p.getByText(name, { exact: true }).first().waitFor({ timeout: 120000 })
  await p.waitForTimeout(2500)
  const instr = p.getByText('Instructions', { exact: true })
  await instr.nth(await instr.count() - 1).click()
  await shot('imported')
  await b.close()
})()
