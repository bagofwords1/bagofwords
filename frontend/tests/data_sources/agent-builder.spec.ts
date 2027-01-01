import { expect, test } from '../fixtures/feature-test'

/**
 * The "New agent" builder: the agent written as a sentence on one side, one
 * workspace on the other. These cover what must hold whatever data is
 * connected: naming, refusing a taken name, and never leaving an agent behind
 * when the user backs out.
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

test('agent builder: an agent can be created from a name and an instruction alone', async ({ page }) => {
  const { headers, agents, remove } = await api(page)
  const name = `Policy helper ${Date.now()}`
  let id = ''
  try {
    const builder = await openBuilder(page)
    const create = builder.getByTestId('agent-builder-primary')
    // No name, no agent.
    await expect(create).toBeDisabled()
    await builder.getByTestId('agent-builder-name').fill('   ')
    await expect(create).toBeDisabled()
    await builder.getByTestId('agent-builder-name').fill(name)
    await expect(create).toBeEnabled()

    // Nothing to learn from yet, so AI is not offered as if it could run.
    await builder.getByTestId('agent-builder-token-instructions').click()
    await expect(builder.getByTestId('agent-builder-learn')).toBeDisabled()

    // An instruction still open in the editor is saved by "Create agent".
    await builder.getByTestId('agent-builder-add-instruction').click()
    await builder.getByTestId('agent-builder-instruction-title').fill('Travel policy')
    await builder.getByTestId('agent-builder-instruction-editor').locator('[contenteditable=true]').click()
    await page.keyboard.type('Answer from the travel policy. If it is not covered, say so.')
    await expect(builder.getByTestId('agent-builder-token-count')).toContainText('tokens')
    await create.click()

    await expect(page).toHaveURL(/\/agents\/[0-9a-f-]{36}/, { timeout: 20_000 })
    id = page.url().split('/agents/')[1].split(/[?#/]/)[0]
    const agent = await (await page.request.get(`/api/data_sources/${id}`, { headers })).json()
    expect(agent.name).toBe(name)
    expect(agent.publish_status).toBe('published')
    const instructions = await (await page.request.get(`/api/instructions?data_source_ids=${id}&include_global=false&include_drafts=true&limit=20`, { headers })).json()
    expect(instructions.items.map((i: any) => [i.title, i.status])).toEqual([['Travel policy', 'published']])
    expect((await agents()).filter(a => a.name === name)).toHaveLength(1)
  } finally {
    if (id) await remove(id)
  }
})

test('agent builder: a taken name is refused inline and creates nothing', async ({ page }) => {
  const { headers, agents, remove } = await api(page)
  const name = `Taken ${Date.now()}`
  const made = await page.request.post('/api/data_sources', { headers, data: { name, connection_ids: [] } })
  expect(made.ok(), await made.text()).toBeTruthy()
  const existing = (await made.json()).id
  try {
    const builder = await openBuilder(page)
    await builder.getByTestId('agent-builder-name').fill(name)
    await builder.getByTestId('agent-builder-primary').click()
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

test('agent builder: backing out after adding data asks first and leaves no agent behind', async ({ page }) => {
  const { headers, agents } = await api(page)
  const connections = await (await page.request.get('/api/connections', { headers })).json()
  test.skip(!connections.some((c: any) => c.data_shape === 'tables' || (c.table_count || 0) > 0), 'needs a connection with tables')
  const name = `Scratch ${Date.now()}`
  const builder = await openBuilder(page)
  await builder.getByTestId('agent-builder-name').fill(name)
  // Adding data brings the agent into being as a draft: the table picker needs one.
  await builder.locator('[role=checkbox][data-testid^=agent-builder-connection-]').first().click()
  await expect(builder.locator('[data-testid^=agent-builder-workspace-]').first()).toBeVisible({ timeout: 20_000 })
  await expect.poll(async () => (await agents()).find(a => a.name === name)?.publish_status).toBe('draft')

  // Escape, a click outside and the X all ask; "Keep editing" changes nothing.
  await page.keyboard.press('Escape')
  await expect(builder.getByTestId('agent-builder-discard')).toBeVisible()
  await builder.getByTestId('agent-builder-discard-keep').click()
  await expect(builder.getByTestId('agent-builder-name')).toHaveValue(name)

  await builder.getByTestId('agent-builder-close').click()
  await builder.getByTestId('agent-builder-discard-confirm').click()
  await expect(builder).toHaveCount(0)
  await expect.poll(async () => (await agents()).some(a => a.name === name)).toBe(false)
})

test('agent builder: one close guard for the X, Escape and a click outside', async ({ page }) => {
  const { agents } = await api(page)
  const before = (await agents()).length
  const name = `Guarded ${Date.now()}`

  // Untouched: every way out closes at once.
  let builder = await openBuilder(page)
  await page.keyboard.press('Escape')
  await expect(builder).toHaveCount(0)
  builder = await openBuilder(page)
  await builder.getByTestId('agent-builder-close').click()
  await expect(builder).toHaveCount(0)

  // A typed name: all three ask, and "Keep editing" keeps the name and the workspace.
  builder = await openBuilder(page)
  const nameInput = builder.getByTestId('agent-builder-name')
  const prompt = builder.getByTestId('agent-builder-discard')
  await nameInput.fill(name)
  await builder.getByTestId('agent-builder-token-instructions').click()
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
    await expect(builder.getByTestId('agent-builder-instructions')).toBeVisible()
  }

  // An instruction being written, with no name at all, is guarded too.
  await nameInput.fill('')
  await builder.getByTestId('agent-builder-add-instruction').click()
  await builder.getByTestId('agent-builder-instruction-editor').locator('[contenteditable=true]').click()
  await page.keyboard.type('Half a thought')
  await builder.getByTestId('agent-builder-close').click()
  await expect(prompt).toBeVisible()
  await builder.getByTestId('agent-builder-discard-keep').click()
  await expect(builder.getByTestId('agent-builder-instruction-editor')).toContainText('Half a thought')

  // Explicit discard closes; nothing was ever created.
  await builder.getByTestId('agent-builder-close').click()
  await builder.getByTestId('agent-builder-discard-confirm').click()
  await expect(builder).toHaveCount(0)
  expect((await agents()).length).toBe(before)
})

test('agent builder: closing while the draft is still being created cleans it up', async ({ page }) => {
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
  await builder.locator('[role=checkbox][data-testid^=agent-builder-connection-]').first().click()
  await page.keyboard.press('Escape')
  await builder.getByTestId('agent-builder-discard-confirm').click()
  // The builder waits for the draft's id, deletes it, then closes.
  await expect(builder).toHaveCount(0, { timeout: 20_000 })
  await expect.poll(async () => (await agents()).some(a => a.name === name)).toBe(false)
})

test('agent builder: the builder stays open when the draft cannot be deleted', async ({ page }) => {
  const { headers, agents, remove } = await api(page)
  const connections = await (await page.request.get('/api/connections', { headers })).json()
  test.skip(!connections.length, 'needs a connection')
  const name = `Sticky ${Date.now()}`
  const builder = await openBuilder(page)
  await builder.getByTestId('agent-builder-name').fill(name)
  await builder.locator('[role=checkbox][data-testid^=agent-builder-connection-]').first().click()
  await expect(builder.locator('[data-testid^=agent-builder-workspace-]').first()).toBeVisible({ timeout: 20_000 })
  await page.route('**/api/data_sources/*', route => route.request().method() === 'DELETE'
    ? route.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"Temporarily unavailable"}' })
    : route.continue())
  await builder.getByTestId('agent-builder-close').click()
  await builder.getByTestId('agent-builder-discard-confirm').click()
  await expect(builder.getByTestId('agent-builder-discard')).toHaveCount(0)
  await expect(builder).toBeVisible()
  await expect(builder.getByTestId('agent-builder-name')).toHaveValue(name)
  await page.unroute('**/api/data_sources/*')
  const draft = (await agents()).find(a => a.name === name)
  expect(draft?.publish_status).toBe('draft')
  await remove(draft.id)
})

test('agent builder: Create saves an instruction written in another workspace', async ({ page }) => {
  const { headers, remove } = await api(page)
  const name = `Elsewhere ${Date.now()}`
  let id = ''
  try {
    const builder = await openBuilder(page)
    await builder.getByTestId('agent-builder-name').fill(name)
    await builder.getByTestId('agent-builder-token-instructions').click()
    await builder.getByTestId('agent-builder-add-instruction').click()
    await builder.getByTestId('agent-builder-instruction-title').fill('Written then left')
    await builder.getByTestId('agent-builder-instruction-editor').locator('[contenteditable=true]').click()
    await page.keyboard.type('Round money to whole dollars.')
    // Leave the instructions workspace without saving, then create at once:
    // the editor is not on screen when Create runs.
    await builder.getByTestId('agent-builder-add').click()
    await builder.getByTestId('agent-builder-primary').click()
    await expect(page).toHaveURL(/\/agents\/[0-9a-f-]{36}/, { timeout: 20_000 })
    id = page.url().split('/agents/')[1].split(/[?#/]/)[0]
    const instructions = await (await page.request.get(`/api/instructions?data_source_ids=${id}&include_global=false&include_drafts=true&limit=20`, { headers })).json()
    expect(instructions.items.map((i: any) => [i.title, i.text, i.status])).toEqual([['Written then left', 'Round money to whole dollars.', 'published']])
  } finally {
    if (id) await remove(id)
  }
})

test('agent builder: installing a sample keeps the agent being built', async ({ page }) => {
  const { headers, agents, remove } = await api(page)
  const demos = await (await page.request.get('/api/data_sources/demos', { headers })).json()
  const demo = (demos as any[]).find(d => !d.installed)
  test.skip(!demo, 'needs a sample database that is not installed yet')
  const name = `Keeps work ${Date.now()}`
  const before = (await agents()).map(a => a.id)
  const builder = await openBuilder(page)
  await builder.getByTestId('agent-builder-name').fill(name)
  await builder.getByTestId('agent-builder-token-instructions').click()
  await builder.getByTestId('agent-builder-add-instruction').click()
  await builder.getByTestId('agent-builder-instruction-title').fill('Kept')
  await builder.getByTestId('agent-builder-instruction-editor').locator('[contenteditable=true]').click()
  await page.keyboard.type('This instruction must survive the sample install.')
  await builder.getByTestId('agent-builder-instruction-save').click()
  await expect.poll(async () => (await agents()).find(a => a.name === name)?.publish_status).toBe('draft')
  const draftId = (await agents()).find(a => a.name === name).id

  await builder.getByTestId('agent-builder-add').click()
  await builder.getByTestId('agent-builder-connect-new').click()
  await page.getByTestId(`add-connection-demo-${demo.id}`).click()

  // Still in the builder, same draft, instruction intact, and the sample's
  // connection is now one of its lines.
  await expect(builder.locator('[data-testid^="agent-builder-token-tables:"]').first()).toBeVisible({ timeout: 40_000 })
  await expect(builder.getByTestId('agent-builder-name')).toHaveValue(name)
  expect((await agents()).find(a => a.id === draftId)?.publish_status).toBe('draft')
  const instructions = await (await page.request.get(`/api/instructions?data_source_ids=${draftId}&include_global=false&include_drafts=true&limit=20`, { headers })).json()
  expect(instructions.items.map((i: any) => i.title)).toEqual(['Kept'])
  const linked = await (await page.request.get(`/api/data_sources/${draftId}/connections`, { headers })).json()
  expect(linked).toHaveLength(1)

  await builder.getByTestId('agent-builder-close').click()
  await builder.getByTestId('agent-builder-discard-confirm').click()
  await expect(builder).toHaveCount(0)
  for (const agent of await agents()) if (!before.includes(agent.id)) await remove(agent.id)
})

/** "Deselect all" loads the whole catalog before it applies: let that land before picking rows. */
async function deselectAll(page: any, workspace: any) {
  await workspace.getByRole('button', { name: 'Deselect all' }).first().click()
  await page.waitForTimeout(1500)
}

/** Two connections with tables, picked from what the organization has. */
async function twoTableConnections(page: any, headers: any) {
  const connections = await (await page.request.get('/api/connections', { headers })).json()
  return (connections as any[]).filter(c => (c.table_count || 0) >= 3 && ['tables', 'objects', undefined, null].includes(c.data_shape)).slice(0, 2)
}

test('agent builder: each connection counts its own tables', async ({ page }) => {
  const { headers, agents } = await api(page)
  const [first, second] = await twoTableConnections(page, headers)
  test.skip(!second, 'needs two connections with tables')
  const name = `Counts ${Date.now()}`
  const builder = await openBuilder(page)
  const workspace = builder.getByTestId('agent-builder-workspace-tables')
  const token = (c: any) => builder.getByTestId(`agent-builder-token-tables:${c.id}`)
  // Each pick shows in the sentence before the next one is made.
  const pickFirst = async (connection: any, n: number) => {
    await expect(workspace).toBeVisible({ timeout: 20_000 })
    await deselectAll(page, workspace)
    await expect(token(connection)).toHaveText(/choose tables/i)
    for (let i = 0; i < n; i++) {
      // The list can re-sort as picks change, so take a row that is not picked yet.
      await workspace.locator('input[type=checkbox]:not(:checked)').first().check()
      await expect(token(connection)).toContainText(String(i + 1))
    }
  }
  await builder.getByTestId('agent-builder-name').fill(name)
  await builder.getByTestId(`agent-builder-connection-${first.id}`).click()
  await pickFirst(first, 2)
  await builder.getByTestId('agent-builder-add').click()
  await builder.getByTestId(`agent-builder-connection-${second.id}`).click()
  await pickFirst(second, 3)
  await expect(token(first)).toContainText('2')
  await expect(token(second)).toContainText('3')

  // After saving and reloading each line from the server: still 2 and 3, never 5.
  await builder.getByTestId('agent-builder-token-instructions').click()
  await token(first).click()
  await expect(workspace).toContainText(`2/${first.table_count}`)
  await expect(token(first)).toContainText('2')
  await token(second).click()
  await expect(workspace).toContainText(`3/${second.table_count}`)
  await expect(token(second)).toContainText('3')
  await expect(token(first)).toContainText('2')

  // A connection with nothing selected says so instead of borrowing the other's count.
  await deselectAll(page, workspace)
  await builder.getByTestId('agent-builder-token-instructions').click()
  await expect(token(second)).toHaveText(/choose tables/i)
  await expect(token(first)).toContainText('2')

  await builder.getByTestId('agent-builder-close').click()
  await builder.getByTestId('agent-builder-discard-confirm').click()
  await expect(builder).toHaveCount(0)
  await expect.poll(async () => (await agents()).some(a => a.name === name)).toBe(false)
})

test('agent builder: one connection finishing indexing leaves another connection\'s unsaved picks alone', async ({ page }) => {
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
  await builder.getByTestId(`agent-builder-connection-${first.id}`).click()
  await expect(workspace).toBeVisible({ timeout: 20_000 })
  await builder.getByTestId('agent-builder-add').click()
  await builder.getByTestId(`agent-builder-connection-${second.id}`).click()
  await expect(workspace).toBeVisible({ timeout: 20_000 })

  // Unsaved picks on the second connection while the first is indexing.
  await deselectAll(page, workspace)
  const secondToken = builder.getByTestId(`agent-builder-token-tables:${second.id}`)
  const picked = workspace.locator('input[type=checkbox]:checked')
  await expect(secondToken).toHaveText(/choose tables/i)
  for (const n of [1, 2]) {
    // The list can re-sort as picks change, so take a row that is not picked yet.
    await workspace.locator('input[type=checkbox]:not(:checked)').first().check()
    await expect(secondToken).toContainText(String(n))
  }
  await expect(workspace).toContainText('Unsaved changes')
  await workspace.evaluate(el => { (el as any).dataset.mounted = 'original' })

  indexing = false // the first connection finishes
  await page.waitForResponse(r => /\/api\/data_sources\/[0-9a-f-]{36}$/.test(r.url()) && r.request().method() === 'GET')
  await page.waitForTimeout(1500)

  // Same selector instance, same picks: nothing was remounted or reset.
  await expect(workspace).toHaveAttribute('data-mounted', 'original')
  await expect(picked).toHaveCount(2)
  await expect(workspace).toContainText('Unsaved changes')
  await expect(secondToken).toContainText('2')

  await page.unroute(/\/api\/data_sources\/[0-9a-f-]{36}$/)
  await builder.getByTestId('agent-builder-close').click()
  await builder.getByTestId('agent-builder-discard-confirm').click()
  await expect(builder).toHaveCount(0)
  await expect.poll(async () => (await agents()).some(a => a.name === name)).toBe(false)
})

test('agent builder: a connection that is several things is listed under each', async ({ page }) => {
  // A mail connector has files and actions; a database has only tables.
  await page.route('**/api/connections', async (route) => {
    if (route.request().method() !== 'GET') return route.continue()
    const response = await route.fetch()
    const real = await response.json()
    // First in the list: the picker shows 40 at a time, and an organization can have more.
    await route.fulfill({ response, json: [
      { id: '00000000-0000-4000-8000-000000000001', name: 'Shared mailbox', type: 'outlook_mail', data_shape: 'files', table_count: 40, tool_count: 6, is_active: true },
      { id: '00000000-0000-4000-8000-000000000002', name: 'Plain database', type: 'postgresql', data_shape: 'tables', table_count: 12, tool_count: 0, is_active: true },
      ...real,
    ] })
  })
  const builder = await openBuilder(page)
  const picker = builder.getByTestId('agent-builder-connections')
  const mailbox = picker.getByTestId('agent-builder-connection-00000000-0000-4000-8000-000000000001')
  const database = picker.getByTestId('agent-builder-connection-00000000-0000-4000-8000-000000000002')
  await expect(mailbox).toBeVisible()
  // Its row says everything it offers.
  await expect(picker.getByTestId('agent-builder-offers-00000000-0000-4000-8000-000000000001')).toHaveText(/40 .+ · 6 tools/)
  await expect(picker.getByTestId('agent-builder-offers-00000000-0000-4000-8000-000000000002')).toHaveText(/^12 tables$/)

  // It is under Tools and under Files; the plain database is under neither.
  await picker.getByRole('button', { name: /^Tools/ }).click()
  await expect(mailbox).toBeVisible()
  await expect(database).toHaveCount(0)
  await picker.getByRole('button', { name: /^Files/ }).click()
  await expect(mailbox).toBeVisible()
  await expect(database).toHaveCount(0)
  await picker.getByRole('button', { name: /^Databases/ }).click()
  await expect(database).toBeVisible()
  await expect(mailbox).toHaveCount(0)

  await page.keyboard.press('Escape')
  await expect(builder).toHaveCount(0)
})
