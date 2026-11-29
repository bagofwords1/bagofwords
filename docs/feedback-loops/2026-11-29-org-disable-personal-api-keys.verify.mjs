// Live loop for the org setting "Allow personal API keys" (allow_user_api_keys).
// Drives the real UI as a member and an admin, and checks the member's key at
// the HTTP layer (REST + MCP) after each switch.
//
// Run from frontend/ against a booted + seeded stack (admin@example.com and
// member@example.com, see the loop doc):
//   node ../docs/feedback-loops/2026-11-29-org-disable-personal-api-keys.verify.mjs <outDir>
import { createRequire } from 'node:module';
const { chromium } = createRequire(`${process.cwd()}/package.json`)('playwright');

const [outDir = '.'] = process.argv.slice(2);
const origin = 'http://localhost:3000';
const api = 'http://localhost:8000';
const PASSWORD = process.env.BOW_PASSWORD || 'Password123!';
const results = [];
const check = (name, ok, extra = '') => { results.push({ name, ok }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${extra ? '  ' + extra : ''}`); };

const browser = await chromium.launch(process.env.BOW_CHROMIUM ? { executablePath: process.env.BOW_CHROMIUM } : {});

// The signed-in session's JWT, read from the auth cookie the app sets.
async function sessionToken(page) {
  const cookies = await page.context().cookies(origin);
  for (const c of cookies) {
    const v = decodeURIComponent(c.value).replace(/^Bearer\s+/, '');
    if (/^eyJ[\w-]+\.[\w-]+\.[\w-]+$/.test(v)) return v;
  }
  return null;
}

async function login(email) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  await ctx.grantPermissions(['clipboard-read', 'clipboard-write'], { origin });
  const page = await ctx.newPage();
  await page.goto(`${origin}/users/sign-in`, { waitUntil: 'networkidle' }).catch(() => {});
  await page.waitForSelector('#email', { timeout: 120000 });
  await page.fill('#email', email);
  await page.fill('#password', PASSWORD);
  await Promise.all([page.waitForNavigation({ waitUntil: 'networkidle' }).catch(() => {}), page.click('button[type=submit]')]);
  await page.waitForTimeout(1500);
  if (page.url().includes('/onboarding')) { try { await page.getByText('Skip onboarding').click({ timeout: 4000 }); await page.waitForTimeout(1500) } catch {} }
  const me = await (await fetch(`${api}/api/users/whoami`, { headers: { Authorization: `Bearer ${await sessionToken(page)}` } })).json();
  page.__bowName = new RegExp(`${me.name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`);
  page.__bowToken = await sessionToken(page);
  page.__bowOrg = me.organizations[0].id;
  return page;
}

async function openUserMenu(page) {
  await page.goto(`${origin}/`, { waitUntil: 'load', timeout: 180000 });
  await page.waitForTimeout(2500);
  // The account menu is the sidebar button showing the user's avatar + name.
  await page.getByRole('button', { name: page.__bowName }).first().click();
  await page.waitForTimeout(400);
}

async function openProfileTab(page, tabLabel) {
  await openUserMenu(page);
  await page.getByRole('menuitem', { name: 'Account Settings' }).click();
  // HeadlessUI's role=dialog wrapper has no box of its own, so query the page.
  // The MCP item's icon adds to its accessible name, so match the label's end.
  const tab = page.getByRole('button', { name: new RegExp(`${tabLabel}$`) }).first();
  await tab.waitFor({ timeout: 30000 });
  await tab.click();
  await page.waitForTimeout(1500);
  return page;
}

// Uses the member's personal key exactly as an API / MCP client would.
async function keyStatus(key) {
  const rest = await fetch(`${api}/api/users/whoami`, { headers: { 'X-API-Key': key } });
  const mcp = await fetch(`${api}/api/mcp`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${key}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'tools/list' }),
  });
  return { rest: rest.status, mcp: mcp.status };
}

async function setSetting(adminPage, on, shot) {
  await adminPage.goto(`${origin}/settings/ai_settings`, { waitUntil: 'load', timeout: 180000 });
  const section = adminPage.getByTestId('ai-section-workspace');
  await section.waitFor({ timeout: 60000 });
  const row = adminPage.getByTestId('ai-setting-allow_user_api_keys');
  if (!(await row.isVisible())) await section.locator('button[aria-expanded]').first().click();
  await row.waitFor({ timeout: 10000 });
  const toggle = row.getByRole('switch');
  const current = (await toggle.getAttribute('aria-checked')) === 'true';
  if (current !== on) {
    const put = adminPage.waitForResponse(r => r.url().includes('/api/organization/settings') && r.request().method() === 'PUT');
    await toggle.click();
    const resp = await put;
    check(`admin PUT allow_user_api_keys=${on}`, resp.status() === 200, `status ${resp.status()}`);
  }
  await adminPage.waitForTimeout(800);
  if (shot) await row.screenshot({ path: `${outDir}/${shot}` });
}

// ── 0. Start from the default (a crashed earlier run may have left it off) ─
const admin = await login('admin@example.com');
await setSetting(admin, true, '2-admin-setting-on.png');

// ── 1. On: the member creates a key and it works ──────────────────────────
const member = await login('member@example.com');
let dlg = await openProfileTab(member, 'API Keys');
check('member: no "turned off" notice by default', (await dlg.getByTestId('api-keys-disabled').count()) === 0);
check('member: Generate enabled by default', !(await dlg.getByTestId('api-keys-generate').isDisabled()));
const created = member.waitForResponse(r => r.url().endsWith('/api/api_keys') && r.request().method() === 'POST');
await dlg.getByTestId('api-keys-generate').click();
const createdResp = await created;
const memberKey = (await createdResp.json()).key;
check('member: key created through the UI', createdResp.status() === 200 && memberKey?.startsWith('bow_'));
await member.waitForTimeout(800);
await member.screenshot({ path: `${outDir}/1-member-api-keys-on.png` });
let s = await keyStatus(memberKey);
check('member key works (REST + MCP) while on', s.rest === 200 && s.mcp === 200, JSON.stringify(s));

// ── 2. Admin turns the setting off in AI settings → Workspace ─────────────
await setSetting(admin, false, '3-admin-setting-off.png');

s = await keyStatus(memberKey);
check('member key refused (REST 401, MCP 401) while off', s.rest === 401 && s.mcp === 401, JSON.stringify(s));

// ── 3. Member sees why: API Keys tab and MCP tab ──────────────────────────
dlg = await openProfileTab(member, 'API Keys');
check('member: "turned off" notice shown', await dlg.getByTestId('api-keys-disabled').isVisible());
check('member: Generate disabled', await dlg.getByTestId('api-keys-generate').isDisabled());
check('member: existing key marked Inactive', (await dlg.getByTestId('api-key-inactive').count()) >= 1);
await member.screenshot({ path: `${outDir}/4-member-api-keys-off.png` });

// The UI disables Generate; the server refuses it on its own too.
const bearer = member.__bowToken;
if (bearer) {
  const direct = await fetch(`${api}/api/api_keys`, { method: 'POST', headers: { Authorization: `Bearer ${bearer}`, 'X-Organization-Id': member.__bowOrg, 'Content-Type': 'application/json' }, body: '{"name":"bypass"}' });
  const body = await direct.json();
  check('direct POST /api/api_keys refused', direct.status === 403 && body.error_code === 'api_key.disabled_by_org', `${direct.status} ${body.error_code}`);
} else {
  console.log('SKIP  direct POST check (no session token found in browser storage)');
}

dlg = await openProfileTab(member, 'MCP Server');
const panel = dlg.getByTestId('mcp-keys-disabled');
check('member MCP tab: OAuth-only panel shown', await panel.isVisible());
check('member MCP tab: no Generate Token button', (await dlg.getByRole('button', { name: /Generate Token|Regenerate Token/ }).count()) === 0);
const cfgText = await panel.locator('pre').innerText();
check('member MCP tab: config has URL and no Authorization header', cfgText.includes('/api/mcp') && !cfgText.includes('Authorization'));
await member.screenshot({ path: `${outDir}/5-member-mcp-off.png` });

// Admin's MCP Server modal (account menu) gets the same treatment.
await openUserMenu(admin);
await admin.getByRole('menuitem', { name: 'MCP Server' }).click();
await admin.getByTestId('mcp-keys-disabled').waitFor({ timeout: 30000 });
check('admin MCP Server modal: OAuth-only panel shown', true);
await admin.screenshot({ path: `${outDir}/6-admin-mcp-modal-off.png` });

// ── 4. Turn it back on: the same key works again ──────────────────────────
await setSetting(admin, true);
s = await keyStatus(memberKey);
check('member key works again after turning back on', s.rest === 200 && s.mcp === 200, JSON.stringify(s));
dlg = await openProfileTab(member, 'API Keys');
check('member: notice gone after turning back on', (await dlg.getByTestId('api-keys-disabled').count()) === 0);
check('member: Generate enabled again', !(await dlg.getByTestId('api-keys-generate').isDisabled()));

await browser.close();
const failed = results.filter(r => !r.ok);
console.log(`\n${results.length - failed.length}/${results.length} checks passed`);
process.exit(failed.length ? 1 : 0);
