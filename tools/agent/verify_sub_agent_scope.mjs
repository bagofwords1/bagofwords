// Live UI loop for sub-agent scope (docs/feedback-loops/sub-agent-scope.md):
// a real user signs in, opens a report scoped to the Company folder (and then
// an Auto report), and asks for one sub-agent per region folder. The parent
// model (a real LLM) chooses the delegate calls; we watch the delegate cards
// show each child's scope, wait for the fan-in, and screenshot each stage.
// The DB-level check (each child's exposure) is check_sub_agent_scope.py.
//
// Requires: boot_stack.sh, seed_org.py, setup_haiku_llm.py, then
//   seed_sub_agent_scope.py > seed.json
// Run from frontend/:
//   SEED_JSON=../path/seed.json node ../tools/agent/verify_sub_agent_scope.mjs
import { createRequire } from 'node:module';
// Plain `require` resolution, so the pre-installed Playwright is found from any directory.
const { chromium } = createRequire(import.meta.url)('playwright');
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';

const OUT = process.env.EVIDENCE_DIR || '../media/pr/sub-agent-scope';
mkdirSync(OUT, { recursive: true });
const BASE = process.env.BOW_FRONTEND_URL || 'http://localhost:3000';
const EMAIL = process.env.BOW_ADMIN_EMAIL || 'admin@example.com';
const PASSWORD = process.env.BOW_ADMIN_PASSWORD || 'Password123!';
const SEED = JSON.parse(readFileSync(process.env.SEED_JSON, 'utf8'));
const MODES = (process.env.SCOPE_MODES || 'folder,auto,split').split(',');

// A user names the folder as the Knowledge Explorer shows it.
const PROMPT = `What was total revenue in each sales region last month? Investigate each region separately `
  + `with its own sub-agent, one per region folder under ${SEED.paths.sales}, and give me both totals.`;

const log = (...a) => console.log(new Date().toISOString().slice(11, 19), ...a);
let n = 0;
async function shot(page, name, caption) {
  await page.waitForTimeout(600);
  n += 1;
  const file = `${OUT}/${String(n).padStart(2, '0')}-${name}.png`;
  await page.screenshot({ path: file });
  log(`📸 ${file} — ${caption}`);
}

const browser = await chromium.launch({ args: ['--no-proxy-server'] });
const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
const page = await context.newPage();
page.on('pageerror', (e) => log('PAGE ERROR:', e.message));

await page.goto(`${BASE}/users/sign-in`, { waitUntil: 'domcontentloaded', timeout: 300000 });
await page.fill('#email', EMAIL);
await page.fill('#password', PASSWORD);
await page.click('button[type="submit"]');
await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 60000 });
log('signed in');

const token = await page.evaluate(async (c) => {
  const r = await fetch('/api/auth/jwt/login', { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: `username=${encodeURIComponent(c.email)}&password=${encodeURIComponent(c.password)}` });
  return (await r.json()).access_token;
}, { email: EMAIL, password: PASSWORD });
const api = async (path, init = {}) => page.evaluate(async ({ t, org, path, init }) => {
  const r = await fetch(path, { ...init, headers: { Authorization: `Bearer ${t}`, 'X-Organization-Id': org, 'Content-Type': 'application/json' } });
  const text = await r.text();
  try { return { status: r.status, body: JSON.parse(text) }; } catch { return { status: r.status, body: text }; }
}, { t: token, org: SEED.org_id, path, init });

const results = {};
// 'split': one sub-agent per top-level folder, where Sales holds two agents in
// two subfolders, so a folder delegation is the natural call.
const SPLIT_PROMPT = `Two separate questions, one sub-agent per folder: (1) total revenue last month across `
  + `everything under ${SEED.paths.sales}, and (2) the total budget under ${SEED.paths.sales.replace(/Sales$/, 'Finance')}.`;
for (const mode of MODES) {
// 'folders': the user asks for the folder scoping explicitly, so the child's
// scope and folder knowledge come from delegate(folders=[...]).
const FOLDERS_PROMPT = PROMPT + ' Scope each sub-agent to its region folder (not to individual agents), '
  + 'so it follows that folder\'s rules.';
  const prompt = mode === 'split' ? SPLIT_PROMPT : mode === 'folders' ? FOLDERS_PROMPT : PROMPT;
  const body = mode !== 'auto'
    ? { title: `Regions (folder) ${SEED.tag}`, files: [], agent_folder_id: SEED.folders.company }
    : { title: `Regions (auto) ${SEED.tag}`, files: [], data_sources: [] };
  const report = (await api('/api/reports', { method: 'POST', body: JSON.stringify(body) })).body;
  log(mode, 'report', report.id);
  results[mode] = { report_id: report.id };

  await page.goto(`${BASE}/sessions/${report.id}`, { waitUntil: 'domcontentloaded', timeout: 300000 });
  const input = page.locator('div.mention-input-field[contenteditable="true"]').first();
  await input.waitFor({ state: 'visible', timeout: 420000 });
  await page.waitForTimeout(2500);
  await input.fill(prompt);
  await input.press('Enter');

  await page.locator('[data-testid^="delegate-card-"]').first().waitFor({ state: 'visible', timeout: 300000 });
  await page.waitForTimeout(3000);
  await shot(page, `${mode}-wave-launched`, `${mode} report: the parent launched its sub-agents`);

  // Wait for the wave to fan in (API), then for the synthesis to finish.
  const deadline = Date.now() + 15 * 60 * 1000;
  let wave = null;
  while (Date.now() < deadline) {
    const d = (await api(`/api/reports/${report.id}/sub-agents`)).body;
    wave = d?.waves?.[d.waves.length - 1];
    if (wave && ['done', 'timed_out', 'stopped'].includes(wave.status)) break;
    await page.waitForTimeout(5000);
  }
  log(mode, 'wave', wave?.status, (wave?.sub_agents || []).map((s) => `${s.title}:${s.status}`).join(', '));
  await page.locator('.thinking-shimmer').waitFor({ state: 'detached', timeout: 600000 }).catch(() => {});
  await page.waitForTimeout(4000);

  // The parent's tool calls sit in its folded "Worked for …" trace: open it,
  // then open every delegate card so its scope line shows.
  const folds = page.locator('text=/^Worked for/');
  for (let i = 0; i < await folds.count(); i++) {
    await folds.nth(i).click().catch(() => {});
    await page.waitForTimeout(500);
  }
  const cards = page.locator('[data-testid^="delegate-card-"]');
  const count = await cards.count();
  for (let i = 0; i < count; i++) {
    const head = cards.nth(i).locator('button.tool-call-control').first();
    if ((await head.getAttribute('aria-expanded').catch(() => null)) !== 'true') await head.click().catch(() => {});
    await page.waitForTimeout(400);
  }
  await cards.first().scrollIntoViewIfNeeded().catch(() => {});
  await page.waitForTimeout(1200);
  const scopes = await page.locator('[data-testid="delegate-scope"]').allInnerTexts();
  log(mode, 'scope lines:', JSON.stringify(scopes));
  await shot(page, `${mode}-cards-scope`, `${mode} report: each delegate card shows the folder its child was limited to`);
  await page.mouse.wheel(0, 4000);
  await page.waitForTimeout(1200);
  await shot(page, `${mode}-answer`, `${mode} report: the synthesized answer`);
  results[mode] = { ...results[mode], wave_status: wave?.status, cards: count, scopes,
    sub_agents: (wave?.sub_agents || []).map((s) => ({ id: s.sub_agent_id, title: s.title, status: s.status, outcome: s.outcome })) };
}

writeFileSync(`${OUT}/results.json`, JSON.stringify(results, null, 2));
log('results →', `${OUT}/results.json`);
await browser.close();
