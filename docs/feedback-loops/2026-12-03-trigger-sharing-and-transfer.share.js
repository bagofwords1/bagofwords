// Admin shares a trigger through the UI; the member sees it under "Shared with
// me" (no URL), turns it on; a real event through /webhooks/{token} runs once
// for each of them, as them. Then the admin edits the task: Updated badge.
const fs = require('fs')
const path = require('path')
const { api, page, S } = require('./2026-12-03-shared-task-badge-duplicate.lib.js')
const shots = path.join(S, 'shots', '03')
;(async () => {
  const me = (await api('member', 'GET', '/users/whoami')).json
  const trig = (await api('admin', 'POST', '/triggers', {
    name: 'Checkout incidents', auth_mode: 'url_token', classify_enabled: false,
    task_template: 'Summarize the incident in two sentences and say which service is affected. Do not query any data.',
  })).json
  fs.writeFileSync(path.join(S, 'trigger03.json'), JSON.stringify({ id: trig.id, token: trig.token }))
  console.log('trigger', trig.id)

  // ── admin: share it from the trigger's window ──
  {
    const { browser, p, shot } = await page('admin', shots)
    await p.goto('http://localhost:3000/automations?tab=triggers')
    await p.locator('[data-testid="trigger-card-Checkout incidents"]').waitFor({ timeout: 120000 })
    await p.locator('[data-testid="trigger-card-Checkout incidents"] .cursor-pointer').first().click()
    await p.locator('[data-testid="trigger-sharing"]').waitFor({ timeout: 30000 })
    await p.locator('[data-testid="trigger-share-mode-shared"]').click()
    await p.locator('[data-testid="trigger-share-people"]').click()
    await p.getByRole('option', { name: new RegExp(me.email) }).click()
    await p.keyboard.press('Escape').catch(() => {})
    await p.locator('[data-testid="trigger-sharing"] h4').click()
    await p.locator('[data-testid="trigger-sharing"]').scrollIntoViewIfNeeded()
    await shot('1-admin-shares')
    await p.locator('[data-testid="trigger-share-save"]').click()
    await p.locator('[data-testid="trigger-share-count"]').waitFor({ timeout: 15000 })
    await p.waitForTimeout(500)
    await shot('2-admin-shared')
    await browser.close()
  }
  const sharing = (await api('admin', 'GET', `/triggers/${trig.id}/sharing`)).json
  console.log('sharing', JSON.stringify(sharing))

  // ── member: shared with me, turn it on ──
  {
    const { browser, p, shot } = await page('member', shots)
    await p.goto('http://localhost:3000/automations?tab=triggers&filter=shared')
    const card = p.locator(`[data-testid="shared-trigger-card-${trig.id}"]`)
    await card.waitFor({ timeout: 120000 })
    const html = await p.content()
    console.log('member page contains token?', html.includes(trig.token))
    await shot('3-member-shared-with-me')
    await p.locator(`[data-testid="shared-trigger-toggle-${trig.id}"]`).click()
    await p.waitForTimeout(800)
    await shot('4-member-turned-on')
    await browser.close()
  }

  // ── a real event, through the public receiver ──
  const r = await fetch(`http://localhost:8000/webhooks/${trig.token}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ type: 'incident', title: 'Checkout p95 latency above 4s', service: 'checkout', severity: 'P1' }),
  })
  console.log('receiver', r.status, await r.text())
})().catch((e) => { console.error(e); process.exit(1) })
