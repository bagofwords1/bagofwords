// Live UI loop for agent ownership transfer.
// See docs/feedback-loops/2026-12-07-agent-ownership-transfer.md for setup.
//
// Usage, from the repo root, with the stack running and the three people
// seeded (admin@example.com, dana.cohen@example.com, sam.rivera@example.com,
// all with the password in $BOW_PW):
//
//   BOW_PW=... node docs/feedback-loops/2026-12-07-agent-ownership-transfer.live.cjs <agentId> <outDir> <phase>
//
// Phases, in the order the doc runs them:
//   owner-chain  admin -> Dana (UI), Dana -> Sam (UI), Sam's inbox
//   recovery     remove Sam from the org (API); the admin sees the warning and
//                recovers the agent to Dana (UI); limited access 409 -> 200 (API)
//   hebrew       the transfer block and dialog in Hebrew (RTL)
//   stale        Dana's dialog is open while an admin moves the agent away;
//                Dana's confirm is refused and the page catches up
//   gif          record Dana handing the agent to Avery Admin (.webm in outDir)
const path = require('path');
const fs = require('fs');
const { chromium } = require(path.resolve(__dirname, '../../frontend/node_modules/playwright'));

const BASE = process.env.BOW_BASE_URL || 'http://localhost:3000';
const API = (process.env.BOW_API_URL || 'http://localhost:8000') + '/api';
const [agentId, OUT, phase] = process.argv.slice(2);
if (!agentId || !OUT || !phase || !process.env.BOW_PW) {
  console.error('usage: BOW_PW=... node <this> <agentId> <outDir> <phase>');
  process.exit(2);
}
fs.mkdirSync(OUT, { recursive: true });

// ── API (setup and checks the UI cannot show) ────────────────────────────
async function api(email) {
  const form = new URLSearchParams({ username: email, password: process.env.BOW_PW });
  const tok = (await (await fetch(`${API}/auth/jwt/login`, { method: 'POST', body: form })).json()).access_token;
  const auth = { Authorization: `Bearer ${tok}` };
  const org = (await (await fetch(`${API}/organizations`, { headers: auth })).json())[0].id;
  const headers = { ...auth, 'X-Organization-Id': org, 'Content-Type': 'application/json' };
  const call = async (method, p, body) => {
    const r = await fetch(`${API}${p}`, { method, headers, body: body ? JSON.stringify(body) : undefined });
    const text = await r.text();
    let json = null; try { json = JSON.parse(text); } catch {}
    return { status: r.status, json, text };
  };
  return { org, call };
}
async function memberOf(a, email) {
  const members = (await a.call('GET', `/organizations/${a.org}/members`)).json;
  return members.find((m) => m.user && m.user.email === email);
}
async function userId(a, email) {
  return (await a.call('GET', '/organization/members')).json.find((u) => u.email === email)?.id;
}

// ── Browser ──────────────────────────────────────────────────────────────
async function launch() {
  try { return await chromium.launch(); }
  catch { return await chromium.launch({ executablePath: '/opt/pw-browsers/chromium' }); }
}
async function signIn(browser, email, { scale = 2, video = null, storageState } = {}) {
  const ctx = await browser.newContext({
    viewport: { width: 1440, height: 900 }, deviceScaleFactor: scale, storageState,
    ...(video ? { recordVideo: { dir: video, size: { width: 1440, height: 900 } } } : {}),
  });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => console.log('[pageerror]', e.message));
  page.setDefaultNavigationTimeout(240000); page.setDefaultTimeout(120000);
  if (storageState) return { ctx, page };
  await page.goto(BASE + '/users/sign-in');
  await page.fill('#email', email);
  await page.fill('#password', process.env.BOW_PW);
  await page.click('button[type=submit]');
  await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 90000 });
  await page.waitForTimeout(1500);
  if (page.url().includes('/onboarding')) {
    await page.getByText('Skip onboarding').click({ timeout: 20000 }).catch(() => {});
    await page.waitForTimeout(2000);
  }
  return { ctx, page };
}
async function openSettings(page) {
  await page.goto(`${BASE}/agents/${agentId}/settings`, { waitUntil: 'networkidle' }).catch(() => {});
  await page.locator('[data-testid=agent-transfer], [data-testid=agent-member-row]').first().waitFor({ timeout: 120000 });
  await page.waitForTimeout(800);
}
const shot = async (page, name) => { await page.screenshot({ path: `${OUT}/${name}.png` }); console.log('shot', name); };
const toTransfer = async (page) => { await page.locator('[data-testid=agent-transfer]').scrollIntoViewIfNeeded(); await page.waitForTimeout(400); };
const toMembers = async (page) => { await page.locator('[data-testid=agent-member-row]').first().scrollIntoViewIfNeeded(); await page.waitForTimeout(400); };
const ownerLine = async (page) => {
  const l = page.locator('[data-testid=agent-transfer-owner]');
  return (await l.count()) ? (await l.innerText()).trim() : null;
};
const memberRows = async (page) =>
  (await page.locator('[data-testid=agent-member-row]').allInnerTexts()).map((t) => t.replace(/\s+/g, ' ').trim());
const canSeeTransfer = async (page) => (await page.locator('[data-testid=agent-transfer]').count()) > 0;

async function pick(page, person) {
  await page.locator('[data-testid=agent-transfer-open]').click();
  await page.locator('[data-testid=agent-transfer-dialog]').waitFor();
  await page.waitForTimeout(500);
  await page.locator('[data-testid=agent-transfer-person]').first().click();
  await page.getByRole('option', { name: person }).first().click();
  await page.waitForTimeout(400);
  console.log('effects:', (await page.locator('[data-testid=agent-transfer-effects]').innerText()).replace(/\n/g, ' | '));
}
async function transferTo(page, person, prefix) {
  await pick(page, person);
  if (prefix) await shot(page, `${prefix}-dialog`);
  await page.locator('[data-testid=agent-transfer-confirm]').click();
  await page.locator('[data-testid=agent-transfer-dialog]').waitFor({ state: 'hidden', timeout: 30000 });
  await page.waitForTimeout(1500);
}

(async () => {
  const browser = await launch();

  if (phase === 'owner-chain') {
    let { page, ctx } = await signIn(browser, 'admin@example.com');
    await openSettings(page);
    await toTransfer(page);
    console.log('admin sees transfer:', await canSeeTransfer(page), '| owner line:', await ownerLine(page));
    await shot(page, 'after-1-admin-danger-zone');
    await transferTo(page, /Dana Cohen/, 'after-2-admin');
    await shot(page, 'after-3-admin-toast');
    await toMembers(page);
    console.log('members:', JSON.stringify(await memberRows(page)));
    await shot(page, 'after-4-members-dana-owner');
    console.log('admin still sees transfer:', await canSeeTransfer(page));
    await ctx.close();

    ({ page, ctx } = await signIn(browser, 'dana.cohen@example.com'));
    await openSettings(page);
    await toTransfer(page);
    console.log('dana sees transfer:', await canSeeTransfer(page), '| owner line:', await ownerLine(page));
    await shot(page, 'after-5-dana-danger-zone');
    await transferTo(page, /Sam Rivera/, 'after-6-dana');
    console.log('dana sees transfer after handing on:', await canSeeTransfer(page));
    await shot(page, 'after-7-dana-no-longer-owner');
    await toMembers(page);
    console.log('members:', JSON.stringify(await memberRows(page)));
    await shot(page, 'after-8-members-sam-owner');
    await ctx.close();

    ({ page, ctx } = await signIn(browser, 'sam.rivera@example.com'));
    await page.goto(`${BASE}/agents`, { waitUntil: 'networkidle' }).catch(() => {});
    await page.getByText('Notifications', { exact: true }).first().click();
    const item = page.getByText(/made you the owner of/).first();
    await item.waitFor({ timeout: 90000 });
    console.log('sam inbox:', (await item.innerText()).trim());
    await shot(page, 'after-9-sam-inbox');
    await ctx.close();
  }

  if (phase === 'recovery') {
    const admin = await api('admin@example.com');
    const sam = await memberOf(admin, 'sam.rivera@example.com');
    if (sam) console.log('remove Sam (the owner) from the org:', (await admin.call('DELETE', `/organizations/${admin.org}/members/${sam.id}`)).status);
    const limited = () => admin.call('PUT', `/folders/agents/${agentId}/inheritance`, { limited_access: true });
    let r = await limited();
    console.log('limited access while the owner is gone:', r.status, r.text.slice(0, 80));

    const { page, ctx } = await signIn(browser, 'admin@example.com');
    await openSettings(page);
    await toTransfer(page);
    console.log('owner line:', await ownerLine(page), '| owner-left warning:', (await page.locator('[data-testid=agent-transfer-owner-left]').count()) > 0);
    await shot(page, 'after-10-owner-left-warning');
    await transferTo(page, /Dana Cohen/, 'after-11-recovery');
    await toTransfer(page);
    console.log('owner line:', await ownerLine(page), '| warning shown:', (await page.locator('[data-testid=agent-transfer-owner-left]').count()) > 0);
    await shot(page, 'after-12-recovered');
    await ctx.close();

    r = await limited();
    console.log('limited access after recovery:', r.status, r.text.slice(0, 80));
    console.log('restore inheritance:', (await admin.call('PUT', `/folders/agents/${agentId}/inheritance`, { limited_access: false })).status);
  }

  if (phase === 'hebrew') {
    const { page, ctx } = await signIn(browser, 'admin@example.com');
    await page.evaluate(() => localStorage.setItem('bow.locale', 'he'));
    await openSettings(page);
    await toTransfer(page);
    console.log('html dir:', await page.evaluate(() => document.documentElement.dir));
    await shot(page, 'after-13-he-danger-zone');
    await pick(page, /.*/);
    await shot(page, 'after-14-he-dialog');
    await ctx.close();
  }

  if (phase === 'stale') {
    const admin = await api('admin@example.com');
    const dana = await userId(admin, 'dana.cohen@example.com');
    const avery = await userId(admin, 'admin@example.com');
    console.log('setup, admin -> Dana:', (await admin.call('POST', `/data_sources/${agentId}/transfer`, { user_id: dana })).status);

    const { page, ctx } = await signIn(browser, 'dana.cohen@example.com');
    await openSettings(page);
    await toTransfer(page);
    await pick(page, /Avery Admin/);
    const r = await admin.call('POST', `/data_sources/${agentId}/transfer`, { user_id: avery });
    console.log('meanwhile, admin -> Avery:', r.status, 'changed', r.json?.changed);
    await page.locator('[data-testid=agent-transfer-confirm]').click();
    await page.waitForTimeout(2500);
    const toasts = (await page.locator('[role=alert], [role=status]').allInnerTexts()).filter(Boolean);
    console.log('toast:', toasts.join(' / ').replace(/\s+/g, ' '));
    console.log('dialog open:', await page.locator('[data-testid=agent-transfer-dialog]').isVisible(), '| transfer control shown:', await canSeeTransfer(page));
    await toMembers(page);
    console.log('members:', JSON.stringify(await memberRows(page)));
    await shot(page, 'after-15-stale-refused');
    await ctx.close();
  }

  if (phase === 'gif') {
    // Sign in off camera, then record a context that starts signed in.
    const login = await signIn(browser, 'dana.cohen@example.com', { scale: 1 });
    await openSettings(login.page);
    const storageState = await login.ctx.storageState();
    await login.ctx.close();
    const admin = await api('admin@example.com');
    console.log('setup, admin -> Dana:', (await admin.call('POST', `/data_sources/${agentId}/transfer`, { user_id: await userId(admin, 'dana.cohen@example.com') })).status);

    const t0 = Date.now();
    const { page, ctx } = await signIn(browser, 'dana.cohen@example.com', { scale: 1, video: OUT, storageState });
    await openSettings(page);
    await toMembers(page);
    const t1 = Date.now();
    await page.waitForTimeout(1800);
    await toTransfer(page);
    await page.waitForTimeout(1200);
    await pick(page, /Avery Admin/);
    await page.waitForTimeout(2600);
    await page.locator('[data-testid=agent-transfer-confirm]').click();
    await page.locator('[data-testid=agent-transfer-dialog]').waitFor({ state: 'hidden', timeout: 30000 });
    await page.waitForTimeout(2200);
    await toMembers(page);
    await page.waitForTimeout(2600);
    console.log('members:', JSON.stringify(await memberRows(page)));
    const video = page.video();
    await ctx.close();
    const trim = Math.max(0, (t1 - t0) / 1000 - 0.3).toFixed(1);
    console.log(`video: ${await video.path()}  (trim the first ${trim}s)`);
    console.log(`ffmpeg -ss ${trim} -i <video> -vf "fps=10,scale=1080:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128[p];[b][p]paletteuse=dither=bayer:bayer_scale=5" transfer-flow.gif`);
  }

  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
