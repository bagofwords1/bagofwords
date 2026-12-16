// Member sees the "Updated" badge after the admin edits a shared task, clears
// it, then duplicates the task as their own and lands in its edit window.
const path = require('path')
const { api, page, S } = require('./2026-12-03-shared-task-badge-duplicate.lib')
const shots = path.join(S, 'shots', '01')
;(async () => {
  const me = (await api('member', 'GET', '/users/whoami')).json
  const pub = await api('admin', 'POST', '/shared-scheduled-tasks', {
    title: 'Weekday sales summary', prompt: { content: "Summarize yesterday's sales by region" },
    cron_schedule: '0 8 * * 1-5', visibility: 'shared', user_ids: [me.id],
  })
  console.log('publish', pub.status)
  const task = pub.json
  console.log('enroll', (await api('member', 'PUT', `/shared-scheduled-tasks/${task.id}/enrollment`, { is_active: true, personal_time: '07:30' })).status)
  console.log('edit', (await api('admin', 'PUT', `/shared-scheduled-tasks/${task.id}`, { prompt: { content: "Summarize yesterday's sales by region and channel" } })).status)

  const { browser, p, shot } = await page('member', shots)
  await p.goto('http://localhost:3000/automations?tab=scheduled&filter=shared')
  const badge = p.locator(`[data-testid="shared-task-updated-${task.id}"]`)
  await badge.waitFor({ timeout: 120000 })
  console.log('badge text:', (await badge.innerText()).trim())
  await shot('1-badge')
  await badge.click()
  await badge.waitFor({ state: 'detached', timeout: 15000 })
  console.log('badge cleared')
  await shot('2-badge-cleared')

  await p.locator(`[data-testid="shared-task-duplicate-${task.id}"]`).click()
  await p.locator('[data-testid="duplicate-dialog"]').waitFor()
  console.log('default name:', await p.locator('input[data-testid="duplicate-name"], [data-testid="duplicate-name"] input').first().inputValue())
  await shot('3-duplicate-dialog')
  await p.locator('[data-testid="duplicate-confirm"]').click()
  await p.locator('[data-testid="scheduled-save"], [data-testid="view-edit"]').first().waitFor({ timeout: 30000 })
  await p.waitForTimeout(800)
  await shot('4-duplicate-opens-edit-window')
  await browser.close()

  const list = (await api('member', 'GET', '/shared-scheduled-tasks?view=shared_with_me')).json.tasks.find((x) => x.id === task.id)
  console.log('shared copy after duplicate:', JSON.stringify(list.enrollment && { is_active: list.enrollment.is_active, updated: list.enrollment.updated }))
  const mine = (await api('member', 'GET', '/scheduled-prompts?filter=my&include_shared_copies=false')).json
  console.log('my own tasks:', JSON.stringify((mine.items || mine).map((x) => ({ title: x.title, active: x.is_active, cron: x.cron_schedule, template: x.template_id }))))
})().catch((e) => { console.error(e); process.exit(1) })
