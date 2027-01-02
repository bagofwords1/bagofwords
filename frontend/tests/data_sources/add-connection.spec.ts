import { expect, test } from '../fixtures/feature-test'

/**
 * Adding a connection: the catalog, what a connection is (About), its form,
 * and the setup screen that says what was found.
 *
 * The catalog and the form schemas are the real ones. The calls that would
 * reach a third party (the connection check, saving, indexing, listing tools)
 * are answered here, so each state of the flow can be held still and the run
 * needs no database or account of its own.
 */

async function openAdd(page: any) {
  await page.goto('/agents')
  await page.getByTestId('explorer-add-connection').click({ timeout: 30_000 })
  const card = page.getByTestId('add-connection-card')
  await expect(card).toBeVisible()
  await expect(card.locator('[data-testid^=add-connection-tile-]').first()).toBeVisible({ timeout: 20_000 })
  return card
}

async function pick(card: any, title: string) {
  await card.getByPlaceholder(/search/i).fill(title)
  await card.locator('[data-testid^=add-connection-tile-]').filter({ hasText: title }).first().click()
  await expect(card.getByTestId('connection-about')).toBeVisible()
}

async function fillPostgres(card: any) {
  await card.locator('#connection-name').fill('Analytics')
  await card.locator('#host').fill('db.example.com')
  await card.locator('#database').fill('analytics')
  await card.locator('#user').fill('readonly')
  await card.locator('#password').fill('synthetic-example')
}

const json = (body: unknown) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })

/** Answer the connection check; counts the calls it received. */
async function mockCheck(page: any, answer: () => any, delayMs = 0) {
  const calls = { count: 0 }
  await page.route('**/api/data_sources/test_connection', async (route: any) => {
    calls.count++
    if (delayMs) await new Promise(resolve => setTimeout(resolve, delayMs))
    await route.fulfill(json(answer()))
  })
  return calls
}

test('about: a database says what it provides and what to have ready', async ({ page }) => {
  const card = await openAdd(page)
  await pick(card, 'PostgreSQL')
  await expect(card.getByTestId('about-row-provides')).toContainText('Tables')
  await expect(card.getByTestId('about-row-sign-in')).toContainText('Username / Password')
  await expect(card.getByTestId('about-row-need')).toContainText('Host')
  // A database has no tools: the row is absent, not empty.
  await expect(card.getByTestId('about-row-tools')).toHaveCount(0)

  // Back returns to the catalog with the search still in place.
  await card.getByTestId('connection-about-back').click()
  await expect(card.getByPlaceholder(/search/i)).toHaveValue('PostgreSQL')
})

test('about: a connector with built-in tools lists them by name', async ({ page }) => {
  const card = await openAdd(page)
  await pick(card, 'GitLab')
  const tools = card.getByTestId('about-row-tools')
  await expect(card.getByTestId('about-row-provides')).toContainText('Tools')
  const chips = tools.locator('.tool-chip')
  await expect(chips).toHaveCount(8)
  // The rest sit behind "+N more" and open in place.
  await tools.getByTestId('tool-chips-toggle').click()
  expect(await chips.count()).toBeGreaterThan(8)
})

test('form: optional settings fold, long help sits behind More', async ({ page }) => {
  const card = await openAdd(page)
  await pick(card, 'PostgreSQL')
  await card.getByTestId('connection-about-connect').click()
  await expect(card.locator('#host')).toBeVisible()

  // What a connection cannot be made without is in view; the rest is one row
  // that names what it holds.
  const fold = card.getByTestId('connection-optional-toggle')
  await expect(fold).toContainText('SSL Mode')
  await expect(card.locator('#sslmode')).toBeHidden()
  await fold.click()
  await expect(card.locator('#sslmode')).toBeVisible()

  const hint = card.locator('.connection-hint').filter({ hasText: 'sslmode' })
  const short = (await hint.innerText()).length
  await hint.getByRole('button', { name: 'More' }).click()
  expect((await hint.innerText()).length).toBeGreaterThan(short)
})

test('form: a failed check shows the source\'s own message and saves nothing', async ({ page }) => {
  let created = 0
  await page.route('**/api/connections', async (route: any) => {
    if (route.request().method() === 'POST') created++
    await route.fallback()
  })
  await mockCheck(page, () => ({ success: false, connectivity: false, message: 'FATAL: password authentication failed for user "readonly"' }))
  const card = await openAdd(page)
  await pick(card, 'PostgreSQL')
  await card.getByTestId('connection-about-connect').click()
  await fillPostgres(card)
  await card.getByTestId('add-connection-connect').click()

  const error = card.getByTestId('add-connection-error')
  await expect(error).toContainText('password authentication failed')
  await expect(error).toContainText('Nothing was saved')
  // Still on the form, with what was typed, and nothing was created.
  await expect(card.locator('#host')).toHaveValue('db.example.com')
  await expect(card.locator('#host')).toBeEnabled()
  expect(created).toBe(0)
})

test('form: one press sends one check, and the form holds still while it runs', async ({ page }) => {
  const calls = await mockCheck(page, () => ({ success: false, connectivity: false, message: 'timeout' }), 1500)
  const card = await openAdd(page)
  await pick(card, 'PostgreSQL')
  await card.getByTestId('connection-about-connect').click()
  await fillPostgres(card)
  const connect = card.getByTestId('add-connection-connect')
  await connect.dblclick()
  await expect(connect).toBeDisabled()
  await expect(card.getByTestId('add-connection-form-back')).toBeDisabled()
  await expect(card.locator('#host')).toBeDisabled()
  await expect(card.getByTestId('add-connection-error')).toBeVisible()
  expect(calls.count).toBe(1)
})

test('form: closing with something typed asks first', async ({ page }) => {
  const card = await openAdd(page)
  await pick(card, 'PostgreSQL')
  await card.getByTestId('connection-about-connect').click()
  await card.locator('#host').fill('db.example.com')
  await page.keyboard.press('Escape')
  await expect(page.getByText('Discard', { exact: false }).first()).toBeVisible()
})

test('setup: says what was found, then Done reports the connection once', async ({ page }) => {
  await mockCheck(page, () => ({ success: true, connectivity: true, schema_access: true, message: 'Connected successfully. Found 27 tables.' }))
  let status: any = { id: 'run-1', status: 'running', phase: 'processing_columns', progress_done: 9, progress_total: 10, started_at: new Date().toISOString(), events: [] }
  await page.route('**/api/connections', async (route: any) => {
    if (route.request().method() !== 'POST') return route.fallback()
    await route.fulfill(json({ id: 'demo-connection', name: 'Analytics', type: 'postgresql', indexing: status }))
  })
  await page.route('**/api/connections/demo-connection/**', async (route: any) => {
    const url = route.request().url()
    if (url.endsWith('/indexing')) return route.fulfill(json(status))
    await route.fulfill(json({}))
  })
  const card = await openAdd(page)
  await pick(card, 'PostgreSQL')
  await card.getByTestId('connection-about-connect').click()
  await fillPostgres(card)
  await card.getByTestId('add-connection-connect').click()

  const setup = card.getByTestId('add-connection-setup')
  await expect(setup).toBeVisible()
  await expect(card.getByTestId('add-connection-setup-state')).toHaveText('Setting up')
  await expect(setup.getByTestId('setup-row-connected')).toContainText('Found 27 tables')
  await expect(setup.getByTestId('setup-row-catalog')).toHaveAttribute('data-state', 'running')
  await expect(setup.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '90')

  status = { ...status, status: 'completed', finished_at: new Date().toISOString(), stats: { table_count: 27 } }
  await expect(setup.getByTestId('setup-row-catalog')).toHaveAttribute('data-state', 'completed', { timeout: 15_000 })
  await expect(setup.getByTestId('setup-row-catalog')).toContainText('Found 27 tables')
  await expect(card.getByTestId('add-connection-setup-state')).toHaveText('Setup complete')

  await card.getByTestId('add-connection-done').click()
  await expect(card).toHaveCount(0)
})

test('setup: a failed discovery keeps the connection and offers the form again', async ({ page }) => {
  await mockCheck(page, () => ({ success: true, connectivity: true, message: 'Connected successfully.' }))
  const failed = { id: 'run-1', status: 'failed', phase: 'processing_columns', progress_done: 1, progress_total: 10, error: 'permission denied for schema finance', events: [{ ts: new Date().toISOString(), level: 'error', message: 'permission denied for schema finance' }] }
  await page.route('**/api/connections', async (route: any) => {
    if (route.request().method() !== 'POST') return route.fallback()
    await route.fulfill(json({ id: 'demo-connection', name: 'Analytics', type: 'postgresql', indexing: failed }))
  })
  await page.route('**/api/connections/demo-connection/**', async (route: any) => {
    await route.fulfill(json(route.request().url().endsWith('/indexing') ? failed : {}))
  })
  const card = await openAdd(page)
  await pick(card, 'PostgreSQL')
  await card.getByTestId('connection-about-connect').click()
  await fillPostgres(card)
  await card.getByTestId('add-connection-connect').click()

  const row = card.getByTestId('setup-row-catalog')
  await expect(row).toHaveAttribute('data-state', 'failed')
  await expect(row).toContainText('permission denied for schema finance')
  await expect(row.getByTestId('setup-retry')).toBeEnabled()
  // The form comes back with what was typed, to correct and retry.
  // Failed is not "complete", and an agent is not offered on it.
  await expect(card.getByTestId('add-connection-setup-state')).toHaveText('Needs attention')
  await expect(card.getByTestId('add-connection-create-agent')).toHaveCount(0)
  await expect(card.getByTestId('add-connection-done')).toBeVisible()
  // The form comes back with what was typed, to correct and retry.
  await card.getByTestId('setup-edit').click()
  await expect(card.locator('#host')).toHaveValue('db.example.com')
})

test('setup: a retry that cannot start says why, beside the button', async ({ page }) => {
  await mockCheck(page, () => ({ success: true, connectivity: true, message: 'Connected successfully.' }))
  let reindex: 'reject' | 'accept' = 'reject'
  let status: any = { id: 'run-1', status: 'failed', phase: 'processing_columns', progress_done: 1, progress_total: 10, error: 'permission denied for schema finance', events: [] }
  await page.route('**/api/connections', async (route: any) => {
    if (route.request().method() !== 'POST') return route.fallback()
    await route.fulfill(json({ id: 'demo-connection', name: 'Analytics', type: 'postgresql', indexing: status }))
  })
  await page.route('**/api/connections/demo-connection/**', async (route: any) => {
    const url = route.request().url()
    if (url.endsWith('/reindex')) {
      if (reindex === 'reject') return route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ detail: 'Another run is still finishing.' }) })
      status = { ...status, id: 'run-2', status: 'completed', error: null, stats: { table_count: 3 } }
      return route.fulfill(json({ indexing: status }))
    }
    await route.fulfill(json(url.endsWith('/indexing') ? status : {}))
  })
  const card = await openAdd(page)
  await pick(card, 'PostgreSQL')
  await card.getByTestId('connection-about-connect').click()
  await fillPostgres(card)
  await card.getByTestId('add-connection-connect').click()

  const row = card.getByTestId('setup-row-catalog')
  await expect(row).toHaveAttribute('data-state', 'failed')
  await row.getByTestId('setup-retry').click()
  // The rejected retry is named; the run's own failure still shows above it.
  await expect(row.getByTestId('setup-retry-error')).toHaveText('Another run is still finishing.')
  await expect(row).toContainText('permission denied for schema finance')
  await expect(row).toHaveAttribute('data-state', 'failed')

  // The next attempt clears it.
  reindex = 'accept'
  await row.getByTestId('setup-retry').click()
  await expect(row).toHaveAttribute('data-state', 'completed', { timeout: 15_000 })
  await expect(row.getByTestId('setup-retry-error')).toHaveCount(0)
  await expect(card.getByTestId('add-connection-setup-state')).toHaveText('Setup complete')
})

test('setup: a tool connection lists its tools by name', async ({ page }) => {
  const names = Array.from({ length: 12 }, (_, i) => `tool_${String(i + 1).padStart(2, '0')}`)
  await page.route('**/api/connections', async (route: any) => {
    if (route.request().method() !== 'POST') return route.fallback()
    await route.fulfill(json({ id: 'demo-tools', name: 'Internal tools', type: 'mcp', auth_policy: 'system_only' }))
  })
  await page.route('**/api/connections/demo-tools/tools', async (route: any) => {
    await route.fulfill(json(names.map((name, i) => ({ id: String(i), name, is_enabled: false }))))
  })
  const card = await openAdd(page)
  await card.getByTestId('add-connection-custom-mcp').click()
  await expect(card.getByTestId('about-row-tools')).toContainText('Listed after you connect')
  await card.getByTestId('connection-about-connect').click()
  await card.locator('[data-test="mcp-name"]').fill('Internal tools')
  await card.locator('[data-test="mcp-url"]').fill('https://mcp.example.com/mcp')
  await card.getByRole('button', { name: 'Connect', exact: true }).click()

  const tools = card.getByTestId('setup-row-tools')
  await expect(tools).toHaveAttribute('data-state', 'done', { timeout: 15_000 })
  await expect(tools).toContainText('Loaded 12 tools')
  await expect(tools.locator('.tool-chip')).toHaveCount(8)
  await tools.getByTestId('tool-chips-toggle').click()
  await expect(tools.locator('.tool-chip')).toHaveCount(12)
})

test('phone width: the actions stay in view', async ({ page }) => {
  const card = await openAdd(page)
  await pick(card, 'PostgreSQL')
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(card.getByTestId('connection-about-connect')).toBeInViewport()
  await card.getByTestId('connection-about-connect').click()
  await expect(card.getByTestId('add-connection-connect')).toBeInViewport()
  // Nothing pushes the page sideways.
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
})

test('setup: tools that cannot be read say so, and can be asked for again', async ({ page }) => {
  let fail = true
  await page.route('**/api/connections', async (route: any) => {
    if (route.request().method() !== 'POST') return route.fallback()
    await route.fulfill(json({ id: 'demo-tools', name: 'Internal tools', type: 'mcp', auth_policy: 'system_only' }))
  })
  await page.route('**/api/connections/demo-tools/tools', async (route: any) => {
    if (fail) return route.fulfill({ status: 403, contentType: 'application/json', body: JSON.stringify({ detail: 'You cannot read this connection.' }) })
    await route.fulfill(json([{ id: '1', name: 'search_docs', is_enabled: false }]))
  })
  const card = await openAdd(page)
  await card.getByTestId('add-connection-custom-mcp').click()
  await card.getByTestId('connection-about-connect').click()
  await card.locator('[data-test="mcp-name"]').fill('Internal tools')
  await card.locator('[data-test="mcp-url"]').fill('https://mcp.example.com/mcp')
  await card.getByRole('button', { name: 'Connect', exact: true }).click()

  const tools = card.getByTestId('setup-row-tools')
  await expect(tools).toHaveAttribute('data-state', 'error', { timeout: 15_000 })
  // A refusal is not an empty list, and not a prompt to sign in.
  await expect(tools).toContainText("Couldn't load the tools")
  await expect(tools.getByTestId('setup-tools-detail')).toHaveText('You cannot read this connection.')
  await expect(card.getByTestId('add-connection-setup-state')).toHaveText('Needs attention')
  await expect(card.getByTestId('add-connection-create-agent')).toHaveCount(0)

  fail = false
  await tools.getByTestId('setup-tools-retry').click()
  await expect(tools).toHaveAttribute('data-state', 'done', { timeout: 15_000 })
  await expect(tools.locator('.tool-chip')).toHaveText(['search_docs'])
  await expect(card.getByTestId('add-connection-setup-state')).toHaveText('Setup complete')
})

// ── Sign-in integrations: whether a save starts a shared discovery ──────────

/** Every integration is offered, whatever the licence of the test stack. */
async function licensed(page: any) {
  await page.route(/\/license$/, (route: any) => route.fulfill(json({ licensed: true, tier: 'enterprise', features: [] })))
}
/** Fill whatever the form still needs with placeholder text. */
async function fillEmpty(card: any) {
  // The form draws its fields once its schema has loaded.
  await expect(card.getByTestId('integration-sign-in').locator('input, textarea').first()).toBeVisible({ timeout: 20_000 })
  const inputs = card.locator('.connection-tool-form').locator('input:visible:not([type=checkbox]):not([type=radio]), textarea:visible')
  for (let i = 0; i < await inputs.count(); i++) {
    const input = inputs.nth(i)
    if (await input.isEditable() && !(await input.inputValue())) await input.fill('synthetic-example')
  }
}
/** Answer an integration's save; `reply` sees what the form sent. */
async function mockIntegrationSave(page: any, reply: (body: any) => any) {
  const saves: any[] = []
  await page.route('**/api/connections', async (route: any) => {
    if (route.request().method() !== 'POST') return route.fallback()
    saves.push(route.request().postDataJSON())
    await route.fulfill(json(reply(saves.at(-1))))
  })
  // The "also offer it as a connector" toggle is best-effort and not under test.
  await page.route('**/api/data_sources', async (route: any) => {
    if (route.request().method() !== 'POST') return route.fallback()
    await route.fulfill(json({ id: 'demo-agent' }))
  })
  return saves
}
const saveIntegration = (card: any) => card.getByRole('button', { name: 'Save Integration', exact: true }).click()

test('setup: a notebook integration follows its shared discovery to the end', async ({ page }) => {
  await licensed(page)
  let status: any = { id: 'run-1', status: 'running', phase: 'fetching_schema', progress_done: 0, progress_total: 0, started_at: new Date().toISOString(), events: [] }
  let polls = 0
  await mockIntegrationSave(page, body => ({ id: 'demo-notes', name: body.name, type: 'onenote', auth_policy: 'user_required', catalog_ownership: 'shared', indexing: status }))
  await page.route('**/api/connections/demo-notes/**', async (route: any) => {
    const url = route.request().url()
    if (url.endsWith('/indexing')) { polls++; return route.fulfill(json(status)) }
    await route.fulfill(json(url.endsWith('/tools') ? [] : {}))
  })
  const card = await openAdd(page)
  await pick(card, 'OneNote')
  await card.getByTestId('connection-about-connect').click()
  await fillEmpty(card)
  await saveIntegration(card)

  const row = card.getByTestId('setup-row-catalog')
  await expect(row).toHaveAttribute('data-state', 'running')
  await expect(card.getByTestId('add-connection-setup-state')).toHaveText('Setting up')
  await expect.poll(() => polls).toBeGreaterThan(0)

  status = { ...status, status: 'completed', finished_at: new Date().toISOString(), stats: { table_count: 0, awaiting_user_sign_in: true, item_noun: 'page', item_noun_plural: 'pages' } }
  await expect(row).toHaveAttribute('data-state', 'completed', { timeout: 15_000 })
  await expect(card.getByTestId('add-connection-setup-state')).toHaveText('Setup complete')
  await expect(card.getByTestId('add-connection-create-agent')).toBeVisible()
})

test('setup: a drive waits for discovery on a service account, not on personal sign-in', async ({ page }) => {
  await licensed(page)
  const running = { id: 'run-1', status: 'running', phase: 'fetching_schema', progress_done: 0, progress_total: 0, started_at: new Date().toISOString(), events: [] }
  // What the server answers for each: one shared catalog, or each member's own.
  const saves = await mockIntegrationSave(page, body => body.auth_policy === 'system_only'
    ? { id: 'demo-drive', name: body.name, type: 'google_drive', auth_policy: 'system_only', catalog_ownership: 'shared', indexing: running }
    : { id: 'demo-drive', name: body.name, type: 'google_drive', auth_policy: 'user_required', catalog_ownership: 'per_user' })
  await page.route('**/api/connections/demo-drive/**', async (route: any) => {
    await route.fulfill(json(route.request().url().endsWith('/indexing') ? running : {}))
  })

  // Personal sign-in: nothing to discover now, so setup is complete at once.
  let card = await openAdd(page)
  await pick(card, 'Google Drive')
  await expect(card.getByTestId('about-row-credentials')).toContainText('Shared, or each member')
  await card.getByTestId('connection-about-connect').click()
  await fillEmpty(card)
  await saveIntegration(card)
  await expect(card.getByTestId('add-connection-setup')).toBeVisible()
  expect(saves.at(-1).auth_policy).toBe('user_required')
  await expect(card.getByTestId('setup-row-catalog')).toHaveCount(0)
  await expect(card.getByTestId('add-connection-setup-state')).toHaveText('Setup complete')
  await card.getByTestId('add-connection-done').click()
  await expect(card).toHaveCount(0)

  // Service account: one shared catalog, and the screen waits for it.
  card = await openAdd(page)
  await pick(card, 'Google Drive')
  await card.getByTestId('connection-about-connect').click()
  await expect(card.getByTestId('integration-sign-in').locator('input, textarea').first()).toBeVisible({ timeout: 20_000 })
  await card.getByTestId('integration-sign-in').locator('[role=button]').first().click()
  await page.getByRole('option', { name: /Service Account/ }).click()
  await fillEmpty(card)
  await saveIntegration(card)
  expect(saves.at(-1).auth_policy).toBe('system_only')
  expect(saves.at(-1).config.auth_type).toBe('service_account')
  await expect(card.getByTestId('setup-row-catalog')).toHaveAttribute('data-state', 'running')
  await expect(card.getByTestId('add-connection-setup-state')).toHaveText('Setting up')
  await expect(card.getByTestId('add-connection-create-agent')).toHaveCount(0)
})

test('about: an integration every member signs in to does not offer shared credentials', async ({ page }) => {
  await licensed(page)
  const card = await openAdd(page)
  await pick(card, 'OneDrive')
  await expect(card.getByTestId('about-row-credentials')).toContainText('Each member')
  await expect(card.getByTestId('about-row-credentials')).not.toContainText('Shared')
})

test('setup: another connector\'s check does not follow to this one', async ({ page }) => {
  await licensed(page)
  await mockCheck(page, () => ({ success: true, connectivity: true, schema_access: true, message: 'Connected successfully. Found 27 tables.' }))
  await mockIntegrationSave(page, body => ({ id: 'demo-files', name: body.name, type: 'onedrive', auth_policy: 'user_required', catalog_ownership: 'per_user' }))
  await page.route('**/api/connections/demo-files/**', (route: any) => route.fulfill(json({})))

  const card = await openAdd(page)
  await pick(card, 'PostgreSQL')
  await card.getByTestId('connection-about-connect').click()
  await fillPostgres(card)
  await card.getByTestId('add-connection-test').click()
  await expect(card.getByTestId('add-connection-test-ok')).toContainText('Found 27 tables')

  // Leave PostgreSQL unsaved (its typed values are discarded on the way out).
  await card.getByTestId('add-connection-form-back').click()
  await card.getByTestId('connection-about-back').click()
  await pick(card, 'OneDrive')
  await card.getByTestId('connection-about-connect').click()
  await fillEmpty(card)
  await saveIntegration(card)

  const connected = card.getByTestId('setup-row-connected')
  await expect(connected).toBeVisible()
  await expect(connected).not.toContainText('27 tables')
  await expect(connected).not.toContainText('Connected successfully')
})

// ── `created` is reported once per saved connection, however the dialog closes ──

for (const way of ['Done', 'Escape', 'backdrop', 'Create an agent'] as const) {
  test(`setup: the connection is reported once when closed by ${way}`, async ({ page }) => {
    await mockCheck(page, () => ({ success: true, connectivity: true, message: 'Connected successfully.' }))
    const done = { id: 'run-1', status: 'completed', phase: 'done', progress_done: 3, progress_total: 3, stats: { table_count: 3 }, events: [] }
    await page.route('**/api/connections', async (route: any) => {
      if (route.request().method() !== 'POST') return route.fallback()
      await route.fulfill(json({ id: 'demo-connection', name: 'Analytics', type: 'postgresql', indexing: done }))
    })
    await page.route('**/api/connections/demo-connection/**', async (route: any) => {
      await route.fulfill(json(route.request().url().endsWith('/indexing') ? done : {}))
    })
    const card = await openAdd(page)
    await page.evaluate(() => {
      (window as any).__created = []
      window.addEventListener('connection:created', (e: any) => (window as any).__created.push(e.detail?.id))
    })
    await pick(card, 'PostgreSQL')
    await card.getByTestId('connection-about-connect').click()
    await fillPostgres(card)
    await card.getByTestId('add-connection-connect').click()
    await expect(card.getByTestId('add-connection-setup-state')).toHaveText('Setup complete', { timeout: 15_000 })
    // Not yet: the caller hears of it when the dialog closes.
    expect(await page.evaluate(() => (window as any).__created)).toEqual([])

    if (way === 'Done') await card.getByTestId('add-connection-done').click()
    else if (way === 'Escape') await page.keyboard.press('Escape')
    else if (way === 'backdrop') await page.mouse.click(8, 300)
    else await card.getByTestId('add-connection-create-agent').click()
    await expect(card).toHaveCount(0)

    if (way === 'Create an agent') {
      // The wizard opens with this connection already ticked.
      const builder = page.getByTestId('agent-builder')
      await expect(builder).toBeVisible({ timeout: 20_000 })
      await expect(builder).toContainText('1 selected')
    }
    await page.waitForTimeout(800)
    expect(await page.evaluate(() => (window as any).__created)).toEqual(['demo-connection'])
  })
}
