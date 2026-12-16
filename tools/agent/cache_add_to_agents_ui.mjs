// The "Add to agents" choice of the custom-table save dialog, in a real
// browser: open a connection's Caching tab, start a new table, check the list
// of agents and its toggle, create the table for some of them, and read back
// through the API which agents have it switched on.
//
// Prereqs: the stack, a seeded org, a connection that supports custom tables
// with at least two agents on it.
//
//   cd frontend
//   node ../tools/agent/cache_add_to_agents_ui.mjs "<connection name>" <out_dir> "<SELECT for the new table>"
//
// Env: BOW_ORIGIN (default http://localhost:3000), BOW_BASE_URL (the API,
// default http://localhost:8000), BOW_EMAIL, BOW_PASSWORD,
// PW_CHROMIUM (default /opt/pw-browsers/chromium).
import { mkdirSync } from 'node:fs';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
let chromium;
try { ({ chromium } = require('@playwright/test')); } catch { ({ chromium } = require('playwright')); }

const [connectionName, outDir, sql] = process.argv.slice(2);
if (!connectionName || !outDir || !sql) {
  console.error('usage: node cache_add_to_agents_ui.mjs <connection name> <out_dir> <select>');
  process.exit(2);
}
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
const email = process.env.BOW_EMAIL || 'admin@example.com';
const password = process.env.BOW_PASSWORD || 'Password123!';
const tableName = `agents_pick_${Date.now().toString(36)}`;
mkdirSync(outDir, { recursive: true });

const checks = [];
const check = (name, ok, detail = '') => {
  checks.push({ name, ok: !!ok, detail });
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? '  — ' + detail : ''}`);
};

const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' });
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, deviceScaleFactor: 2 });
const page = await context.newPage();
const modal = page.locator('[data-testid="custom-query-modal"]');
const box = modal.locator('[data-testid="cq-agents"]');
const ticks = box.locator('input[type=checkbox]');
const shot = async (name, target = page) => {
  await target.screenshot({ path: `${outDir}/${name}.png` });
  console.log(`shot  ${outDir}/${name}.png`);
};
const ticked = async () => ticks.evaluateAll((els) => els.filter((e) => e.checked).length);

try {
  await page.goto(`${origin}/users/sign-in`, { waitUntil: 'networkidle' }).catch(() => {});
  await page.fill('#email', email);
  await page.fill('#password', password);
  await Promise.all([
    page.waitForNavigation({ waitUntil: 'networkidle' }).catch(() => {}),
    page.click('button[type=submit]'),
  ]);
  await page.waitForTimeout(1500);

  // Agents → the connection → Manage connection → Caching → New.
  await page.goto(`${origin}/agents`, { waitUntil: 'networkidle' }).catch(() => {});
  await page.locator('button, a').filter({ hasText: /^View all$/ }).last().click({ timeout: 15000 })
    .catch(async () => { await page.locator('[data-testid="connections-view-all"]').click(); });
  await page.getByText(connectionName, { exact: true }).first().click({ timeout: 15000 });
  await page.locator('button.access-meta').filter({ hasText: /./ }).last().click({ timeout: 15000 });
  await page.locator('[data-testid="connection-tab-caching"]').click({ timeout: 20000 });
  await page.locator('[data-testid="caching-new"]').click({ timeout: 20000 });
  await modal.waitFor({ timeout: 15000 });
  await box.waitFor({ timeout: 15000 });

  const total = await ticks.count();
  check('the dialog lists the agents on the connection', total >= 2, `${total} agents`);
  check('opened from the connection, every agent starts ticked', await ticked() === total, `${await ticked()} of ${total}`);
  check('the toggle starts on', await modal.locator('[data-testid="cq-agents-toggle"]').getAttribute('aria-checked') === 'true');
  await shot('01-add-to-agents-on', modal);

  await modal.locator('[data-testid="cq-agents-toggle"]').click();
  check('turning the toggle off hides the list', await ticks.count() === 0);
  await shot('02-add-to-agents-off', modal);
  await modal.locator('[data-testid="cq-agents-toggle"]').click();
  check('turning it back on keeps the earlier choice', await ticked() === total);

  // Leave the first agent out, then create the table.
  const names = await box.locator('label').allInnerTexts();
  await ticks.first().uncheck();
  check('the count follows the ticks', (await box.innerText()).includes(`${total - 1} of ${total} selected`));
  await page.fill('[data-testid="cq-name"]', tableName);
  await modal.locator('.monaco-editor').first().click();
  await page.keyboard.type(sql);
  await page.click('[data-testid="cq-run-preview"]');
  await page.locator('[data-testid="cq-preview-count"]').waitFor({ timeout: 120000 });
  await box.scrollIntoViewIfNeeded();
  await shot('03-add-to-agents-chosen');
  await page.click('[data-testid="cq-save"]');
  await modal.waitFor({ state: 'hidden', timeout: 60000 });

  // Which agents have it on, as the API reports it.
  const api = process.env.BOW_BASE_URL || 'http://localhost:8000';
  const login = await (await fetch(`${api}/api/auth/jwt/login`, {
    method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ username: email, password }),
  })).json();
  const auth = { Authorization: `Bearer ${login.access_token}` };
  const org = (await (await fetch(`${api}/api/organizations`, { headers: auth })).json())[0].id;
  const get = async (path) => (await fetch(`${api}${path}`, { headers: { ...auth, 'X-Organization-Id': org } })).json();
  const listed = await get('/api/connections');
  const connection = (Array.isArray(listed) ? listed : (listed.items || listed.connections || []))
    .find((c) => c.name === connectionName);
  const result = { on: [] };
  for (const agent of await get(`/api/connections/${connection.id}/custom-queries/agents`)) {
    const body = await get(`/api/data_sources/${agent.id}/full_schema`);
    const tables = Array.isArray(body) ? body : (body.tables || body.items || []);
    const found = tables.find((t) => t.name === tableName);
    if (found && found.is_active) result.on.push(agent.name);
  }
  const expected = names.slice(1).map((n) => n.trim()).sort();
  check('the table is on for exactly the agents left ticked',
    JSON.stringify([...result.on].sort()) === JSON.stringify(expected),
    `on for ${JSON.stringify(result.on)}; left out ${JSON.stringify(names[0].trim())}`);
} catch (e) {
  check('the flow ran to its end', false, String(e).slice(0, 300));
  await shot('error').catch(() => {});
} finally {
  await browser.close();
}
const bad = checks.filter((c) => !c.ok);
console.log(`\n${checks.length - bad.length} passed, ${bad.length} failed (table ${tableName})`);
process.exit(bad.length ? 1 : 0);
