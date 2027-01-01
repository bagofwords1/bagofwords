import { test, expect } from '../fixtures/feature-test';

/**
 * The prompt box's agent scope is a MODE, not a set (see
 * frontend/utils/agentSelection.ts): Auto means "no agent pinned", and the
 * backend resolves it per run. Rendering Auto as "every agent selected" both
 * forces the user to deselect their way down to one agent and pins today's
 * whole roster onto every report the home page creates.
 */

const trigger = (page) => page.getByTestId('agent-scope-trigger').first();

async function apiHeaders(page) {
  const cookies = await page.context().cookies();
  const token = cookies.find((c) => c.name === 'auth.token' || c.name === 'auth_token')?.value;
  const bearer = decodeURIComponent(token || '');
  const auth = bearer.startsWith('Bearer') ? bearer : `Bearer ${bearer}`;
  const whoami = await page.request.get('/api/users/whoami', { headers: { Authorization: auth } });
  expect(whoami.ok()).toBeTruthy();
  return { Authorization: auth, 'X-Organization-Id': (await whoami.json()).organizations[0].id };
}

async function openScopePanel(page) {
  // The panel stays open after picking a row, so close anything already open
  // before toggling — otherwise the click just dismisses it.
  //
  // Escape, not a click at a fixed coordinate: the top of the viewport can be
  // covered by the fixed onboarding banner (layouts/default.vue), which is a
  // full-width link to the onboarding wizard. Clicking blind at (20, 20) hit
  // it on CI and navigated away from the prompt box entirely.
  await page.keyboard.press('Escape');
  await page.waitForTimeout(400);
  // If Escape didn't take, the panel is still open — toggling now would close
  // it, so only click when it's actually shut.
  const auto = page.getByTestId('agent-scope-auto');
  if (!(await auto.isVisible().catch(() => false))) {
    await trigger(page).click();
  }
  await expect(auto).toBeVisible({ timeout: 15000 });
}

test('the prompt box opens on Auto, with no agent pinned', async ({ page }) => {
  await page.goto('/', { waitUntil: 'commit' });
  await page.waitForLoadState('domcontentloaded');
  await expect(trigger(page)).toBeVisible({ timeout: 20000 });

  await openScopePanel(page);
  const options = page.getByTestId('agent-scope-option');
  if ((await options.count()) === 0) test.skip(true, 'workspace has no agents to scope');

  await expect(page.getByTestId('agent-scope-auto')).toHaveAttribute('data-selected', 'true');
  // The point of the test: Auto is empty. Not one row is checked.
  await expect(options.filter({ has: page.locator('[data-selected="true"]') })).toHaveCount(0);
  for (const option of await options.all()) {
    await expect(option).toHaveAttribute('data-selected', 'false');
  }
});

test('picking one agent from Auto pins exactly that agent', async ({ page }) => {
  // An agent of this test's own: specs running alongside move and delete
  // theirs, which shifts the list under the click. Deleting it at the end also
  // unpins it, so a failure here leaves nothing pinned for the shared user.
  const headers = await apiHeaders(page);
  const name = `Scope Agent ${Date.now()}`;
  const created = await page.request.post('/api/data_sources', { headers, data: {
    name, type: 'sqlite', config: { database: ':memory:' }, credentials: {}, auth_policy: 'system_only',
  } });
  expect(created.ok(), await created.text()).toBeTruthy();
  const agentId = (await created.json()).id;
  const pinned = () => page.locator('[data-testid="agent-scope-option"][data-selected="true"]');
  const option = page.locator(`[data-testid="agent-scope-option"][data-agent-name="${name}"]`);
  // Resolves when the scope the server holds is these agents.
  const savedAs = (ids: string[]) => page.waitForResponse((r) => r.request().method() === 'PUT'
    && new URL(r.url()).pathname === '/api/users/me/default_agents' && r.ok()
    && JSON.stringify(r.request().postDataJSON().data_source_ids) === JSON.stringify(ids), { timeout: 30000 });

  try {
    await page.goto('/', { waitUntil: 'commit' });
    await page.waitForLoadState('domcontentloaded');
    await expect(trigger(page)).toBeVisible({ timeout: 20000 });

    await openScopePanel(page);
    await expect(page.getByTestId('agent-scope-auto')).toHaveAttribute('data-selected', 'true');
    const savedPin = savedAs([agentId]);
    await option.click();
    await savedPin;

    await openScopePanel(page);
    await expect(page.getByTestId('agent-scope-auto')).toHaveAttribute('data-selected', 'false');
    await expect(pinned()).toHaveCount(1);
    await expect(option).toHaveAttribute('data-selected', 'true');

    // ...and Auto is one click back, not N.
    const savedAuto = savedAs([]);
    await page.getByTestId('agent-scope-auto').click();
    await savedAuto;
    await openScopePanel(page);
    await expect(page.getByTestId('agent-scope-auto')).toHaveAttribute('data-selected', 'true');
    await expect(pinned()).toHaveCount(0);
  } finally {
    await page.request.delete(`/api/data_sources/${agentId}`, { headers });
  }
});

test('the agent picker filters by name, like the model picker', async ({ page }) => {
  await page.goto('/', { waitUntil: 'commit' });
  await page.waitForLoadState('domcontentloaded');
  await expect(trigger(page)).toBeVisible({ timeout: 20000 });

  await openScopePanel(page);
  const options = page.getByTestId('agent-scope-option');
  if ((await options.count()) === 0) test.skip(true, 'workspace has no agents to scope');

  const search = page.getByTestId('agent-scope-search');
  await expect(search).toBeVisible();
  // Opening the panel lands the caret in the search box, so typing filters at once.
  await expect(search).toBeFocused();

  const name = await options.first().getAttribute('data-agent-name');
  await search.fill(name);
  await expect(page.locator(`[data-testid="agent-scope-option"][data-agent-name="${name}"]`)).toBeVisible();
  for (const option of await options.all()) {
    expect(((await option.getAttribute('data-agent-name')) || '').toLowerCase()).toContain(name.toLowerCase());
  }
  // Auto remains the first action while searching.
  await expect(page.getByTestId('agent-scope-panel').getByRole('button').first()).toHaveAttribute('data-testid', 'agent-scope-auto');

  await search.fill('zzz-no-such-agent-zzz');
  await expect(page.getByTestId('agent-scope-no-match')).toBeVisible();
  await expect(options).toHaveCount(0);

  await search.fill('');
  await expect(page.getByTestId('agent-scope-auto')).toBeVisible();
});

test('a selected agent leads the panel: one click drops it, another puts it back', async ({ page }) => {
  await page.goto('/', { waitUntil: 'commit' });
  await page.waitForLoadState('domcontentloaded');
  await expect(trigger(page)).toBeVisible({ timeout: 20000 });

  await openScopePanel(page);
  const auto = page.getByTestId('agent-scope-auto');
  const options = page.getByTestId('agent-scope-option');
  if ((await options.count()) === 0) test.skip(true, 'workspace has no agents to scope');
  const selected = page.getByTestId('agent-scope-selected');
  await auto.click();
  await expect(selected).toHaveCount(0);

  const name = (await options.first().getAttribute('data-agent-name')) || '';
  await options.first().click();
  await expect(selected).toHaveCount(1);
  await expect(selected).toContainText(name);

  // Dropping the last one is Auto. The row stays, off, until the panel closes.
  await selected.click();
  await expect(selected).toHaveAttribute('data-selected', 'false');
  await expect(auto).toHaveAttribute('data-selected', 'true');
  await selected.click();
  await expect(selected).toHaveAttribute('data-selected', 'true');
  await expect(auto).toHaveAttribute('data-selected', 'false');

  // Typing highlights a match, never a selected row, so Enter can't drop one.
  await page.getByTestId('agent-scope-search').fill(name);
  await expect(selected).not.toHaveAttribute('data-kbd-active');
  await page.getByTestId('agent-scope-search').fill('');

  await page.getByTestId('agent-scope-reset').click();
  await expect(selected).toHaveCount(0);
  await expect(auto).toHaveAttribute('data-selected', 'true');
});
