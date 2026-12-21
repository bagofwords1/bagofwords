// Drives the BOW UI to exercise the IBM Cognos Analytics connector against the
// simulator (tools/cognos/mock_cognos_server.py) and capture evidence.
//
// @playwright/test resolves from the script's own directory (ESM), so run from
// a copy inside frontend/ (e.g. frontend/.agent-tmp/) against a stack booted by
// tools/agent/boot_stack.sh, with the simulator running on COGNOS_URL.
//
//   node cognos_ui_flow.mjs connect <outdir>                  tile → form → connect → save → tables
//   node cognos_ui_flow.mjs chat <outdir> "<prompt>" <tag> [max_wait_s]
//
// Env: COGNOS_URL (default http://127.0.0.1:9300), COGNOS_NAMESPACE (CognosEx),
//      COGNOS_USER (alice), COGNOS_PASSWORD, COGNOS_AUTH (userpass | api_key),
//      COGNOS_API_KEY, COGNOS_EXPECT_FAILURE, CONNECTION_NAME, AGENT_NAME, PW_CHROMIUM.
import { chromium } from '@playwright/test';
import { mkdirSync, writeFileSync } from 'node:fs';

const [MODE, OUTDIR, ...rest] = process.argv.slice(2);
const OUT = OUTDIR || '../media/pr/cognos-connector';
const BASE = process.env.BOW_ORIGIN || 'http://localhost:3000';
const EMAIL = process.env.BOW_EMAIL || 'admin@example.com';
const PASSWORD = process.env.BOW_PASSWORD || 'Password123!';
const COGNOS_URL = process.env.COGNOS_URL || 'http://127.0.0.1:9300';
const NAMESPACE = process.env.COGNOS_NAMESPACE || 'CognosEx';
const USER = process.env.COGNOS_USER || 'alice';
const USER_PASSWORD = process.env.COGNOS_PASSWORD || '';
const AUTH = process.env.COGNOS_AUTH || 'userpass';
const API_KEY = process.env.COGNOS_API_KEY || '';
const AGENT_NAME = process.env.AGENT_NAME || 'Cognos Sales';
const EXEC = process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium-1243/chrome-linux64/chrome';
mkdirSync(OUT, { recursive: true });

const browser = await chromium.launch({ executablePath: EXEC });
const ctx = await browser.newContext({
  viewport: { width: 1512, height: 1000 },
  deviceScaleFactor: Number(process.env.SCALE || 1),
  ...(process.env.RECORD_DIR ? { recordVideo: { dir: process.env.RECORD_DIR, size: { width: 1512, height: 1000 } } } : {}),
});
const page = await ctx.newPage();
page.setDefaultTimeout(30000);
const api = [];
page.on('response', (r) => {
  const u = r.url();
  if (u.includes('/api/')) api.push({ status: r.status(), method: r.request().method(), url: u.replace(BASE, '') });
});
const consoleErrors = [];
page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(m.text().slice(0, 300)); });
const shot = async (name, full = false) => {
  await page.waitForTimeout(700);
  await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: full });
  console.log('shot', name);
};

// ── sign in ────────────────────────────────────────────────────────────────
await page.goto(`${BASE}/users/sign-in`, { waitUntil: 'commit' });
// A dev server compiles each page on its first hit: give the first one time.
await page.locator('input#email, input[type=email]').first().waitFor({ timeout: 240000 });
await page.locator('input#email, input[type=email]').first().fill(EMAIL);
await page.locator('input#password, input[type=password]').first().fill(PASSWORD);
await Promise.all([
  page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 60000 }).catch(() => {}),
  page.locator('button[type=submit]').first().click(),
]);
await page.waitForTimeout(2500);
try { await page.getByText(/skip onboarding/i).click({ timeout: 3000 }); await page.waitForTimeout(1500); } catch {}

async function openCatalog(query) {
  await page.goto(`${BASE}/agents/new`, { waitUntil: 'commit' });
  await page.waitForTimeout(4000);
  const portal = page.locator('#headlessui-portal-root');
  if (!(await portal.count()) || !(await portal.innerText().catch(() => '')).trim()) {
    await page.getByText(/create new connection/i).first().click({ timeout: 30000 });
  }
  await page.waitForTimeout(1500);
  const search = page.getByPlaceholder(/search/i).first();
  if (await search.count()) { await search.fill(query); await page.waitForTimeout(800); }
}

if (MODE === 'connect') {
  await openCatalog('cognos');
  await shot('01-catalog-tile');
  const tile = page.getByRole('button', { name: /Cognos/i }).first();
  await tile.evaluate((el) => el.scrollIntoView({ block: 'center' })).catch(() => {});
  await tile.click({ timeout: 8000 }).catch(async () => { await tile.click({ force: true }); });
  await page.waitForTimeout(2000);
  await shot('02-connect-form-empty');
  await shot('02b-connect-form-empty-full', true);
  const ids = await page.locator('input, select, textarea').evaluateAll((els) => els.map((e) => `${e.tagName}#${e.id}`));
  console.log('FORM_FIELDS:', JSON.stringify(ids));
  const authOptions = await page.locator('select option').evaluateAll((os) => os.map((o) => o.textContent.trim()));
  console.log('SELECT_OPTIONS:', JSON.stringify(authOptions));

  if (process.env.CONNECTION_NAME) await page.locator('#connection-name').fill(process.env.CONNECTION_NAME);
  await page.locator('#server_url').fill(COGNOS_URL);
  if (AUTH === 'api_key') {
    // The sign-in method is a custom listbox, not a native select.
    await page.getByRole('button', { name: /Username \/ Password/i }).last().click();
    await page.waitForTimeout(600);
    await shot('02c-sign-in-methods');
    await page.getByText(/API key \(works with single sign-on\)/i).last().click();
    await page.waitForTimeout(800);
    await page.locator('#api_key').fill(API_KEY);
  } else {
    await page.locator('#namespace').fill(NAMESPACE);
    await page.locator('#username').fill(USER);
    await page.locator('#password').fill(USER_PASSWORD);
  }
  await shot('03-connect-form-filled');
  await shot('03b-connect-form-filled-full', true);

  const buttons = async (tag) => console.log(tag, 'BUTTONS:', JSON.stringify(await page.locator('button:visible').evaluateAll((bs) => bs.map((b) => b.innerText.trim()).filter(Boolean))));
  await page.getByRole('button', { name: /^connect$/i }).last().click({ timeout: 15000 });
  for (let i = 0; i < 48; i++) {
    const t = await page.locator('body').innerText();
    if (/discovered \d+|found \d+|failed|error/i.test(t)) break;
    await page.waitForTimeout(2500);
  }
  await page.waitForTimeout(1500);
  await shot('04-connection-check-and-discovery');
  const body = await page.locator('body').innerText();
  console.log('STATUS_PANEL:', JSON.stringify((body.match(/Connection status[\s\S]{0,600}/) || [body.slice(-800)])[0]));
  await buttons('after-connect');
  if (process.env.COGNOS_EXPECT_FAILURE) {
    console.log('expected failure run; stopping before save');
  } else {
    for (const label of [/^continue$/i, /^done$/i, /save and continue/i, /^next$/i]) {
      const b = page.getByRole('button', { name: label }).last();
      if (await b.count() && await b.isEnabled().catch(() => false)) { await b.click().catch(() => {}); console.log('clicked', label); break; }
    }
    await page.waitForTimeout(3000);
    await shot('05-after-connection-modal');
    const agentName = page.getByPlaceholder(/sales, marketing/i).first();
    if (await agentName.count()) await agentName.fill(AGENT_NAME);
    await page.getByRole('button', { name: /save & continue|save and continue/i }).first().click({ timeout: 15000 }).catch(() => {});
    for (let i = 0; i < 36; i++) {
      await page.waitForTimeout(5000);
      const t = await page.locator('body').innerText().catch(() => '');
      if (/Sales Analytics/.test(t)) break;
    }
    console.log('url at tables step:', page.url());
    await shot('06-select-tables');
    await shot('07-select-tables-full', true);
    const tablesText = await page.locator('body').innerText().catch(() => '');
    console.log('TABLES_STEP:', JSON.stringify({
      models: /Sales Analytics\/Orders/.test(tablesText), reports: /Reports\/Orders by Country/.test(tablesText),
      dashboards: /Reports\/Sales Dashboard/.test(tablesText), restricted: /Restricted/.test(tablesText),
    }));
    await buttons('tables-step');
    for (const label of [/select all/i, /all tables/i]) {
      const ctl = page.getByRole('button', { name: label }).first();
      if (await ctl.count()) { await ctl.click().catch(() => {}); console.log('clicked', label); break; }
      const cb = page.getByLabel(label).first();
      if (await cb.count()) { await cb.click().catch(() => {}); console.log('checked', label); break; }
    }
    await page.waitForTimeout(800);
    await shot('07b-tables-selected');
    await page.getByRole('button', { name: /save & continue|save and continue|continue|next|finish/i }).first().click({ timeout: 15000 }).catch(() => {});
    await page.waitForTimeout(4000);
    console.log('url after tables:', page.url());
    await shot('08-after-tables');
  }
} else if (MODE === 'chat') {
  const PROMPT = rest[0] || 'Show revenue by product line';
  const TAG = rest[1] || 'chat';
  const WAIT = parseInt(rest[2] || '300', 10);
  await page.goto(`${BASE}/`, { waitUntil: 'commit' });
  await page.waitForTimeout(4500);
  const box = page.locator('[contenteditable=true]').first();
  await box.click();
  await page.keyboard.type(PROMPT, { delay: 4 });
  await page.waitForTimeout(500);
  await shot(`10-${TAG}-typed`);
  const sendBtn = page.locator('button.rounded-full').last();
  await sendBtn.click({ timeout: 8000 }).catch(async () => { await box.click(); await page.keyboard.press('Enter'); });
  await page.waitForTimeout(3000);
  console.log('url after submit:', page.url());
  let idle = 0;
  for (let i = 0; i < Math.ceil(WAIT / 5); i++) {
    await page.waitForTimeout(5000);
    const running = await page.locator('[data-testid="stop-button"]').count();
    const t = await page.locator('body').innerText().catch(() => '');
    idle = (!running && !/Thinking/.test(t)) ? idle + 5 : 0;
    if (idle >= 15) break;
  }
  console.log('final url:', page.url());
  await shot(`12-${TAG}-final`);
  await shot(`13-${TAG}-final-full`, true);
  const finalText = await page.locator('body').innerText().catch(() => '');
  console.log('BODY_TAIL:\n', finalText.slice(-3000));
} else {
  console.error('usage: node cognos_ui_flow.mjs connect|chat <outdir> ...');
}
writeFileSync(`${OUT}/${MODE}-${rest[1] || 'run'}-api.jsonl`, api.map((a) => JSON.stringify(a)).join('\n'));
const failed = api.filter((a) => a.status >= 400);
console.log('API_CALLS:', api.length, 'FAILED:', JSON.stringify(failed.slice(0, 12)));
console.log('CONSOLE_ERRORS:', JSON.stringify(consoleErrors.slice(0, 8)));
const video = page.video();
await ctx.close(); await browser.close();
if (video) console.log('VIDEO:', await video.path());
console.log('COGNOS_FLOW_DONE');
