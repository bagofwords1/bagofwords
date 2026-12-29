// Screenshots for docs/feedback-loops/prehook-decisions.md: the pre-hook
// decisions in a report and in its trace.
//
//   cd frontend
//   node ../tools/agent/prehook_decisions_ui.mjs <report_id> <out_dir> [--dark]
//
// Env: BOW_EMAIL, BOW_PASSWORD, BOW_ORIGIN (default http://localhost:3000),
// PW_CHROMIUM (default /opt/pw-browsers/chromium; unset it in a DevBox).
import { createRequire } from 'node:module';
// Resolved from the working directory (frontend/), not from tools/agent/.
const { chromium } = createRequire(`${process.cwd()}/`)('playwright');
import { mkdirSync } from 'node:fs';

const [reportId, outDir, ...rest] = process.argv.slice(2);
if (!reportId || !outDir) {
  console.error('usage: node prehook_decisions_ui.mjs <report_id> <out_dir> [--dark]');
  process.exit(2);
}
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
const email = process.env.BOW_EMAIL || 'admin@example.com';
const password = process.env.BOW_PASSWORD || 'Password123!';
const dark = rest.includes('--dark');
mkdirSync(outDir, { recursive: true });

const launch = process.env.BOW_SANDBOX_DEVBOX === '1' ? {} : { executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' };
const browser = await chromium.launch(launch);
const context = await browser.newContext({
  viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2, colorScheme: dark ? 'dark' : 'light',
});
const page = await context.newPage();
const shot = (name) => page.screenshot({ path: `${outDir}/${name}${dark ? '-dark' : ''}.png` });

await page.goto(`${origin}/users/sign-in`, { waitUntil: 'networkidle' }).catch(() => {});
await page.fill('#email', email);
await page.fill('#password', password);
await Promise.all([
  page.waitForNavigation({ waitUntil: 'networkidle' }).catch(() => {}),
  page.click('button[type=submit]'),
]);
await page.waitForTimeout(1500);
try {
  if (page.url().includes('/onboarding')) {
    await page.getByText('Skip onboarding', { exact: false }).click({ timeout: 4000 });
    await page.waitForTimeout(1500);
  }
} catch {}

await page.goto(`${origin}/sessions/${reportId}`, { waitUntil: 'networkidle' }).catch(() => {});
await page.waitForTimeout(4000);

// The run folds its steps once it settles: open it so the steps show.
const decisions = page.locator('[data-testid^="decision-"]');
if (!(await decisions.count())) {
  const fold = page.locator('[data-testid="run-fold-toggle"], button:has-text("step")').first();
  if (await fold.count()) { await fold.click().catch(() => {}); await page.waitForTimeout(800); }
}
console.log('decision steps in the report:', await decisions.count());
await shot('report-collapsed');

// Expand each decision step.
for (let i = 0; i < await decisions.count(); i++) {
  await decisions.nth(i).locator('button').first().click().catch(() => {});
  await page.waitForTimeout(250);
}
await shot('report-expanded');
if (await decisions.count()) {
  const box = await decisions.first().boundingBox();
  const last = await decisions.last().boundingBox();
  if (box && last) {
    await page.screenshot({
      path: `${outDir}/report-steps${dark ? '-dark' : ''}.png`,
      clip: { x: Math.max(0, box.x - 24), y: Math.max(0, box.y - 60), width: 900, height: Math.min(700, last.y + last.height - box.y + 260) },
    });
  }
}

// Trace modal: the bug icon under the answer.
const trace = page.locator('button:has(.i-heroicons\\:bug-ant), button[title*="race"]').last();
if (await trace.count()) {
  await trace.click().catch(() => {});
  await page.waitForTimeout(3500);
  console.log('pre-hook header in the trace:', await page.locator('[data-testid="trace-prehook-header"]').count());
  await shot('trace');
  const rows = page.locator('[data-testid="trace-prehook-header"] ~ button');
  if (await rows.count()) {
    await rows.first().click().catch(() => {});
    await page.waitForTimeout(800);
    await shot('trace-decision');
  }
} else {
  console.log('trace button not found');
}
await browser.close();
