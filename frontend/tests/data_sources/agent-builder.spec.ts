import { expect, test } from '../fixtures/feature-test'

/**
 * The "Create agent" wizard: name it and pick what it works with (several at
 * once), then one step per kind of thing picked (tables, tools, files), then
 * instructions, then a review to share and create from. These cover what must hold whatever data is connected:
 * the order of the steps, naming, never losing work, sharing, and never
 * leaving an agent behind.
 */

async function api(page: any) {
  const cookie = (await page.context().cookies()).find((c: any) => ['auth.token', 'auth_token'].includes(c.name))
  const authorization = 'Bearer ' + decodeURIComponent(cookie!.value).replace(/^Bearer /, '')
  const session = await page.request.get('/api/users/whoami', { headers: { authorization } })
  const headers = { authorization, 'X-Organization-Id': (await session.json()).organizations[0].id }
  const agents = async () => (await (await page.request.get('/api/data_sources', { headers })).json()) as any[]
  const remove = async (id: string) => page.request.delete(`/api/data_sources/${id}`, { headers })
  return { headers, agents, remove }
}

async function openBuilder(page: any) {
  await page.goto('/agents')
  await page.getByTestId('agents-new').click({ timeout: 20_000 })
  await page.getByTestId('menu-new-agent').click()
  const builder = page.getByTestId('agent-builder')
  await expect(builder).toBeVisible()
  return builder
}

const rows = (builder: any) => builder.locator('[role=checkbox][data-testid^=agent-builder-connection-]')
const progress = (builder: any) => builder.getByTestId('agent-builder-progress')
const next = (builder: any) => builder.getByTestId('agent-builder-next')
const create = (builder: any) => builder.getByTestId('agent-builder-primary')
const summary = (builder: any) => builder.getByTestId('agent-builder-summary')

/** Press Create and land on the new agent's page. A person's first agent
 *  stops at a celebration that asks where to go; any later one opens by itself. */
async function createAndOpen(page: any, builder: any) {
  await create(builder).click()
  const mark = builder.getByTestId('agent-builder-done-mark')
  await expect(mark).toBeVisible({ timeout: 20_000 })
  if ((await mark.getAttribute('data-first')) === 'true') await builder.getByTestId('agent-builder-open').click()
  await expect(page).toHaveURL(/\/agents\/[0-9a-f-]{36}/, { timeout: 20_000 })
}

/** Decide what the wizard's "is this my first agent?" check sees: the real
 *  list without any agent I own, or with one more that I do. */
async function pretendOwnedAgents(page: any, me: string, state: { mode: 'real' | 'none' | 'one' }) {
  await page.route(/\/api\/data_sources(\?[^/]*)?$/, async (route: any) => {
    if (route.request().method() !== 'GET' || state.mode === 'real') return route.fallback()
    const response = await route.fetch()
    const list = ((await response.json()) as any[]).filter(d => d.owner_user_id !== me)
    if (state.mode === 'one') list.push({ ...(list[0] || {}), id: '00000000-0000-4000-8000-0000000000bb', name: 'Mine already', owner_user_id: me, publish_status: 'published', kind: 'agent', connections: [] })
    return route.fulfill({ response, json: list })
  })
}

/** Leave the wizard, discarding whatever was started. */
async function discard(builder: any) {
  await builder.getByTestId('agent-builder-close').click()
  await builder.getByTestId('agent-builder-discard-confirm').click()
  await expect(builder).toHaveCount(0)
}

/** Press Next and wait until the wizard is on the following step. */
async function advance(builder: any) {
  const before = await progress(builder).innerText()
  await next(builder).click()
  await expect(progress(builder)).not.toHaveText(before, { timeout: 20_000 })
  // The counter changes at once; the step itself slides in just after.
  await builder.page().waitForTimeout(400)
}

/** Press Next until the summary (the last step) is reached. */
async function toSummary(builder: any) {
  for (let i = 0; i < 12; i++) {
    const [at, of] = (await progress(builder).innerText()).split(' of ').map(Number)
    if (at === of) break
    await advance(builder)
  }
  await expect(summary(builder)).toBeVisible()
}

/** "Deselect all" loads the whole catalog before it applies: let that land before picking rows. */
async function deselectAll(page: any, workspace: any) {
  // A small catalog arrives with everything ticked a moment after it loads: let that settle first.
  await page.waitForTimeout(1500)
  await workspace.getByRole('button', { name: 'Deselect all' }).first().click()
  await page.waitForTimeout(1500)
}

/** Two connections with tables, picked from what the organization has. */
async function twoTableConnections(page: any, headers: any) {
  const connections = await (await page.request.get('/api/connections', { headers })).json()
  return (connections as any[]).filter(c => (c.table_count || 0) >= 3 && ['tables', 'objects', undefined, null].includes(c.data_shape)).slice(0, 2)
}

/** The picker shows 40 at a time: find a connection by name before ticking it. */
async function pick(builder: any, connection: any) {
  // The connections field opens its list on focus; typing narrows it.
  const search = builder.getByTestId('agent-builder-connection-search')
  await search.fill(connection.name)
  await builder.getByTestId(`agent-builder-connection-${connection.id}`).click()
  await search.fill('')
}

/** Open the connections list and tick its first entry. */
async function pickFirst(builder: any) {
  await builder.getByTestId('agent-builder-connection-search').click()
  await rows(builder).first().click()
}

test('agent wizard: an agent can be created from a name and an instruction alone', async ({ page }) => {
  const { headers, agents, remove } = await api(page)
  const name = `Policy helper ${Date.now()}`
  let id = ''
  try {
    const builder = await openBuilder(page)
    await expect(builder.getByTestId('agent-builder-heading')).toHaveText('Create agent')
    // Nothing picked: three steps (pick, instructions, review).
    await expect(progress(builder)).toHaveText('1 of 3')
    await advance(builder)
    await expect(builder.getByTestId('agent-builder-instructions-list')).toBeVisible()
    // Nothing to learn from, so AI is not offered as if it could run.
    await expect(builder.getByTestId('agent-builder-learn')).toBeDisabled()
    // A plain page to type on; Continue saves it.
    await builder.getByTestId('agent-builder-first-instruction').fill('Answer from the travel policy. If it is not covered, say so.')
    await advance(builder)

    // No name, no agent.
    await expect(create(builder)).toBeDisabled()
    await builder.getByTestId('agent-builder-name').fill('   ')
    await expect(create(builder)).toBeDisabled()
    await builder.getByTestId('agent-builder-name').fill(name)
    await createAndOpen(page, builder)
    id = page.url().split('/agents/')[1].split(/[?#/]/)[0]
    const agent = await (await page.request.get(`/api/data_sources/${id}`, { headers })).json()
    expect(agent.name).toBe(name)
    expect(agent.publish_status).toBe('published')
    const instructions = await (await page.request.get(`/api/instructions?data_source_ids=${id}&include_global=false&include_drafts=true&limit=20`, { headers })).json()
    expect(instructions.items.map((i: any) => [i.text, i.status])).toEqual([['Answer from the travel policy. If it is not covered, say so.', 'published']])
    expect((await agents()).filter(a => a.name === name)).toHaveLength(1)
  } finally {
    if (id) await remove(id)
  }
})

test('agent wizard: a taken name is refused inline and creates nothing', async ({ page }) => {
  const { headers, agents, remove } = await api(page)
  const name = `Taken ${Date.now()}`
  const made = await page.request.post('/api/data_sources', { headers, data: { name, connection_ids: [] } })
  expect(made.ok(), await made.text()).toBeTruthy()
  const existing = (await made.json()).id
  try {
    const builder = await openBuilder(page)
    await builder.getByTestId('agent-builder-name').fill(name)
    await toSummary(builder)
    await create(builder).click()
    await expect(builder.getByTestId('agent-builder-name-error')).toBeVisible()
    await expect(builder).toBeVisible()
    expect((await agents()).filter(a => a.name === name)).toHaveLength(1)

    // Typing again clears the complaint. A typed name is something to lose,
    // so closing asks; discarding closes and still creates nothing.
    await builder.getByTestId('agent-builder-name').fill(`${name} 2`)
    await expect(builder.getByTestId('agent-builder-name-error')).toHaveCount(0)
    await page.keyboard.press('Escape')
    await builder.getByTestId('agent-builder-discard-confirm').click()
    await expect(builder).toHaveCount(0)
    expect((await agents()).filter(a => a.name.startsWith(name))).toHaveLength(1)
  } finally {
    await remove(existing)
  }
})

test('agent wizard: one step per kind, however many connections are picked', async ({ page }) => {
  const { headers, agents } = await api(page)
  const [first, second] = await twoTableConnections(page, headers)
  test.skip(!second, 'needs two connections with tables')
  const name = `Several ${Date.now()}`
  let builder = await openBuilder(page)
  const workspace = builder.getByTestId('agent-builder-workspace-tables')
  const sub = builder.getByTestId('agent-builder-title')
  await builder.getByTestId('agent-builder-name').fill(name)
  await pick(builder, first)
  await pick(builder, second)
  // Picking creates nothing: that happens on Continue.
  await expect(builder.getByTestId('agent-builder-status')).toContainText('2')
  expect((await agents()).some(a => a.name === name)).toBe(false)
  await advance(builder)

  // Two databases, one tables step: the product's own selector, listing both.
  await expect(workspace).toBeVisible({ timeout: 20_000 })
  await expect(progress(builder)).toHaveText('2 of 4')
  // From here on the header is the agent: its icon, its name, and where you are.
  await expect(builder.getByTestId('agent-builder-heading')).toHaveText(name)
  await expect(builder.getByTestId('agent-builder-icon')).toBeVisible()
  await expect(sub).toHaveText('Tables · What it can read.')
  await expect(workspace).toContainText(first.name)
  await expect(workspace).toContainText(second.name)
  await expect(builder.getByTestId('agent-builder-status')).toContainText(`of ${first.table_count + second.table_count} tables`)
  const draft = (await agents()).find(a => a.name === name)
  expect(draft?.publish_status).toBe('draft')
  expect(await (await page.request.get(`/api/data_sources/${draft.id}/connections`, { headers })).json()).toHaveLength(2)

  // The next step is instructions, not a second tables step; Back returns.
  await advance(builder)
  await expect(builder.getByTestId('agent-builder-instructions-list')).toBeVisible()
  await expect(progress(builder)).toHaveText('3 of 4')
  await builder.getByTestId('agent-builder-prev').click()
  await expect(workspace).toBeVisible()

  // The review has one Tables row for both, leading back to that step.
  await toSummary(builder)
  await expect(summary(builder).getByTestId('agent-builder-line-tables')).toHaveCount(1)
  await builder.getByTestId('agent-builder-token-tables').click()
  await expect(workspace).toBeVisible()
  await builder.getByTestId('agent-builder-return').click()
  await expect(summary(builder)).toBeVisible()

  await discard(builder)
  await expect.poll(async () => (await agents()).some(a => a.name === name)).toBe(false)
})

test('agent wizard: the summary shares the agent with several people', async ({ page }) => {
  const { headers, remove } = await api(page)
  const whoami = await (await page.request.get('/api/users/whoami', { headers })).json()
  const others = ((await (await page.request.get('/api/organization/members', { headers })).json()) as any[]).filter(u => u.id !== whoami.id)
  test.skip(others.length < 2, 'needs two other people in the organization')
  const name = `Shared ${Date.now()}`
  let id = ''
  try {
    const builder = await openBuilder(page)
    await builder.getByTestId('agent-builder-name').fill(name)
    await toSummary(builder)
    const access = builder.getByTestId('agent-builder-access')
    const label = (person: any) => person.display_name || person.name || person.email
    await expect(access).toHaveText('Only me')
    await access.click()
    for (const person of others.slice(0, 2)) {
      await builder.getByTestId('agent-builder-invite-search').fill(person.email || person.name)
      await builder.getByTestId(`agent-builder-person-${person.id}`).click()
      await expect(builder.getByTestId(`agent-builder-person-${person.id}`)).toHaveAttribute('aria-selected', 'true')
    }
    await expect(access).toContainText(label(others[0]))
    // One of them is taken back off, then added again, before creating.
    await builder.getByTestId(`agent-builder-person-${others[1].id}`).click()
    await expect(access).not.toContainText(label(others[1]))
    await builder.getByTestId(`agent-builder-person-${others[1].id}`).click()
    await expect(access).toContainText(label(others[1]))
    await createAndOpen(page, builder)
    id = page.url().split('/agents/')[1].split(/[?#/]/)[0]
    const members = await (await page.request.get(`/api/data_sources/${id}/members`, { headers })).json()
    const ids = (members as any[]).map(m => m.principal_id)
    expect(ids).toEqual(expect.arrayContaining([others[0].id, others[1].id]))
    expect((await (await page.request.get(`/api/data_sources/${id}`, { headers })).json()).is_public).toBe(false)
  } finally {
    if (id) await remove(id)
  }

  // "Everyone in the organization" is picked from the same list; "Only me" takes it back.
  id = ''
  try {
    const builder = await openBuilder(page)
    await builder.getByTestId('agent-builder-name').fill(`${name} all`)
    await toSummary(builder)
    const access = builder.getByTestId('agent-builder-access')
    await access.click()
    await builder.getByTestId('agent-builder-person-everyone').click()
    await expect(access).toHaveText('Everyone in the organization')
    await builder.getByTestId('agent-builder-person-only-me').click()
    await expect(access).toHaveText('Only me')
    await builder.getByTestId('agent-builder-person-everyone').click()
    await createAndOpen(page, builder)
    id = page.url().split('/agents/')[1].split(/[?#/]/)[0]
    expect((await (await page.request.get(`/api/data_sources/${id}`, { headers })).json()).is_public).toBe(true)
  } finally {
    if (id) await remove(id)
  }
})

test('agent wizard: one close guard for the X, Escape and a click outside', async ({ page }) => {
  const { headers, agents } = await api(page)
  const before = (await agents()).length
  const name = `Guarded ${Date.now()}`

  // Untouched: every way out closes at once.
  let builder = await openBuilder(page)
  await page.keyboard.press('Escape')
  await expect(builder).toHaveCount(0)
  builder = await openBuilder(page)
  await builder.getByTestId('agent-builder-close').click()
  await expect(builder).toHaveCount(0)

  // A typed name: all of them ask, and "Keep editing" keeps it.
  builder = await openBuilder(page)
  const nameInput = builder.getByTestId('agent-builder-name')
  const prompt = builder.getByTestId('agent-builder-discard')
  await nameInput.fill(name)
  for (const leave of [
    () => page.keyboard.press('Escape'),
    () => page.mouse.click(5, 5),
    () => builder.getByTestId('agent-builder-close').click(),
  ]) {
    await leave()
    await expect(prompt).toBeVisible()
    await builder.getByTestId('agent-builder-discard-keep').click()
    await expect(prompt).toHaveCount(0)
    await expect(nameInput).toHaveValue(name)
  }

  // Connections ticked but not applied yet are guarded too.
  const connections = await (await page.request.get('/api/connections', { headers })).json()
  if (connections.length) {
    await nameInput.fill('')
    await pick(builder, connections[0])
    // Escape closes the open list first, then asks.
    await page.keyboard.press('Escape')
    await expect(builder.getByTestId('agent-builder-connection-list')).toHaveCount(0)
    await expect(prompt).toHaveCount(0)
    await page.keyboard.press('Escape')
    await expect(prompt).toBeVisible()
    await builder.getByTestId('agent-builder-discard-keep').click()
    await expect(builder.getByTestId(`agent-builder-picked-${connections[0].id}`)).toBeVisible()
    // Its chip takes it back off.
    await builder.getByTestId(`agent-builder-picked-${connections[0].id}`).getByRole('button').click()
    await expect(builder.getByTestId(`agent-builder-picked-${connections[0].id}`)).toHaveCount(0)
  }

  // An instruction being written, with no name at all, is guarded too.
  await nameInput.fill('')
  await advance(builder)
  await builder.getByTestId('agent-builder-first-instruction').fill('Half a thought')
  await builder.getByTestId('agent-builder-close').click()
  await expect(prompt).toBeVisible()
  await builder.getByTestId('agent-builder-discard-keep').click()
  await expect(builder.getByTestId('agent-builder-first-instruction')).toHaveValue('Half a thought')

  // Explicit discard closes; nothing was ever created.
  await discard(builder)
  expect((await agents()).length).toBe(before)
})

test('agent wizard: closing while the draft is still being created cleans it up', async ({ page }) => {
  const { headers, agents } = await api(page)
  const connections = await (await page.request.get('/api/connections', { headers })).json()
  test.skip(!connections.length, 'needs a connection')
  const name = `Racing ${Date.now()}`
  // Hold the creation response back so the user can close in the gap.
  await page.route('**/api/data_sources', async (route) => {
    if (route.request().method() !== 'POST') return route.continue()
    const response = await route.fetch()
    await new Promise(resolve => setTimeout(resolve, 2500))
    await route.fulfill({ response })
  })
  const builder = await openBuilder(page)
  await builder.getByTestId('agent-builder-name').fill(name)
  await pickFirst(builder)
  await next(builder).click()
  await page.keyboard.press('Escape')
  await builder.getByTestId('agent-builder-discard-confirm').click()
  // The wizard waits for the draft's id, deletes it, then closes.
  await expect(builder).toHaveCount(0, { timeout: 20_000 })
  await expect.poll(async () => (await agents()).some(a => a.name === name)).toBe(false)
})

test('agent wizard: it stays open when the draft cannot be deleted', async ({ page }) => {
  const { headers, agents, remove } = await api(page)
  const connections = await (await page.request.get('/api/connections', { headers })).json()
  test.skip(!connections.length, 'needs a connection')
  const name = `Sticky ${Date.now()}`
  const builder = await openBuilder(page)
  await builder.getByTestId('agent-builder-name').fill(name)
  await pickFirst(builder)
  await advance(builder)
  // Whatever the connection offers, the draft exists once the next step is up:
  // tables or tools have a step of their own, a file source goes on to instructions.
  await expect(builder.locator('[data-testid^=agent-builder-workspace-], [data-testid=agent-builder-instructions-list]')).toBeVisible({ timeout: 20_000 })
  await page.route('**/api/data_sources/*', route => route.request().method() === 'DELETE'
    ? route.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"Temporarily unavailable"}' })
    : route.continue())
  await builder.getByTestId('agent-builder-close').click()
  await builder.getByTestId('agent-builder-discard-confirm').click()
  await expect(builder.getByTestId('agent-builder-discard')).toHaveCount(0)
  await expect(builder).toBeVisible()
  await page.unroute('**/api/data_sources/*')
  const draft = (await agents()).find(a => a.name === name)
  expect(draft?.publish_status).toBe('draft')
  await remove(draft.id)
})

test('agent wizard: an instruction is kept when its step is left, and can be edited after', async ({ page }) => {
  const { headers, remove } = await api(page)
  const name = `Elsewhere ${Date.now()}`
  let id = ''
  try {
    const builder = await openBuilder(page)
    const list = builder.getByTestId('agent-builder-instructions-list')
    await builder.getByTestId('agent-builder-name').fill(name)
    await advance(builder)
    await builder.getByTestId('agent-builder-first-instruction').fill('Round money to whole dollars.')
    // Back, without any Save button: it is kept.
    await builder.getByTestId('agent-builder-prev').click()
    await expect(progress(builder)).toHaveText('1 of 3')
    await advance(builder)
    await expect(list.locator('[role=tab][data-testid^=agent-builder-instruction-]')).toHaveCount(1)
    await expect(list).toContainText('Round money to whole dollars.')
    // It opens in the full editor, where it gets a title.
    await list.getByRole('button', { name: 'Edit' }).click()
    await builder.getByTestId('agent-builder-instruction-title').fill('Written then edited')
    await builder.getByTestId('agent-builder-instruction-save').click()
    await expect(list).toContainText('Written then edited')
    await advance(builder)
    await createAndOpen(page, builder)
    id = page.url().split('/agents/')[1].split(/[?#/]/)[0]
    const instructions = await (await page.request.get(`/api/instructions?data_source_ids=${id}&include_global=false&include_drafts=true&limit=20`, { headers })).json()
    expect(instructions.items.map((i: any) => [i.title, i.text, i.status])).toEqual([['Written then edited', 'Round money to whole dollars.', 'published']])
  } finally {
    if (id) await remove(id)
  }
})

test('agent wizard: installing a sample keeps the agent being built', async ({ page }) => {
  const { headers, agents, remove } = await api(page)
  const demos = await (await page.request.get('/api/data_sources/demos', { headers })).json()
  const demo = (demos as any[]).find(d => !d.installed)
  test.skip(!demo, 'needs a sample database that is not installed yet')
  const name = `Keeps work ${Date.now()}`
  const before = (await agents()).map(a => a.id)
  const builder = await openBuilder(page)
  await builder.getByTestId('agent-builder-name').fill(name)
  // "Connect something new" sits under the Connections field.
  await builder.getByTestId('agent-builder-connect-new').click()
  await page.getByTestId(`add-connection-demo-${demo.id}`).click()

  // Still in the wizard, name intact, with the sample's connection ticked.
  await expect(builder.getByTestId('agent-builder-status')).toContainText('1', { timeout: 40_000 })
  await expect(builder.getByTestId('agent-builder-name')).toHaveValue(name)
  await advance(builder)
  await expect(builder.locator('[data-testid^=agent-builder-workspace-]')).toBeVisible({ timeout: 20_000 })
  const draft = (await agents()).find(a => a.name === name)
  expect(draft?.publish_status).toBe('draft')
  expect(await (await page.request.get(`/api/data_sources/${draft.id}/connections`, { headers })).json()).toHaveLength(1)

  await discard(builder)
  for (const agent of await agents()) if (!before.includes(agent.id)) await remove(agent.id)
})

test('agent wizard: the tables step counts across connections, and a connection with none is flagged', async ({ page }) => {
  const { headers, agents } = await api(page)
  const [first, second] = await twoTableConnections(page, headers)
  test.skip(!second, 'needs two connections with tables')
  const total = first.table_count + second.table_count
  const name = `Counts ${Date.now()}`
  const builder = await openBuilder(page)
  const workspace = builder.getByTestId('agent-builder-workspace-tables')
  const detail = builder.getByTestId('agent-builder-detail-tables')
  await builder.getByTestId('agent-builder-name').fill(name)
  await pick(builder, first)
  await pick(builder, second)
  await advance(builder)
  await expect(workspace).toBeVisible({ timeout: 20_000 })
  await deselectAll(page, workspace)
  for (const n of [1, 2]) {
    await workspace.locator('input[type=checkbox]:not(:checked)').first().check()
    await expect(workspace.locator('input[type=checkbox]:checked')).toHaveCount(n)
  }
  await expect(builder.getByTestId('agent-builder-status')).toHaveText(`2 of ${total} tables`)
  await toSummary(builder)
  // A connection left with no table is flagged, by count; the review never borrows the other's.
  const draft = (await agents()).find(a => a.name === name)
  let empty = 0
  for (const connection of [first, second]) {
    const scoped = await (await page.request.get(`/api/data_sources/${draft.id}/full_schema?page=1&page_size=1&connection_filter=${connection.id}`, { headers })).json()
    if (!scoped.scoped_selected_count) empty++
  }
  if (empty) {
    await expect(detail).toHaveText('Choose tables')
    await expect(builder.getByTestId('agent-builder-not-ready')).toContainText(`${empty} connection`)
  } else {
    await expect(detail).toHaveText(`2 of ${total} tables`)
    await expect(builder.getByTestId('agent-builder-not-ready')).toHaveCount(0)
  }

  // Reopened from the review, the selector agrees; choosing everything clears the flag.
  await builder.getByTestId('agent-builder-token-tables').click()
  await expect(workspace).toContainText(`2/${total}`)
  await workspace.getByRole('button', { name: 'Select all' }).first().click()
  await expect(builder.getByTestId('agent-builder-status')).toHaveText(`${total} of ${total} tables`, { timeout: 15_000 })
  await builder.getByTestId('agent-builder-return').click()
  await expect(detail).toHaveText(`${total} of ${total} tables`)
  await expect(builder.getByTestId('agent-builder-not-ready')).toHaveCount(0)

  await discard(builder)
  await expect.poll(async () => (await agents()).some(a => a.name === name)).toBe(false)
})

test('agent wizard: a connection finishing indexing keeps the picks made meanwhile', async ({ page }) => {
  const { headers, agents } = await api(page)
  const [first, second] = await twoTableConnections(page, headers)
  test.skip(!second, 'needs two connections with tables')
  const name = `Indexing ${Date.now()}`
  // The agent's own record reports the first connection as indexing until told otherwise.
  let indexing = true
  await page.route(/\/api\/data_sources\/[0-9a-f-]{36}$/, async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    const response = await route.fetch()
    const body = await response.json()
    for (const connection of body.connections || []) {
      if (String(connection.id) === String(first.id) && indexing) connection.indexing = { status: 'running', phase: 'tables', progress_done: 1, progress_total: 2 }
    }
    await route.fulfill({ response, json: body })
  })
  const builder = await openBuilder(page)
  const workspace = builder.getByTestId('agent-builder-workspace-tables')
  await builder.getByTestId('agent-builder-name').fill(name)
  await pick(builder, first)
  await pick(builder, second)
  await advance(builder)
  await expect(workspace).toBeVisible({ timeout: 20_000 })
  await expect(builder.getByTestId('agent-builder-indexing')).toBeVisible()

  // Picks made while one connection is still being read.
  await deselectAll(page, workspace)
  const picked = workspace.locator('input[type=checkbox]:checked')
  for (const n of [1, 2]) {
    await workspace.locator('input[type=checkbox]:not(:checked)').first().check()
    await expect(picked).toHaveCount(n)
  }

  indexing = false // the first connection finishes
  await page.waitForResponse(r => /\/api\/data_sources\/[0-9a-f-]{36}$/.test(r.url()) && r.request().method() === 'GET')
  // The selector reloads for the new catalog; the two picks were saved first and are still there.
  await expect(builder.getByTestId('agent-builder-indexing')).toHaveCount(0, { timeout: 15_000 })
  await expect(picked).toHaveCount(2, { timeout: 15_000 })
  await expect(builder.getByTestId('agent-builder-status')).toContainText('2 of ')

  await page.unroute(/\/api\/data_sources\/[0-9a-f-]{36}$/)
  await discard(builder)
  await expect.poll(async () => (await agents()).some(a => a.name === name)).toBe(false)
})

test('agent wizard: the pick list says everything a connection offers, can be searched, and lists the most used first', async ({ page }) => {
  // A mail connector has files and actions; a database has only tables.
  await page.route('**/api/connections', async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    const response = await route.fetch()
    const real = await response.json()
    await route.fulfill({ response, json: [
      ...real.map((c: any) => ({ ...c, agent_count: 0 })),
      { id: '00000000-0000-4000-8000-000000000002', name: 'Plain database', type: 'postgresql', data_shape: 'tables', table_count: 12, tool_count: 0, is_active: true, agent_count: 3 },
      { id: '00000000-0000-4000-8000-000000000001', name: 'Shared mailbox', type: 'outlook_mail', data_shape: 'files', table_count: 40, tool_count: 6, is_active: true, agent_count: 9 },
    ] })
  })
  const builder = await openBuilder(page)
  const picker = builder.getByTestId('agent-builder-connections')
  const mailbox = picker.getByTestId('agent-builder-connection-00000000-0000-4000-8000-000000000001')
  const database = picker.getByTestId('agent-builder-connection-00000000-0000-4000-8000-000000000002')
  // The list opens from the field, under "Most used".
  await builder.getByTestId('agent-builder-connection-search').click()
  await expect(builder.getByTestId('agent-builder-connection-list')).toContainText('Most used')
  // Used by the most agents: first, then the next, whatever order they arrived in.
  await expect(rows(builder).nth(0)).toContainText('Shared mailbox')
  await expect(rows(builder).nth(1)).toContainText('Plain database')
  // Each row says everything the connection offers.
  await expect(picker.getByTestId('agent-builder-offers-00000000-0000-4000-8000-000000000001')).toHaveText(/40 .+ · 6 tools/)
  await expect(picker.getByTestId('agent-builder-offers-00000000-0000-4000-8000-000000000002')).toHaveText(/^12 tables$/)

  // Search narrows the list; a miss says so.
  const search = builder.getByTestId('agent-builder-connection-search')
  await search.fill('mailbox')
  await expect(mailbox).toBeVisible()
  await expect(database).toHaveCount(0)
  await search.fill('no such connection')
  await expect(builder.getByTestId('agent-builder-connection-empty')).toBeVisible()
  await search.fill('')
  await expect(database).toBeVisible()
  // Ticking adds a chip to the field.
  await database.click()
  await expect(builder.getByTestId('agent-builder-picked-00000000-0000-4000-8000-000000000002')).toContainText('Plain database')
  await builder.getByTestId('agent-builder-picked-00000000-0000-4000-8000-000000000002').getByRole('button').click()

  // Escape closes the list first; the wizard, untouched again, closes on the next one.
  await search.click()
  await page.keyboard.press('Escape')
  await expect(builder.getByTestId('agent-builder-connection-list')).toHaveCount(0)
  await page.keyboard.press('Escape')
  await expect(builder).toHaveCount(0)
})

test('agent wizard: Edit from the summary ends with Done, straight back to the summary', async ({ page }) => {
  const { headers, agents } = await api(page)
  const [first] = await twoTableConnections(page, headers)
  test.skip(!first, 'needs a connection with tables')
  const name = `Round trip ${Date.now()}`
  const builder = await openBuilder(page)
  const workspace = builder.getByTestId('agent-builder-workspace-tables')
  const detail = builder.getByTestId('agent-builder-detail-tables')
  await builder.getByTestId('agent-builder-name').fill(name)
  await pick(builder, first)
  await advance(builder)
  await expect(workspace).toBeVisible({ timeout: 20_000 })
  await deselectAll(page, workspace)
  // The first walkthrough uses Next.
  await expect(next(builder)).toBeVisible()
  await expect(builder.getByTestId('agent-builder-return')).toHaveCount(0)
  await toSummary(builder)
  await expect(detail).toHaveText('Choose tables')

  // From the summary: Done, not Next, and it lands on the summary again.
  await builder.getByTestId('agent-builder-token-tables').click()
  await expect(workspace).toBeVisible()
  await expect(next(builder)).toHaveCount(0)
  await workspace.locator('input[type=checkbox]:not(:checked)').first().check()
  await builder.getByTestId('agent-builder-return').click()
  await expect(summary(builder)).toBeVisible()
  await expect(detail).toHaveText(`1 of ${first.table_count} tables`)

  // Instructions opened from the summary come back the same way.
  await builder.getByTestId('agent-builder-token-instructions').click()
  await expect(builder.getByTestId('agent-builder-instructions-list')).toBeVisible()
  await builder.getByTestId('agent-builder-return').click()
  await expect(summary(builder)).toBeVisible()

  await discard(builder)
  await expect.poll(async () => (await agents()).some(a => a.name === name)).toBe(false)
})

test('agent wizard: the summary says when a connection has no tables chosen', async ({ page }) => {
  const { headers, agents, remove } = await api(page)
  const [first] = await twoTableConnections(page, headers)
  test.skip(!first, 'needs a connection with tables')
  const name = `Readiness ${Date.now()}`
  let builder = await openBuilder(page)
  const workspace = builder.getByTestId('agent-builder-workspace-tables')
  await builder.getByTestId('agent-builder-name').fill(name)
  await pick(builder, first)
  await advance(builder)
  await expect(workspace).toBeVisible({ timeout: 20_000 })
  await deselectAll(page, workspace)
  await toSummary(builder)

  // Not ready: the connection's row says so, the footer counts it, and both lead to the fix.
  const warning = builder.getByTestId('agent-builder-not-ready')
  await expect(builder.getByTestId('agent-builder-ready')).toHaveCount(0)
  await expect(warning).toContainText('1 connection has no tables yet')
  await expect(builder.getByTestId('agent-builder-detail-tables')).toHaveText('Choose tables')
  await expect(builder.getByTestId('agent-builder-token-tables')).toHaveText('Add')
  await builder.getByTestId('agent-builder-choose-tables').click()
  await expect(workspace).toBeVisible()
  await workspace.locator('input[type=checkbox]:not(:checked)').first().check()
  await builder.getByTestId('agent-builder-return').click()
  await expect(builder.getByTestId('agent-builder-ready')).toBeVisible()
  await expect(warning).toHaveCount(0)
  await discard(builder)
  await expect.poll(async () => (await agents()).some(a => a.name === name)).toBe(false)

  // An agent with no connection at all is intentional: it is ready, and can be created.
  let id = ''
  try {
    builder = await openBuilder(page)
    await builder.getByTestId('agent-builder-name').fill(name)
    await toSummary(builder)
    await expect(builder.getByTestId('agent-builder-ready')).toBeVisible()
    await createAndOpen(page, builder)
    id = page.url().split('/agents/')[1].split(/[?#/]/)[0]
  } finally {
    if (id) await remove(id)
  }
})

test('agent wizard: the first instruction is written inline and saved by Next', async ({ page }) => {
  const { headers, remove } = await api(page)
  const name = `Inline ${Date.now()}`
  let id = ''
  try {
    const builder = await openBuilder(page)
    const list = builder.getByTestId('agent-builder-instructions-list')
    const inline = builder.getByTestId('agent-builder-first-instruction')
    await builder.getByTestId('agent-builder-name').fill(name)
    await advance(builder)
    // No extra screen: type the rule and continue.
    await inline.fill('Weeks start on Monday.')
    await advance(builder)
    await expect(builder.getByTestId('agent-builder-detail-instructions')).toContainText('1')

    // Back on the step it is listed, and the inline box has made way for the list.
    await builder.getByTestId('agent-builder-token-instructions').click()
    await expect(list.locator('[role=tab][data-testid^=agent-builder-instruction-]')).toHaveCount(1)
    await expect(inline).toHaveCount(0)
    await builder.getByTestId('agent-builder-return').click()
    await createAndOpen(page, builder)
    id = page.url().split('/agents/')[1].split(/[?#/]/)[0]
    const instructions = await (await page.request.get(`/api/instructions?data_source_ids=${id}&include_global=false&include_drafts=true&limit=20`, { headers })).json()
    expect(instructions.items.map((i: any) => [i.text, i.status])).toEqual([['Weeks start on Monday.', 'published']])
  } finally {
    if (id) await remove(id)
  }

  // "Add" starts another one, and the first is kept.
  const builder = await openBuilder(page)
  await advance(builder)
  const list = builder.getByTestId('agent-builder-instructions-list')
  await builder.getByTestId('agent-builder-first-instruction').fill('First rule.')
  await builder.getByTestId('agent-builder-prev').click()
  await expect(progress(builder)).toHaveText('1 of 3')
  await advance(builder)
  await builder.getByTestId('agent-builder-add-instruction').click()
  await builder.getByTestId('agent-builder-first-instruction').fill('Second rule.')
  await advance(builder)
  await expect(builder.getByTestId('agent-builder-detail-instructions')).toContainText('2')
  await builder.getByTestId('agent-builder-token-instructions').click()
  await expect(list.locator('[role=tab][data-testid^=agent-builder-instruction-]')).toHaveCount(2)
  await discard(builder)
})

for (const edition of [
  { label: 'without the groups entitlement (Community)', license: { licensed: false, tier: 'community', features: [] }, placeholder: 'Add people', asksForGroups: false },
  { label: 'with the groups entitlement', license: { licensed: true, tier: 'enterprise', features: ['custom_roles'] }, placeholder: 'Add people or groups', asksForGroups: true },
]) {
  test(`agent wizard: sharing ${edition.label}`, async ({ page }) => {
    // The license decides. Without the entitlement the groups endpoint answers
    // 402, so it must not be asked for and groups must not be promised.
    await page.route('**/api/license', route => route.fulfill({ json: edition.license }))
    const groupRequests: string[] = []
    await page.route(/\/api\/organizations\/[^/]+\/groups(\?.*)?$/, (route) => {
      groupRequests.push(route.request().url())
      return edition.asksForGroups
        ? route.fulfill({ json: [{ id: '00000000-0000-4000-8000-0000000000aa', name: 'Analysts', member_count: 3 }] })
        : route.fulfill({ status: 402, contentType: 'application/json', body: '{"detail":"Upgrade required"}' })
    })
    const builder = await openBuilder(page)
    await toSummary(builder)
    // The Access chip opens the list. "Everyone" and people are offered either way.
    await builder.getByTestId('agent-builder-access').click()
    const search = builder.getByTestId('agent-builder-invite-search')
    await expect(search).toHaveAttribute('placeholder', edition.placeholder)
    await expect(search).toBeFocused()
    await expect(builder.getByTestId('agent-builder-person-everyone')).toBeVisible()
    await expect(builder.locator('[data-testid^=agent-builder-person-]').nth(2)).toBeVisible()
    await search.fill('Analysts')
    if (edition.asksForGroups) {
      await expect(builder.getByTestId('agent-builder-person-00000000-0000-4000-8000-0000000000aa')).toBeVisible()
      expect(groupRequests.length).toBeGreaterThan(0)
    } else {
      await expect(builder.locator('[data-testid^=agent-builder-person-]')).toHaveCount(0)
      expect(groupRequests).toEqual([])
    }
    await search.fill('')
    // Escape closes the list first; the wizard, untouched, closes on the next one.
    await page.keyboard.press('Escape')
    await expect(builder.getByTestId('agent-builder-share-options')).toHaveCount(0)
    await expect(builder).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(builder).toHaveCount(0)
  })
}

test('agent wizard: every step says what it is for, and the summary lists what the agent has', async ({ page }) => {
  const builder = await openBuilder(page)
  const heading = builder.getByTestId('agent-builder-heading')
  const sub = builder.getByTestId('agent-builder-title')
  await expect(heading).toHaveText('Create agent')
  await expect(sub).toHaveText('Name it and choose what it works with.')
  await expect(page.locator('label[for=agent-builder-name]')).toHaveText('Name')
  await expect(builder.getByTestId('agent-builder-name')).toBeFocused()
  await builder.getByTestId('agent-builder-name').fill('Helper')
  // Cmd/Ctrl + Enter is the forward button.
  await page.keyboard.press('Control+Enter')
  // After step 1 the header is the agent; the line under it says where you are.
  await expect(heading).toHaveText('Helper')
  await expect(sub).toHaveText('Instructions · How it should think about your data.')
  await advance(builder)
  await expect(heading).toHaveText('Helper')
  await expect(sub).toHaveText('Ready to create.')
  // Nothing picked: no Tables, Tools or Files rows, only Instructions and who can use it.
  const review = summary(builder)
  await expect(review.getByTestId('agent-builder-line-instructions')).toContainText('no instructions yet')
  await expect(review.getByTestId('agent-builder-line-tables')).toHaveCount(0)
  await expect(review.getByTestId('agent-builder-line-tools')).toHaveCount(0)
  await expect(builder.getByTestId('agent-builder-access')).toHaveText('Only me')
  await discard(builder)
})

test('agent wizard: a small catalog starts with every table ticked, so Continue is enough', async ({ page }) => {
  const { headers, agents } = await api(page)
  const small = (await twoTableConnections(page, headers)).find(c => c.table_count <= 200)
  test.skip(!small, 'needs a connection with at most 200 tables')
  const name = `Ready made ${Date.now()}`
  const builder = await openBuilder(page)
  const workspace = builder.getByTestId('agent-builder-workspace-tables')
  await builder.getByTestId('agent-builder-name').fill(name)
  await pick(builder, small)
  await advance(builder)
  await expect(workspace).toBeVisible({ timeout: 20_000 })
  // Nothing to do on this step: all of them are ticked already.
  await expect(builder.getByTestId('agent-builder-status')).toHaveText(`${small.table_count} of ${small.table_count} tables`, { timeout: 15_000 })
  await toSummary(builder)
  await expect(builder.getByTestId('agent-builder-detail-tables')).toHaveText(`${small.table_count} of ${small.table_count} tables`)
  await expect(builder.getByTestId('agent-builder-not-ready')).toHaveCount(0)
  // Continue saved them: the draft really has them.
  const draft = (await agents()).find(a => a.name === name)
  const schema = await (await page.request.get(`/api/data_sources/${draft.id}/full_schema?page=1&page_size=1`, { headers })).json()
  expect(schema.selected_count).toBe(small.table_count)
  await discard(builder)
  await expect.poll(async () => (await agents()).some(a => a.name === name)).toBe(false)
})

test('agent wizard: a first agent is celebrated and waits for a choice; later ones just open', async ({ page }) => {
  const { headers, agents, remove } = await api(page)
  const me = (await (await page.request.get('/api/users/whoami', { headers })).json()).id
  const state: { mode: 'real' | 'none' | 'one' } = { mode: 'real' }
  await pretendOwnedAgents(page, me, state)
  const name = `First ${Date.now()}`
  const made: string[] = []
  const idOf = async (n: string) => (await agents()).find(a => a.name === n)?.id as string
  try {
    // First agent, "Ask a question": a new report with the agent selected.
    let builder = await openBuilder(page)
    await builder.getByTestId('agent-builder-name').fill(name)
    await toSummary(builder)
    state.mode = 'none'
    await create(builder).click()
    const mark = builder.getByTestId('agent-builder-done-mark')
    await expect(mark).toHaveAttribute('data-first', 'true', { timeout: 20_000 })
    state.mode = 'real'
    await expect(builder.getByTestId('agent-builder-done-name')).toHaveText(name)
    await expect(mark).toContainText('Your first agent is ready.')
    await expect(builder.getByTestId('agent-builder-confetti')).toBeAttached()
    // It does not move on by itself.
    await page.waitForTimeout(2500)
    await expect(mark).toBeVisible()
    expect(page.url()).toMatch(/\/agents\/?$/)
    made.push(await idOf(name))
    await builder.getByTestId('agent-builder-ask').click()
    await expect(page).toHaveURL(new RegExp(`/reports/new\\?agents=${made[0]}`), { timeout: 20_000 })

    // First agent, closed with Escape: it exists, and the person stays on the list.
    builder = await openBuilder(page)
    await builder.getByTestId('agent-builder-name').fill(`${name} b`)
    await toSummary(builder)
    state.mode = 'none'
    await create(builder).click()
    await expect(builder.getByTestId('agent-builder-done-mark')).toHaveAttribute('data-first', 'true', { timeout: 20_000 })
    state.mode = 'real'
    made.push(await idOf(`${name} b`))
    await page.keyboard.press('Escape')
    await expect(builder).toHaveCount(0)
    expect(page.url()).toMatch(/\/agents\/?$/)
    expect(made[1]).toBeTruthy()

    // Not a first agent: no confetti, no buttons, and it opens by itself.
    builder = await openBuilder(page)
    await builder.getByTestId('agent-builder-name').fill(`${name} c`)
    await toSummary(builder)
    state.mode = 'one'
    await create(builder).click()
    await expect(builder.getByTestId('agent-builder-done-mark')).toHaveAttribute('data-first', 'false', { timeout: 20_000 })
    state.mode = 'real'
    await expect(builder.getByTestId('agent-builder-confetti')).toHaveCount(0)
    await expect(builder.getByTestId('agent-builder-ask')).toHaveCount(0)
    await expect(page).toHaveURL(/\/agents\/[0-9a-f-]{36}/, { timeout: 20_000 })
    made.push(page.url().split('/agents/')[1].split(/[?#/]/)[0])
  } finally {
    for (const id of made) if (id) await remove(id)
  }
})

test('agent wizard: files are not a step; "Upload files" opens them and Done comes back', async ({ page }) => {
  const { agents } = await api(page)
  const name = `With files ${Date.now()}`
  const builder = await openBuilder(page)
  const files = builder.getByTestId('agent-builder-workspace-files')
  await builder.getByTestId('agent-builder-name').fill(name)
  // Both ways to add something sit under the Connections field, not inside its list.
  await expect(builder.getByTestId('agent-builder-connect-new')).toBeVisible()
  await expect(builder.getByTestId('agent-builder-connection-list')).toHaveCount(0)
  await builder.getByTestId('agent-builder-upload').click()
  // Files need an agent to attach to: the draft exists now, and this is a visit with Done.
  await expect(files).toBeVisible({ timeout: 20_000 })
  await expect(builder.getByTestId('agent-builder-heading')).toHaveText(name)
  await expect(next(builder)).toHaveCount(0)
  expect((await agents()).find(a => a.name === name)?.publish_status).toBe('draft')
  await builder.getByTestId('agent-builder-return').click()
  await expect(builder.getByTestId('agent-builder-heading')).toHaveText('Create agent')
  // Still three steps: files did not add one.
  await expect(progress(builder)).toHaveText('1 of 3')
  await advance(builder)
  await expect(builder.getByTestId('agent-builder-instructions-list')).toBeVisible()
  await discard(builder)
  await expect.poll(async () => (await agents()).some(a => a.name === name)).toBe(false)
})

test('agent wizard: the agent\'s icon can be changed from the header, and Escape there only closes the picker', async ({ page }) => {
  const { headers, agents } = await api(page)
  const connections = await (await page.request.get('/api/connections', { headers })).json()
  test.skip(!connections.length, 'needs a connection')
  const name = `Iconic ${Date.now()}`
  const builder = await openBuilder(page)
  await builder.getByTestId('agent-builder-name').fill(name)
  await pick(builder, connections[0])
  await advance(builder)
  const icon = builder.getByTestId('agent-builder-icon')
  await icon.getByRole('button').first().click()
  await expect(page.getByText('Pick an emoji')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByText('Pick an emoji')).toHaveCount(0)
  await expect(builder.getByTestId('agent-builder-discard')).toHaveCount(0)
  await expect(builder).toBeVisible()
  await icon.getByRole('button').first().click()
  await page.getByRole('button', { name: '🎯' }).click()
  const draft = (await agents()).find(a => a.name === name)
  await expect.poll(async () => (await (await page.request.get(`/api/data_sources/${draft.id}`, { headers })).json()).icon).toBe('emoji:🎯')
  await discard(builder)
  await expect.poll(async () => (await agents()).some(a => a.name === name)).toBe(false)
})
