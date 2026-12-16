// Create a data agent over a QVD folder through the UI, with "Max Rows per
// File" set, and screenshot each step. Signs in and writes <out>/state.json.
//   node tools/agent/qvd_row_cap/connect_ui.cjs <out dir> <qvd glob> <max rows> [agent name]
// Env: BOW_ORIGIN (default http://localhost:3000), BOW_EMAIL, BOW_PASSWORD
const { chromium } = require('playwright');
const { mkdirSync, appendFileSync, writeFileSync } = require('node:fs');
(async () => {
  const [out, glob, maxRows, agentName = 'Qlik sales'] = process.argv.slice(2);
  const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
  mkdirSync(out, { recursive: true });
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  writeFileSync(`${out}/api.jsonl`, '');
  page.on('response', async (r) => {
    if (!r.url().includes('/api/')) return;
    let body = '';
    try { if ((r.headers()['content-type'] || '').includes('json')) body = (await r.text()).slice(0, 4000); } catch {}
    appendFileSync(`${out}/api.jsonl`, JSON.stringify({ m: r.request().method(), u: r.url(), s: r.status(), req: (r.request().postData() || '').slice(0, 2000), body }) + '\n');
  });
  const shot = (n) => page.screenshot({ path: `${out}/${n}.png` });

  await page.goto(`${origin}/users/sign-in`);
  await page.fill('#email', process.env.BOW_EMAIL || 'admin@example.com');
  await page.fill('#password', process.env.BOW_PASSWORD || 'Password123!');
  await page.click('button[type=submit]');
  await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 60000 });
  await page.waitForTimeout(3000);
  if (page.url().includes('onboarding')) {
    const skip = page.getByText('Skip onboarding');
    await skip.waitFor({ timeout: 60000 });
    await skip.click();
    await page.waitForTimeout(3000);
  }
  await ctx.storageState({ path: `${out}/state.json` });

  await page.goto(`${origin}/agents/new`);
  await page.getByPlaceholder('e.g., Sales, Marketing, Finance').fill(agentName);
  await page.getByText('Create new connection').click();
  await page.getByPlaceholder('Search data sources…').fill('qlik');
  await page.getByText('Qlik (QVD / QVF)').first().click();
  await page.locator('#connection-name').fill(`${agentName} QVD folder`);
  await page.locator('#file_paths').fill(glob);
  await page.locator('#max_rows').fill(maxRows);
  await shot('01_form_filled');
  await page.getByRole('button', { name: 'Connect' }).click();
  // The modal saves the connection, then indexes it (schema discovery and the
  // QVD conversion), then offers Done.
  const done = page.getByRole('button', { name: 'Done', exact: true });
  await done.waitFor({ timeout: 300000 });
  await page.waitForTimeout(1500);
  await shot('02_connection_indexed');
  await done.click();
  await page.waitForTimeout(1500);
  // "Use LLM to learn agent" (shown once an LLM is configured) is not part of
  // this loop: turn it off so the wizard goes straight to table selection.
  const learn = page.getByText('Use LLM to learn agent');
  if (await learn.count()) {
    const toggle = learn.locator('xpath=..').getByRole('switch');
    if ((await toggle.getAttribute('aria-checked')) !== 'false') await toggle.click();
  }
  await shot('03_agent_with_connection');
  await page.getByRole('button', { name: 'Save & Continue' }).click();
  // The table list sometimes stays on "Loading schema..." after the in-app
  // navigation from step 1 (no schema request is sent; seen with an LLM
  // configured). A reload of the same step loads it.
  const selectAll = page.getByRole('button', { name: 'Select all', exact: true });
  const listed = async (ms) => {
    for (let t = 0; t < ms; t += 500) {
      if ((await selectAll.count()) && (await selectAll.isEnabled())) return true;
      await page.waitForTimeout(500);
    }
    return false;
  };
  if (!(await listed(20000))) {
    console.log('table step stalled; reloading', page.url());
    await page.reload();
    if (!(await listed(60000))) throw new Error('table list did not load');
  }
  await selectAll.click();
  await page.waitForTimeout(1000);
  await shot('04_select_tables');
  await page.getByRole('button', { name: 'Save & Continue' }).click();
  await page.waitForTimeout(6000);
  await shot('05_set_context');
  const agentId = (page.url().match(/agents\/new\/([0-9a-f-]{36})/) || [])[1];
  await page.getByRole('button', { name: 'Save & Continue' }).click();
  await page.waitForTimeout(5000);
  await shot('06_agent_ready');
  writeFileSync(`${out}/agent_id`, agentId || '');
  console.log('agent', agentId, 'at', page.url());
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
