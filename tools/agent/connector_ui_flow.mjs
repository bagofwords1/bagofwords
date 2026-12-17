// Drives the BOW UI to connect a schema-form connector (Workday, Sage Intacct,
// …) against its mock, index it into an agent, and ask the agent questions —
// capturing screenshots along the way.
//
// @playwright/test resolves from the script's own directory (ESM), so run a
// copy from inside frontend/ (e.g. frontend/.agent-tmp/) against a stack booted
// by tools/agent/boot_stack.sh. Values come from env vars only.
//
//   CONNECTOR_TILE="Workday" CONNECTOR_SEARCH=workday CONNECTION_NAME="Workday (mock)" \
//   CONNECTOR_AUTH="API Client (Refresh Token)" \
//   CONNECTOR_FIELDS='[["^Host","http://127.0.0.1:8911"],["^Tenant","acme"]]' \
//     node connector_ui_flow.mjs connect <outdir> <prefix>
//   node connector_ui_flow.mjs chat <outdir> <prefix> "<prompt>" [max_wait_s]
//
// CONNECTOR_FIELDS is a JSON list of [label regex, value]; a value of true /
// false sets a checkbox. CONNECTOR_AUTH picks the auth variant by its title.
import { chromium } from '@playwright/test';
import { mkdirSync } from 'node:fs';

const [MODE, OUTDIR, PREFIX = 'conn', ...rest] = process.argv.slice(2);
const OUT = OUTDIR || '/tmp/connector-ui';
const BASE = process.env.BOW_ORIGIN || 'http://localhost:3000';
const EMAIL = process.env.BOW_EMAIL || 'admin@example.com';
const PASSWORD = process.env.BOW_PASSWORD || 'Password123!';
const EXEC = process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium';
mkdirSync(OUT, { recursive: true });

const browser = await chromium.launch({ executablePath: EXEC });
const ctx = await browser.newContext({ viewport: { width: 1512, height: 1000 }, deviceScaleFactor: 2 });
const page = await ctx.newPage();
page.setDefaultTimeout(30000);
const shot = async (name, full = false) => {
  await page.waitForTimeout(700);
  await page.screenshot({ path: `${OUT}/${PREFIX}-${name}.png`, fullPage: full });
  console.log('shot', `${PREFIX}-${name}`);
};

await page.goto(`${BASE}/users/sign-in`, { waitUntil: 'commit' });
await page.locator('#email').waitFor({ timeout: 180000 });
await page.locator('#email').fill(EMAIL);
await page.locator('#password').fill(PASSWORD);
await Promise.all([
  page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 20000 }).catch(() => {}),
  page.locator('button[type=submit]').first().click(),
]);
await page.waitForTimeout(2500);
try { await page.getByText(/skip onboarding/i).click({ timeout: 3000 }); await page.waitForTimeout(1500); } catch {}

if (MODE === 'connect') {
  const TILE = process.env.CONNECTOR_TILE;
  const FIELDS = JSON.parse(process.env.CONNECTOR_FIELDS || '[]');
  const NAME = process.env.CONNECTION_NAME || TILE;

  await page.goto(`${BASE}/agents/new`, { waitUntil: 'commit' });
  await page.waitForTimeout(2500);
  const portal = page.locator('#headlessui-portal-root');
  if (!(await portal.count()) || !(await portal.innerText().catch(() => '')).trim()) {
    await page.getByText(/create new connection/i).first().click({ timeout: 15000 });
  }
  await page.waitForTimeout(1500);
  try {
    const search = page.getByPlaceholder(/search/i).first();
    if (await search.count()) { await search.fill(process.env.CONNECTOR_SEARCH || TILE); await page.waitForTimeout(800); }
  } catch {}
  await shot('01-catalog-tile');
  const tile = page.getByRole('button', { name: new RegExp(TILE, 'i') }).first();
  await tile.evaluate((el) => el.scrollIntoView({ block: 'center' })).catch(() => {});
  await tile.click({ timeout: 8000 }).catch(async () => { await tile.click({ force: true }); });
  await page.waitForTimeout(1500);

  if (process.env.CONNECTOR_AUTH) {
    // The auth variant control is a select or a set of buttons, depending on count.
    const sel = page.locator('select').filter({ hasText: new RegExp(process.env.CONNECTOR_AUTH, 'i') }).first();
    if (await sel.count()) {
      await sel.selectOption({ label: process.env.CONNECTOR_AUTH }).catch(() => {});
    } else {
      await page.getByRole('button', { name: new RegExp(process.env.CONNECTOR_AUTH, 'i') }).first().click().catch(() => {});
    }
    await page.waitForTimeout(800);
  }
  await shot('02-connect-form-empty', true);

  const nameField = page.getByPlaceholder(/name/i).first();
  if (await nameField.count()) await nameField.fill(NAME).catch(() => {});
  for (const [label, value] of FIELDS) {
    const field = page.getByLabel(new RegExp(label, 'i')).first();
    if (!(await field.count())) { console.log('FIELD NOT FOUND', label); continue; }
    if (typeof value === 'boolean') {
      if ((await field.isChecked()) !== value) await field.click();
    } else {
      await field.fill(String(value));
    }
  }
  await shot('03-connect-form-filled', true);

  // "Connect" checks the connection and runs schema discovery in the modal.
  await page.getByRole('button', { name: /^connect$/i }).last().click({ timeout: 15000 });
  for (let i = 0; i < 60; i++) {
    await page.waitForTimeout(3000);
    const t = await page.locator('body').innerText().catch(() => '');
    if (/discovered \d+|failed|error|could not|denied/i.test(t)) break;
  }
  await page.waitForTimeout(1500);
  await shot('04-connection-status');
  const status = await page.locator('body').innerText().catch(() => '');
  console.log('STATUS:', (status.match(/Connection status[\s\S]{0,600}/) || [''])[0].replace(/\n+/g, ' | '));
  for (const label of [/save and continue/i, /^continue$/i, /^done$/i, /^connect$/i]) {
    const b = page.getByRole('button', { name: label }).last();
    if (await b.count() && await b.isEnabled().catch(() => false)) { await b.click().catch(() => {}); break; }
  }
  await page.waitForTimeout(2500);
  await shot('05-after-connect');

  const agentName = page.getByPlaceholder(/sales, marketing/i).first();
  if (await agentName.count()) await agentName.fill(NAME);
  await page.getByRole('button', { name: /save & continue|save and continue/i }).first().click({ timeout: 15000 }).catch(() => {});
  const marker = new RegExp(process.env.TABLES_MARKER || '.', 'i');
  for (let i = 0; i < 36; i++) {
    await page.waitForTimeout(5000);
    const t = await page.locator('body').innerText().catch(() => '');
    if (marker.test(t) && /select all|tables/i.test(t)) break;
  }
  await shot('06-select-tables', true);
  for (const label of [/select all/i, /all tables/i]) {
    const ctl = page.getByRole('button', { name: label }).first();
    if (await ctl.count()) { await ctl.click().catch(() => {}); break; }
    const cb = page.getByLabel(label).first();
    if (await cb.count()) { await cb.click().catch(() => {}); break; }
  }
  await page.waitForTimeout(800);
  await shot('07-select-tables-all', true);
  await page.getByRole('button', { name: /save & continue|save and continue|continue|next|finish/i }).first().click({ timeout: 15000 }).catch(() => {});
  await page.waitForTimeout(4000);
  console.log('url after tables:', page.url());
  await shot('08-after-tables');
} else if (MODE === 'chat') {
  const PROMPT = rest[0];
  const WAIT = parseInt(rest[1] || '480', 10);
  await page.goto(`${BASE}/`, { waitUntil: 'commit' });
  await page.waitForTimeout(3500);
  const box = page.locator('[contenteditable=true]').first();
  await box.click();
  await page.keyboard.type(PROMPT, { delay: 3 });
  await page.waitForTimeout(500);
  const sendBtn = page.locator('button.rounded-full').last();
  await sendBtn.click({ timeout: 8000 }).catch(async () => { await box.click(); await page.keyboard.press('Enter'); });
  await page.waitForTimeout(3000);
  console.log('report url:', page.url());
  let lastLen = 0, stableFor = 0;
  for (let i = 0; i < Math.ceil(WAIT / 10); i++) {
    await page.waitForTimeout(10000);
    const t = await page.locator('body').innerText().catch(() => '');
    if (t.length === lastLen) stableFor += 10; else { stableFor = 0; lastLen = t.length; }
    if (stableFor >= 30 && t.length > 1500) break;
  }
  await shot('10-chat-final');
  await shot('11-chat-final-full', true);
  console.log('BODY_TAIL:\n', (await page.locator('body').innerText().catch(() => '')).slice(-3500));
} else {
  console.error('usage: node connector_ui_flow.mjs connect|chat <outdir> <prefix> ...');
}
await ctx.close();
await browser.close();
console.log('CONNECTOR_FLOW_DONE');
