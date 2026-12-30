// UI layer of the trace modal's output speed loop, driven as a signed-in user.
//
//   node tools/agent/trace_speed_ui.mjs <out-dir> <prefix> <report-id> [--no-check]
//
// Opens the report's trace and, for every planner step, compares the tokens
// per second on screen (step list and step detail) with the rate worked out
// from the trace payload the page itself received. --no-check only captures
// (for the "before" shots, where no rate exists).
//
// Captures, at deviceScaleFactor 2:
//   <prefix>-trace.png        the modal with the fastest step selected
//   <prefix>-step-detail.png  that step's timing block, close up
//   <prefix>-step-list.png    the step list, close up
//   <prefix>-no-rate.png      a step too short to time (no rate row)
//   <prefix>-trace-he.png     the modal in Hebrew (RTL)
// The report id comes from tools/agent/trace_speed_live.py. Credentials: BOW_EMAIL / BOW_PASSWORD.
import { createRequire } from 'node:module';
import { mkdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
const require = createRequire(new URL('../../frontend/package.json', import.meta.url));
const { chromium } = require('@playwright/test');

const args = process.argv.slice(2);
const check = !args.includes('--no-check');
const [outDir, prefix, report] = args.filter((a) => !a.startsWith('--'));
if (!outDir || !prefix || !report) {
  console.error('usage: node trace_speed_ui.mjs <out-dir> <prefix> <report-id> [--no-check]');
  process.exit(2);
}
const origin = process.env.BOW_BASE_URL_UI || 'http://localhost:3000';
const email = process.env.BOW_EMAIL || 'admin@example.com';
const password = process.env.BOW_PASSWORD || 'Password123!';
mkdirSync(outDir, { recursive: true });
const catalog = (locale) => JSON.parse(readFileSync(new URL(`../../locales/${locale}.json`, import.meta.url), 'utf8'));

// Cloud sandboxes whose browser build differs from frontend's Playwright pin:
// BOW_CHROMIUM_EXECUTABLE=/opt/pw-browsers/chromium.
const browser = await chromium.launch({ executablePath: process.env.BOW_CHROMIUM_EXECUTABLE || undefined });
const failures = [];
const expect = (cond, msg) => { console.log((cond ? 'PASS ' : 'FAIL ') + msg); if (!cond) failures.push(msg); };

// The same arithmetic as frontend/utils/tokensPerSecond.ts, written out again
// on purpose: the check must not share code with what it checks.
function expectedRate(metrics) {
  const out = metrics?.token_usage?.completion_tokens;
  const window = metrics?.generation_ms ?? (metrics?.total_duration_ms != null && metrics?.first_token_ms != null
    ? metrics.total_duration_ms - metrics.first_token_ms : null);
  if (out == null || window == null || out < 20 || window < 250) return null;
  const rate = out / (window / 1000);
  return rate < 9.95 ? String(Math.round(rate * 10) / 10) : String(Math.round(rate));
}

async function session(locale) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
  await context.addInitScript((loc) => { try { localStorage.setItem('bow.locale', loc) } catch {} }, locale);
  const page = await context.newPage();
  // Planner steps of the trace the page loads, in order: [{ rate }]
  const steps = [];
  page.on('response', async (res) => {
    if (!res.url().includes('/api/') || res.status() !== 200) return;
    const body = await res.json().catch(() => null);
    if (!Array.isArray(body?.completion_blocks) || !body?.agent_execution) return;
    const seen = new Set();
    steps.length = 0;
    for (const b of body.completion_blocks) {
      const pd = b.plan_decision;
      if (!pd || seen.has(pd.id) || !pd.metrics_json?.token_usage) continue;
      seen.add(pd.id);
      steps.push({ rate: expectedRate(pd.metrics_json) });
    }
  });
  await page.goto(`${origin}/users/sign-in`, { waitUntil: 'load', timeout: 180_000 });
  // A dev server compiles the page on its first hit.
  await page.locator('#email').waitFor({ timeout: 180_000 });
  await page.fill('#email', email);
  await page.fill('#password', password);
  await page.click('button[type="submit"]');
  await page.waitForURL((u) => !u.pathname.startsWith('/users/sign-in'), { timeout: 60_000 });
  return { context, page, steps };
}

async function openTrace(page, locale) {
  await page.goto(`${origin}/reports/${report}`, { waitUntil: 'load' });
  // The button speaks the conversation's language (responseT), not always the UI's.
  const title = (l) => catalog(l).reportView.viewAgentTrace;
  await page.locator(`button[title="${title(locale)}"], button[title="${title('en')}"]`).first().click({ timeout: 60_000 });
  await page.locator('[data-testid="step-timing-bar"]').first().waitFor({ timeout: 60_000 });
  await page.waitForTimeout(800);
}

// The modal panel: the widest ancestor of the timeline that still fits the viewport.
async function shootModal(page, path) {
  const clip = await page.locator('[data-testid="step-timing-bar"]').first().evaluate((el) => {
    let best = el;
    for (let n = el; n && n !== document.body; n = n.parentElement) {
      const r = n.getBoundingClientRect();
      if (r.width > 1000 && r.width < window.innerWidth && r.height < window.innerHeight) best = n;
    }
    const r = best.getBoundingClientRect();
    return { x: r.x, y: r.y, width: r.width, height: r.height };
  });
  await page.screenshot({ path, clip });
}

async function shootAround(page, locator, path, pad = 12) {
  const box = await locator.boundingBox();
  await page.screenshot({ path, clip: { x: Math.max(box.x - pad, 0), y: Math.max(box.y - pad, 0),
                                        width: box.width + 2 * pad, height: box.height + 2 * pad } });
}

// The planner steps on screen: timeline rows that carry the step's tokens.
const stepRows = (page) => page.locator('button:has([data-testid="step-tokens-short"])');

async function selectStep(page, row) {
  await row.click();
  const detail = page.locator('[data-testid="step-timing-detail"]');
  await detail.waitFor({ timeout: 30_000 });
  await detail.scrollIntoViewIfNeeded();
  await page.waitForTimeout(300);
  return detail;
}

async function run(locale, shots) {
  const { context, page, steps } = await session(locale);
  await openTrace(page, locale);
  const rows = stepRows(page);
  const n = await rows.count();
  const unit = catalog(locale).traceModal.tokensPerSecond || '{rate}';
  const shown = (rate) => unit.replace('{rate}', rate);
  if (check) {
    expect(n === steps.length && n > 0, `${locale}: ${n} planner steps on screen, ${steps.length} in the trace payload`);
    for (let i = 0; i < n; i++) {
      const want = steps[i]?.rate ?? null;
      const short = rows.nth(i).locator('[data-testid="step-speed-short"]');
      const listText = await short.count() ? (await short.innerText()).trim() : null;
      const detail = await selectStep(page, rows.nth(i));
      const row = detail.locator('[data-testid="step-speed"]');
      const detailText = await row.count() ? (await row.locator('span').last().innerText()).trim() : null;
      const wantText = want === null ? null : shown(want);
      expect(listText === wantText && detailText === wantText,
        `${locale} step ${i + 1}: list "${listText}", detail "${detailText}", expected "${wantText}"`);
    }
  }
  await shots({ page, rows, steps, n });
  await context.close();
}

await run('en', async ({ page, rows, steps, n }) => {
  // The fastest step, else the one with the longest reply; and one with no rate.
  const rates = steps.map((s) => (s.rate === null ? -1 : Number(s.rate)));
  const fastest = check && Math.max(...rates) > 0 ? rates.indexOf(Math.max(...rates)) : Math.min(2, n - 1);
  const none = check && rates.includes(-1) ? rates.indexOf(-1) : Math.min(1, n - 1);
  const detail = await selectStep(page, rows.nth(fastest));
  await shootModal(page, join(outDir, `${prefix}-trace.png`));
  await shootAround(page, detail, join(outDir, `${prefix}-step-detail.png`));
  await shootAround(page, rows.first().locator('xpath=..'), join(outDir, `${prefix}-step-list.png`));
  await shootAround(page, await selectStep(page, rows.nth(none)), join(outDir, `${prefix}-no-rate.png`));
});

await run('he', async ({ page, rows, n }) => {
  await selectStep(page, rows.nth(Math.min(2, n - 1)));
  await shootModal(page, join(outDir, `${prefix}-trace-he.png`));
});

await browser.close();
console.log(`captured ${prefix} shots in ${outDir}`);
process.exit(failures.length ? 1 : 0);
