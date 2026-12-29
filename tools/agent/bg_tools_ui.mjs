// Background tool runs, UI loop (C): docs/feedback-loops/2026-12-14-background-tools.md.
// Drives one long probe on /reports/:id with bg_tools_stub_llm.py ("run the
// long probe": 120 × 1 s, wait_s=280, so it stays inline) and captures:
//   1-inline-30s      the clock, no button yet
//   2-inline-65s      "Run in background" after 60 s
//   3-background      the chip (elapsed, the tool's own progress text, Stop) after the click
//   4-stopped         after Stop: the agent's wake strip reports it
// The backend must run with TESTING=true (the probe is a debug tool) and the
// org setting enable_background_tools on (bg_tools_loop.py turns it on).
//
//   cd frontend && node ../tools/agent/bg_tools_ui.mjs <out-dir> [label]
//
// Env: BOW_ORIGIN (default http://localhost:3000), BOW_EMAIL, BOW_PASSWORD,
//      FEATURE_OFF=1 (the "before" shot: setting off, one capture at 65 s), BOW_LOCALE (e.g. he), BOW_PROMPT (e.g. 'הרץ את הבדיקה הארוכה'), VIDEO=1 (record to <out-dir>/video/*.webm).
import { createRequire } from 'node:module';
import { mkdirSync } from 'node:fs';

const { chromium } = createRequire(import.meta.url)('playwright');
const [OUT = 'bg-tools-shots', LABEL = 'after'] = process.argv.slice(2);
const BASE = process.env.BOW_ORIGIN || 'http://localhost:3000';
mkdirSync(OUT, { recursive: true });
const log = (...a) => console.log('[bg-tools-ui]', ...a);
const failures = [];
const expect = (ok, what) => { log(ok ? 'PASS' : 'FAIL', what); if (!ok) failures.push(what); };

const browser = await chromium.launch();
const context = await browser.newContext({
  viewport: { width: 1180, height: 820 },
  deviceScaleFactor: 2,
  ...(process.env.VIDEO ? { recordVideo: { dir: `${OUT}/video`, size: { width: 1180, height: 820 } } } : {}),
});
if (process.env.BOW_LOCALE) {
  await context.addInitScript((l) => localStorage.setItem('bow.locale', l), process.env.BOW_LOCALE);
}
const page = await context.newPage();
page.setDefaultNavigationTimeout(240000);
page.on('pageerror', (e) => log('pageerror', e.message));

const strip = page.locator('[data-testid="tool-job-strip"]').first();
const shot = async (name) => {
  // Frame the conversation's last tool card.
  await strip.scrollIntoViewIfNeeded().catch(() => {});
  await page.screenshot({ path: `${OUT}/${LABEL}-${name}.png` });
  log('shot', name);
};

await page.goto(`${BASE}/users/sign-in`);
await page.fill('#email', process.env.BOW_EMAIL || 'admin@example.com');
await page.fill('#password', process.env.BOW_PASSWORD || 'Password123!');
await page.click('button[type="submit"]');
await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 60000 });
if (page.url().includes('/onboarding')) {
  const skip = page.getByRole('button', { name: 'Skip onboarding' });
  if (await skip.isVisible({ timeout: 10000 }).catch(() => false)) await skip.click();
  await page.waitForURL((u) => !u.pathname.includes('onboarding'), { timeout: 30000 }).catch(() => {});
}

const featureOff = !!process.env.FEATURE_OFF;
const reportId = await page.evaluate(async (featureOff) => {
  const token = decodeURIComponent((document.cookie.match(/(?:^|; )auth\.token=([^;]*)/) || [])[1] || '');
  const auth = token.startsWith('Bearer') ? token : `Bearer ${token}`;
  const orgs = await (await fetch('/api/organizations', { headers: { Authorization: auth } })).json();
  const H = { Authorization: auth, 'X-Organization-Id': orgs[0].id, 'Content-Type': 'application/json' };
  // A fresh database still has onboarding open; it would redirect the report.
  await fetch('/api/organization/onboarding', { method: 'PUT', headers: H, body: JSON.stringify({ dismissed: true }) });
  await fetch('/api/organization/settings', { method: 'PUT', headers: H, body: JSON.stringify({ config: { enable_background_tools: { value: !featureOff } } }) });
  // The composer needs a data source (the probe itself reads none).
  const ds = await (await fetch('/api/data_sources', { headers: H })).json();
  const r = await fetch('/api/reports', { method: 'POST', headers: H, body: JSON.stringify({ title: 'Long probe', data_sources: ds.length ? [ds[0].id] : [], files: [] }) });
  return (await r.json()).id;
}, featureOff);
log('report', reportId);
await page.goto(`${BASE}/sessions/${reportId}`);
const box = page.locator('.mention-input-field').first();
await box.waitFor({ state: 'visible', timeout: 120000 });
await page.waitForTimeout(1500);
await box.click();
await box.fill(process.env.BOW_PROMPT || 'Please run the long probe.');
const send = page.locator('button.w-7.h-7.rounded-full:not([disabled])').last();
if (await send.isVisible({ timeout: 5000 }).catch(() => false)) await send.click();
else { await page.screenshot({ path: `${OUT}/debug-composer.png` }); await box.press('Enter'); }
const t0 = Date.now();
log('sent');

if (featureOff) {
  // "Before": the setting off is today's behaviour. The same long step runs
  // attached: no clock, no button, the run can only be waited out or stopped.
  await page.waitForTimeout(Math.max(0, 65000 - (Date.now() - t0)));
  expect((await page.locator('[data-testid="tool-job-strip"]').count()) === 0, 'feature off: no strip at 65 s');
  await page.screenshot({ path: `${OUT}/${LABEL}-2-inline-65s.png` });
  log('shot', '2-inline-65s');
  await page.evaluate(async () => {  // leave the setting on for the next run
    const token = decodeURIComponent((document.cookie.match(/(?:^|; )auth\.token=([^;]*)/) || [])[1] || '');
    const auth = token.startsWith('Bearer') ? token : `Bearer ${token}`;
    const orgs = await (await fetch('/api/organizations', { headers: { Authorization: auth } })).json();
    const H = { Authorization: auth, 'X-Organization-Id': orgs[0].id, 'Content-Type': 'application/json' };
    await fetch('/api/organization/settings', { method: 'PUT', headers: H, body: JSON.stringify({ config: { enable_background_tools: { value: true } } }) });
  });
  await browser.close();
  process.exit(failures.length ? 1 : 0);
}
await strip.waitFor({ state: 'visible', timeout: 60000 });
expect(Date.now() - t0 >= 9000, 'nothing shows for the first 10 s');
await page.waitForTimeout(Math.max(0, 30000 - (Date.now() - t0)));
expect(await page.locator('[data-testid="tool-job-elapsed"]').isVisible(), 'clock visible at 30 s');
expect(!(await page.locator('[data-testid="tool-job-run-in-background"]').isVisible()), 'no button at 30 s');
await shot('1-inline-30s');

const button = page.locator('[data-testid="tool-job-run-in-background"]');
await button.waitFor({ state: 'visible', timeout: 60000 });
const shownAt = (Date.now() - t0) / 1000;
expect(shownAt >= 58 && shownAt < 75, `button appears at ~60 s (${shownAt.toFixed(0)} s)`);
await page.waitForTimeout(2500);
await shot('2-inline-65s');

const clickAt = Date.now();
await button.click();
const chip = page.locator('[data-testid="tool-job-background-chip"]');
await chip.waitFor({ state: 'visible', timeout: 15000 });
const detachS = (Date.now() - clickAt) / 1000;
expect(detachS < 5, `chip within 5 s of the click (${detachS.toFixed(1)} s)`);
// The turn ends: the composer is free again while the step keeps running.
await page.waitForTimeout(7000);
if (!(await chip.isVisible())) {
  await page.screenshot({ path: `${OUT}/debug-after-click.png` });
  log('debug: chip gone; strips on page:', await page.locator('[data-testid="tool-job-strip"]').count(),
      await page.evaluate(() => [...document.querySelectorAll('[data-testid="tool-job-strip"]')].map((e) => e.getAttribute('data-status'))));
}
const chipText = await chip.innerText();
expect(/\d+m\d+s|\d+s/.test(chipText) && !/%/.test(chipText), `chip shows elapsed and no percentage (${chipText.replace(/\s+/g, ' ')})`);
expect(!(await page.locator('[data-testid="tool-job-strip"] [role="progressbar"]').count()), 'no progress bar');
await shot('3-background');

const stopAt = Date.now();
await page.locator('[data-testid="tool-job-stop"]').click();
// Once stopped the step is no longer live work: the run fold tucks its card
// away and the agent's wake strip reports the outcome under the answer.
const wakeStrip = page.getByText(/Background step stopped|שלב שרץ ברקע נעצר|Paso en segundo plano detenido/).first();
await wakeStrip.waitFor({ state: 'visible', timeout: 45000 });
expect(true, `wake strip reports the stop (${((Date.now() - stopAt) / 1000).toFixed(1)} s after Stop)`);
expect(!(await chip.isVisible()), 'background chip gone once stopped');
await page.waitForTimeout(4000);
await wakeStrip.scrollIntoViewIfNeeded().catch(() => {});
await page.screenshot({ path: `${OUT}/${LABEL}-4-stopped.png` });
log('shot', '4-stopped');


await context.close();
await browser.close();
log(failures.length ? `FAILED: ${failures.join('; ')}` : 'all checks passed');
process.exit(failures.length ? 1 : 0);
