// UI evidence for `llm.decide` (docs/feedback-loops/2026-12-14-sandbox-llm-decisions-v2.md).
//
//   node tools/agent/sandbox_llm_decisions_ui.mjs settings <outdir> [locale]
//       AI settings: the default decision model picker and the sandbox llm caps.
//   node tools/agent/sandbox_llm_decisions_ui.mjs run <outdir> [locale] [prompt]
//       Asks the agent (real chat model + real decision model) to label every
//       track of the demo Music Store; screenshots the create_data card while
//       its `llm` progress streams ("Asking <model>: done / total values"),
//       then the finished answer. Frames: <outdir>/frame-NN.png.
//
// Env: BOW_EMAIL, BOW_PASSWORD (default admin@example.com / Password123!),
//      BOW_ORIGIN (default http://localhost:3000).
import { createRequire } from 'node:module';
import { mkdirSync } from 'node:fs';
const requireFromFrontend = createRequire(new URL('../../frontend/package.json', import.meta.url));
const { chromium } = requireFromFrontend('@playwright/test');

const ORIGIN = process.env.BOW_ORIGIN || 'http://localhost:3000';
const EMAIL = process.env.BOW_EMAIL || 'admin@example.com';
const PASSWORD = process.env.BOW_PASSWORD || 'Password123!';
const [cmd, outdir, locale = 'en', promptArg] = process.argv.slice(2);
if (!cmd || !outdir) { console.error('usage: settings|run <outdir> [locale] [prompt]'); process.exit(2); }
mkdirSync(outdir, { recursive: true });
const log = (...a) => console.error(new Date().toISOString().slice(11, 19), ...a);

const PROMPT = promptArg || (
  'Using llm.decide in code, look at every track in the Track table (name, composer, genre, milliseconds) ' +
  'and answer three questions per track in one call: mood (choice: love, party, sad, angry, other), ' +
  'is_instrumental (predicate: is it likely an instrumental piece?), and energy (score 1-5). ' +
  'Return a table of mood with the number of tracks, the share that is instrumental and the average energy.'
);

const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' });
const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 });
await context.addInitScript((loc) => { try { localStorage.setItem('bow.locale', loc) } catch {} }, locale);
const page = await context.newPage();
page.on('pageerror', (e) => log('PAGE ERROR:', e.message));
await page.goto(`${ORIGIN}/users/sign-in`, { waitUntil: 'domcontentloaded', timeout: 180000 });
await page.locator('#email').waitFor({ timeout: 120000 });
await page.fill('#email', EMAIL);
await page.fill('#password', PASSWORD);
await page.click('button[type="submit"]');
await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 60000 });
log('signed in');

async function api(path, opts = {}) {
  return page.evaluate(async ({ path, opts, email, password }) => {
    const t = (await (await fetch('/api/auth/jwt/login', {
      method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: `username=${encodeURIComponent(email)}&password=${encodeURIComponent(password)}`,
    })).json()).access_token;
    const org = (await (await fetch('/api/organizations', { headers: { Authorization: `Bearer ${t}` } })).json())[0].id;
    const r = await fetch(`/api${path}`, {
      ...opts, headers: { Authorization: `Bearer ${t}`, 'X-Organization-Id': org, 'Content-Type': 'application/json' },
    });
    return r.json();
  }, { path, opts, email: EMAIL, password: PASSWORD });
}

async function openSection(key) {
  const section = page.locator(`[data-testid="ai-section-${key}"]`);
  await section.waitFor({ timeout: 60000 });
  const toggle = section.locator('button[aria-expanded]').first();
  if ((await toggle.getAttribute('aria-expanded')) !== 'true') await toggle.click();
  await page.waitForTimeout(800);
  return section;
}

if (cmd === 'settings') {
  await page.goto(`${ORIGIN}/settings/ai_settings`, { waitUntil: 'domcontentloaded', timeout: 180000 });
  await page.waitForTimeout(3000);
  const tools = await openSection('tools');
  const picker = page.locator('[data-testid="ai-setting-default_decision_model_id"]');
  await picker.waitFor({ timeout: 60000 });
  await picker.scrollIntoViewIfNeeded();
  await picker.screenshot({ path: `${outdir}/default-decision-model-${locale}.png` });
  // The open picker lists the org's decision models.
  await picker.locator('[data-testid="default-decision-model-select"]').click().catch(() => {});
  await page.waitForTimeout(600);
  await tools.screenshot({ path: `${outdir}/tools-section-${locale}.png` });
  await page.keyboard.press('Escape');
  const sandbox = await openSection('sandbox');
  await sandbox.scrollIntoViewIfNeeded();
  await sandbox.screenshot({ path: `${outdir}/sandbox-section-${locale}.png` });
  log('saved settings shots');
} else if (cmd === 'run') {
  const dss = await api('/data_sources');
  const ds = dss.find((d) => /music|chinook/i.test(d.name)) || dss[0];
  const report = await api('/reports', { method: 'POST', body: JSON.stringify({ title: 'Track moods (llm.decide)', files: [], data_sources: [ds.id] }) });
  log('report', report.id, 'source', ds.name);
  await page.goto(`${ORIGIN}/sessions/${report.id}`, { waitUntil: 'domcontentloaded' });
  const input = page.locator('div.mention-input-field[contenteditable="true"]').first();
  await input.waitFor({ state: 'visible', timeout: 120000 });
  await page.waitForTimeout(2500);
  await input.fill(PROMPT);
  await input.press('Enter');
  log('prompt sent');
  const progress = page.locator('[data-testid="llm-progress"], [data-testid="llm-progress-header"]').first();
  let n = 0;
  let seen = 0;
  const end = Date.now() + 600000;
  let opened = false;
  while (Date.now() < end) {
    // A live run folds its tool cards behind "Working…": open it once.
    const toggle = page.locator('[data-testid="run-fold-toggle"]').last();
    if (!opened && await toggle.isVisible().catch(() => false)) {
      if ((await toggle.getAttribute('aria-expanded')) !== 'true') await toggle.click().catch(() => {});
      opened = true;
    }
    const visible = await progress.isVisible().catch(() => false);
    if (visible) {
      seen += 1;
      const text = await progress.innerText().catch(() => '');
      log('progress:', text);
      await progress.scrollIntoViewIfNeeded().catch(() => {});
      await page.screenshot({ path: `${outdir}/frame-${String(n++).padStart(2, '0')}.png` });
      await page.waitForTimeout(700);
      continue;
    }
    if (process.env.DEBUG_SHOTS && n < 60) {
      const info = await page.evaluate(() => ({
        toggles: [...document.querySelectorAll('[data-testid="run-fold-toggle"]')].map((e) => [e.getAttribute('aria-expanded'), e.textContent.trim().slice(0, 60)]),
        shimmer: [...document.querySelectorAll('.tool-shimmer')].map((e) => e.textContent.trim().slice(0, 80)),
      }));
      log('debug', JSON.stringify(info));
      await page.screenshot({ path: `${outdir}/debug-${String(n++).padStart(2, '0')}.png` });
    }
    const busy = await page.locator('.thinking-shimmer').count();
    if (!busy && seen) break;
    if (!busy && Date.now() > end - 590000 && n === 0) {
      // nothing running yet
    }
    await page.waitForTimeout(500);
  }
  await page.locator('.thinking-shimmer').waitFor({ state: 'detached', timeout: 600000 }).catch(() => {});
  await page.waitForTimeout(3000);
  await page.keyboard.press('End');
  await page.screenshot({ path: `${outdir}/final-${locale}.png`, fullPage: false });
  console.log(JSON.stringify({ report: report.id, progress_frames: seen }));
}
await browser.close();
