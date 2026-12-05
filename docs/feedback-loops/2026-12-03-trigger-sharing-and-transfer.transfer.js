// The admin hands a private trigger (using an agent the member cannot use) to
// the member, asking for a new secret. Nothing changes until the member
// accepts on the Automations page; then the agent is dropped, a new URL is
// issued, the old URL stops working and the next event runs as the member.
const fs = require('fs')
const path = require('path')
const { api, page, S } = require('./2026-12-03-shared-task-badge-duplicate.lib.js')
const shots = path.join(S, 'shots', '04')
const locale = process.env.LOC
;(async () => {
  const me = (await api('member', 'GET', '/users/whoami')).json
  const ds = ((await api('admin', 'GET', '/data_sources')).json || []).find((d) => d.name && d.is_public === false) || null
  const trig = (await api('admin', 'POST', '/triggers', {
    name: locale ? 'Nightly ETL failures (he)' : 'Nightly ETL failures', auth_mode: 'url_token', classify_enabled: false,
    task_template: 'Say in one sentence which ETL job failed. Do not query any data.',
    data_source_ids: ds ? [ds.id] : [],
  })).json
  console.log('trigger', trig.id, 'agent', ds && ds.name)

  // ── admin: Transfer ownership from the trigger's window ──
  {
    const { browser, p, shot } = await page('admin', shots, { locale })
    await p.goto('http://localhost:3000/automations?tab=triggers')
    const card = p.locator(`[data-testid="trigger-card-${trig.name}"]`)
    await card.waitFor({ timeout: 120000 })
    await card.locator('.cursor-pointer').first().click()
    await p.locator('[data-testid="trigger-transfer-open"]').click()
    await p.locator('[data-testid="trigger-transfer-dialog"]').waitFor()
    await p.locator('[data-testid="trigger-transfer-person"]').click()
    await p.getByRole('option', { name: new RegExp(me.email) }).click()
    await p.locator('[data-testid="trigger-transfer-rotate"] input, input[data-testid="trigger-transfer-rotate"]').first().check()
    await p.waitForTimeout(300)
    await shot(`${locale || 'en'}-1-transfer-dialog`)
    await p.locator('[data-testid="trigger-transfer-send"]').click()
    await p.locator('[data-testid="trigger-transfer-pending"]').waitFor({ timeout: 15000 })
    await p.waitForTimeout(400)
    await shot(`${locale || 'en'}-2-waiting-for-member`)
    await browser.close()
  }
  // Still the admin's until accepted.
  console.log('member GET before accept:', (await api('member', 'GET', `/triggers/${trig.id}`)).status)

  // ── member: accept on the Automations page ──
  {
    const { browser, p, shot } = await page('member', shots, { locale })
    await p.goto('http://localhost:3000/automations?tab=scheduled')
    const bar = p.locator('[data-testid="transfer-requests"]')
    await bar.waitFor({ timeout: 120000 })
    await shot(`${locale || 'en'}-3-request-on-automations`)
    const req = p.locator('[data-testid^="transfer-accept-"]').first()
    await req.click()
    await p.locator('[data-testid^="transfer-dropped-"], [data-testid^="transfer-secret-"]').first().waitFor({ timeout: 15000 })
    await p.locator(`[data-testid="trigger-card-${trig.name}"]`).waitFor({ timeout: 30000 })
    await p.waitForTimeout(500)
    await shot(`${locale || 'en'}-4-accepted-now-mine`)
    await browser.close()
  }
  const after = (await api('member', 'GET', `/triggers/${trig.id}`)).json
  console.log('after accept: owner is member', after.user_id === me.id, 'agents', after.data_sources.length,
              'token changed', after.token !== trig.token, 'admin GET', (await api('admin', 'GET', `/triggers/${trig.id}`)).status)
  const oldUrl = await fetch(`http://localhost:8000/webhooks/${trig.token}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })
  console.log('old url', oldUrl.status)
  if (!locale) {
    const r = await fetch(`http://localhost:8000/webhooks/${after.token}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ type: 'etl', title: 'orders_daily load failed', job: 'orders_daily' }),
    })
    console.log('new url', r.status, await r.text())
    fs.writeFileSync(path.join(S, 'trigger04.json'), JSON.stringify({ id: trig.id }))
  }
})().catch((e) => { console.error(e); process.exit(1) })
