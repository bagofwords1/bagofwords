// UI evidence for the sub-agent full-run view (docs/feedback-loops/sub-agent-full-run.md):
//   1. the delegate card (finished) with "View full run"
//   2. the sub-agent run panel in the report's side pane
//   3. the console trace with children nested under the parent turn
//   4. a child selected in the trace: breadcrumb + sub-agent card
// Run from frontend/ after tools/agent/sub_agent_trace_live.py:
//   node ../tools/agent/capture_sub_agent_trace.mjs <report_id> <out_dir> [locale]
import { createRequire } from 'node:module';
import { mkdirSync } from 'node:fs';
const { chromium } = createRequire(import.meta.url)('playwright');

const [reportId, outDir, locale = 'en'] = process.argv.slice(2);
mkdirSync(outDir, { recursive: true });
const BASE = process.env.BOW_FRONTEND_URL || 'http://localhost:3000';
const EMAIL = process.env.BOW_ADMIN_EMAIL || 'admin@example.com';
const PASSWORD = process.env.BOW_ADMIN_PASSWORD || 'Password123!';
const SCALE = Number(process.env.SHOT_SCALE || 2);

const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium', args: ['--no-proxy-server'] });
const context = await browser.newContext({ viewport: { width: 1600, height: 1000 }, deviceScaleFactor: SCALE });
await context.addInitScript((loc) => { try { localStorage.setItem('bow.locale', loc); } catch {} }, locale);
const page = await context.newPage();
const errors = [];
page.on('pageerror', (e) => errors.push(e.message));
page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });

await page.goto(`${BASE}/users/sign-in`, { waitUntil: 'domcontentloaded', timeout: 300000 });
await page.fill('#email', EMAIL);
await page.fill('#password', PASSWORD);
await page.click('button[type="submit"]');
await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 60000 });
await page.goto(`${BASE}/sessions/${reportId}`, { waitUntil: 'domcontentloaded', timeout: 300000 });
await page.locator('div.mention-input-field[contenteditable="true"]').first().waitFor({ state: 'visible', timeout: 300000 });
await page.waitForTimeout(3000);

// The parent turn sits above the synthesis: scroll the chat up until its
// delegate cards render, opening any folded run on the way.
let card = page.locator('[data-testid^="delegate-card-"]').first();
for (let i = 0; i < 30 && !(await card.isVisible().catch(() => false)); i++) {
  await page.mouse.move(700, 400);
  await page.mouse.wheel(0, -1500);
  await page.waitForTimeout(400);
  for (const b of await page.locator('[data-testid="run-fold-toggle"][aria-expanded="false"]').all()) {
    if (await b.isVisible().catch(() => false)) await b.click().catch(() => {});
  }
}
await card.waitFor({ state: 'visible', timeout: 60000 });
const head = card.locator('button.tool-call-control').first();
if ((await head.getAttribute('aria-expanded')) !== 'true') await head.click();
await page.waitForTimeout(1500);
await card.scrollIntoViewIfNeeded();
await card.screenshot({ path: `${outDir}/1-delegate-card.png` });
console.log('saved 1-delegate-card');

// 2. View full run → side panel
await card.locator('[data-testid="delegate-open-run"]').click();
const panel = page.locator('[data-testid="sub-agent-run-panel"]');
await panel.waitFor({ state: 'visible', timeout: 30000 });
await page.locator('[data-testid="sub-agent-run-blocks"] .sub-agent-block').first().waitFor({ timeout: 30000 });
// Open the first reasoning box so the shot shows thinking too.
await panel.locator('button[aria-expanded="false"]').first().click().catch(() => {});
await page.waitForTimeout(2000);
await page.screenshot({ path: `${outDir}/2-run-panel.png` });
console.log('saved 2-run-panel');
// Scroll the panel to the record at the end.
await panel.locator('[data-testid="sub-agent-run-record"]').scrollIntoViewIfNeeded().catch(() => {});
await page.waitForTimeout(800);
await page.screenshot({ path: `${outDir}/3-run-panel-record.png` });
console.log('saved 3-run-panel-record');

// 3. Trace modal from the panel's bug button: opens on the child run.
await panel.locator('[data-testid="sub-agent-run-open-trace"]').click();
await page.locator('[data-testid="trace-sub-agent-breadcrumb"]').waitFor({ state: 'visible', timeout: 60000 });
await page.waitForTimeout(2500);
await page.screenshot({ path: `${outDir}/4-trace-child-selected.png` });
console.log('saved 4-trace-child-selected');

// 4. Breadcrumb back to the parent turn: the nested wave group in the rail.
await page.locator('[data-testid="trace-sub-agent-breadcrumb"] button').first().click();
await page.waitForTimeout(2500);
const waveGroup = page.locator('[data-testid="trace-sub-agent-wave-1"]').first();
await waveGroup.scrollIntoViewIfNeeded();
await page.waitForTimeout(800);
await page.screenshot({ path: `${outDir}/5-trace-parent-with-wave.png` });
console.log('saved 5-trace-parent-with-wave');

console.log('console errors:', errors.filter((e) => !/favicon|ResizeObserver/.test(e)).slice(0, 10));
await browser.close();
