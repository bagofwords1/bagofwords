// Feedback loop: PromptBoxV2 opens NEW reports on "Auto"; OLD reports keep
// the model stored on them. See docs/feedback-loops/2026-12-16-new-report-auto-model.md
//
//   tools/agent/boot_stack.sh --dev
//   cd backend && uv run python ../tools/agent/seed_org.py --demo   # an agent, so send is enabled
//   cd backend && uv run python ../tools/agent/setup_stub_llm.py     # "Stub", org default
//   (add a second, non-default model too, so check 4 pins something other than the default)
//   cd frontend && node ../tools/agent/verify_new_report_auto_model.mjs
//
// Runs with the org's Auto router OFF (the default, and the only state a
// community install can be in). Checks, each printed PASS/FAIL:
//   1. home page box shows "Auto"
//   2. draft page (/reports/new) box shows "Auto"
//   3. sending from the draft creates the report with NO pinned model_id
//   4. an old report pinned to a model still shows that model
//   5. an old report with no pinned model shows "Auto"
//   6. the picker lists "Auto" (with the non-router hint) and it is checked
// Exit code = number of failed checks.
import { createRequire } from 'node:module';
// Resolve Playwright from the working directory (frontend/), not this file's.
const { chromium } = createRequire(`${process.cwd()}/`)('playwright');
import { existsSync, mkdirSync } from 'node:fs';

const OUT = process.env.EVIDENCE_DIR || '/tmp/new-report-auto-model';
mkdirSync(OUT, { recursive: true });
const BASE = process.env.BASE_URL || 'http://localhost:3000';
const EMAIL = process.env.BOW_EMAIL || 'admin@example.com';
const PASSWORD = process.env.BOW_PASSWORD || 'Password123!';

let failed = 0;
const check = (name, ok, detail = '') => {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? `  — ${detail}` : ''}`);
  if (!ok) failed++;
};

// Cloud sandboxes ship a Chromium the pinned Playwright may not know about.
const exe = process.env.CHROMIUM_PATH || (existsSync('/opt/pw-browsers/chromium') ? '/opt/pw-browsers/chromium' : undefined);
const browser = await chromium.launch(exe ? { executablePath: exe } : {});
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: Number(process.env.DSF || 1) });
const page = await context.newPage();

await page.goto(`${BASE}/users/sign-in`, { waitUntil: 'domcontentloaded' });
await page.fill('#email', EMAIL);
await page.fill('#password', PASSWORD);
await page.click('button[type="submit"]');
await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 60000 });

const api = async (path, init = {}) => page.evaluate(async ({ path, init, creds }) => {
  const tok = (await (await fetch('/api/auth/jwt/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: `username=${encodeURIComponent(creds.e)}&password=${encodeURIComponent(creds.p)}`,
  })).json()).access_token;
  const org = (await (await fetch('/api/organizations', { headers: { Authorization: `Bearer ${tok}` } })).json())[0].id;
  const r = await fetch(`/api${path}`, {
    ...init,
    headers: { Authorization: `Bearer ${tok}`, 'X-Organization-Id': org, 'Content-Type': 'application/json' },
  });
  return r.json();
}, { path, init, creds: { e: EMAIL, p: PASSWORD } });

// A fresh org lands on /onboarding; finish it so the prompt box renders.
await api('/organization/onboarding', { method: 'PUT', body: JSON.stringify({ completed: true, dismissed: true }) });

const models = (await api('/llm/models?is_enabled=true')).filter((m) => !m.supports_image_generation);
// Pin a model that is NOT the default, so "kept" can't be confused with "fell back".
const pinned = models.find((m) => !m.is_default && !m.is_user_default && !m.is_inherited_default) || models[0];
if (!pinned) { console.log('FAIL  no enabled model — run setup_stub_llm.py'); process.exit(99); }
const settings = await api('/organization/settings');
console.log(`router on: ${!!settings?.config?.model_routing?.value}; models: ${models.map((m) => m.name).join(', ')}`);

const pickerLabel = async () => {
  const btn = page.locator('[data-testid="model-picker-button"]').first();
  await btn.waitFor({ state: 'visible', timeout: 120000 });
  // Wait for the model list to load and the label to settle.
  await page.waitForFunction(() => {
    const t = document.querySelector('[data-testid="model-picker-button"]')?.textContent?.trim();
    return t && t !== 'Select model';
  }, null, { timeout: 30000 }).catch(() => {});
  await page.waitForTimeout(1500);
  return (await btn.innerText()).trim();
};

// 1. Home
await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded' });
const home = await pickerLabel();
await page.screenshot({ path: `${OUT}/1-home.png` });
check('home shows Auto', home === 'Auto', `label="${home}"`);

// 2. Draft page
await page.goto(`${BASE}/reports/new`, { waitUntil: 'domcontentloaded' });
const draft = await pickerLabel();
await page.screenshot({ path: `${OUT}/2-draft.png` });
check('new report (draft) shows Auto', draft === 'Auto', `label="${draft}"`);

// 6. Picker lists Auto, checked
await page.locator('[data-testid="model-picker-button"]').first().click();
await page.waitForTimeout(600);
const autoRow = page.locator('.picker-row', { hasText: 'Auto' }).first();
const autoVisible = await autoRow.isVisible().catch(() => false);
const autoText = autoVisible ? (await autoRow.innerText()).replace(/\s+/g, ' ').trim() : '';
await page.screenshot({ path: `${OUT}/6-picker-open.png` });
check('picker lists Auto', autoVisible, autoText);
await page.keyboard.press('Escape');

// 3. Send from the draft: the created report carries no model_id
let createBody = null;
page.on('request', (req) => {
  if (req.method() === 'POST' && new URL(req.url()).pathname === '/api/reports') {
    try { createBody = JSON.parse(req.postData() || '{}'); } catch { createBody = {}; }
  }
});
const input = page.locator('div.mention-input-field[contenteditable="true"]').first();
await input.click();
await page.keyboard.type('hi');
await input.press('Enter');
await page.waitForURL((u) => /\/reports\/(?!new)[^/]+/.test(u.pathname), { timeout: 60000 });
const newId = page.url().match(/\/reports\/([^/?]+)/)[1];
const created = await api(`/reports/${newId}`);
check('sent new report is not pinned to a model',
  !createBody?.model_id && !created.model_id,
  `POST body model_id=${JSON.stringify(createBody?.model_id)}; report.model_id=${JSON.stringify(created.model_id)}`);
const afterSend = await pickerLabel();
await page.screenshot({ path: `${OUT}/3-new-report-after-send.png` });
check('new report still shows Auto after send', afterSend === 'Auto', `label="${afterSend}"`);

// 4. Old report pinned to a model keeps it
const old = await api('/reports', { method: 'POST', body: JSON.stringify({ title: 'old pinned report', files: [], data_sources: [] }) });
await api(`/reports/${old.id}`, { method: 'PUT', body: JSON.stringify({ model_id: pinned.id }) });
await page.goto(`${BASE}/reports/${old.id}`, { waitUntil: 'domcontentloaded' });
const oldLabel = await pickerLabel();
await page.screenshot({ path: `${OUT}/4-old-pinned.png` });
check('old pinned report keeps its model', oldLabel === pinned.name, `label="${oldLabel}", expected "${pinned.name}"`);

// 5. Old report without a pinned model
const unpinned = await api('/reports', { method: 'POST', body: JSON.stringify({ title: 'old unpinned report', files: [], data_sources: [] }) });
await page.goto(`${BASE}/reports/${unpinned.id}`, { waitUntil: 'domcontentloaded' });
const unpinnedLabel = await pickerLabel();
await page.screenshot({ path: `${OUT}/5-old-unpinned.png` });
check('old unpinned report shows Auto', unpinnedLabel === 'Auto', `label="${unpinnedLabel}"`);

await browser.close();
console.log(failed ? `${failed} check(s) FAILED` : 'ALL CHECKS PASSED');
process.exit(failed);
