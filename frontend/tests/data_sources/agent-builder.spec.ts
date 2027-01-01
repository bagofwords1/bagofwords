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

    // Typing again clears the complaint; nothing was added, so Escape just closes.
    await builder.getByTestId('agent-builder-name').fill(`${name} 2`)
    await expect(builder.getByTestId('agent-builder-name-error')).toHaveCount(0)
    await page.keyboard.press('Escape')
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
  await builder.locator('[data-testid^=agent-builder-connection-]').first().click()
  await expect(builder.locator('[data-testid^=agent-builder-line-]').first()).toBeVisible({ timeout: 20_000 })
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
