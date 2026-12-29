// Send a prompt whose run writes a document (create_doc) and capture whether
// the side pane opens on its own when the tool finishes. Pair with a stub LLM
// whose planner calls create_doc on its first round.
//
//   cd frontend && node ../tools/agent/doc_autoopen_ui.mjs <out-dir> <label>
//
// Env: BOW_ORIGIN (default http://localhost:3000), BOW_EMAIL, BOW_PASSWORD,
//      VIDEO=1 (record the session to <out-dir>/video/*.webm).
// Prints JSON: { paneOpen, docVisible } measured 3s after "Document created".
import { createRequire } from 'node:module';
import { mkdirSync } from 'node:fs';

const { chromium } = createRequire(import.meta.url)('playwright');
const [OUT = 'doc-autoopen', LABEL = 'after'] = process.argv.slice(2);
const BASE = process.env.BOW_ORIGIN || 'http://localhost:3000';
mkdirSync(OUT, { recursive: true });
const log = (...a) => console.log('[doc-autoopen]', ...a);

const browser = await chromium.launch();
const context = await browser.newContext({
  viewport: { width: 1440, height: 900 },
  deviceScaleFactor: 2,
  ...(process.env.VIDEO ? { recordVideo: { dir: `${OUT}/video`, size: { width: 1440, height: 900 } } } : {}),
});
const page = await context.newPage();
page.setDefaultNavigationTimeout(240000);
page.on('pageerror', (e) => log('pageerror', e.message));

await page.goto(`${BASE}/users/sign-in`);
await page.fill('#email', process.env.BOW_EMAIL || 'admin@example.com');
await page.fill('#password', process.env.BOW_PASSWORD || 'Password123!');
await page.click('button[type="submit"]');
await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 60000 });
if (page.url().includes('/onboarding')) {
  const skip = page.getByRole('button', { name: 'Skip onboarding' });
  if (await skip.isVisible({ timeout: 10000 }).catch(() => false)) await skip.click();
}

const reportId = await page.evaluate(async () => {
  const token = decodeURIComponent((document.cookie.match(/(?:^|; )auth\.token=([^;]*)/) || [])[1] || '');
  const auth = token.startsWith('Bearer') ? token : `Bearer ${token}`;
  const orgs = await (await fetch('/api/organizations', { headers: { Authorization: auth } })).json();
  const H = { Authorization: auth, 'X-Organization-Id': orgs[0].id, 'Content-Type': 'application/json' };
  const ds = await (await fetch('/api/data_sources', { headers: H })).json();
  const r = await fetch('/api/reports', { method: 'POST', headers: H, body: JSON.stringify({ title: 'Chinook overview', data_sources: [ds[0].id] }) });
  return (await r.json()).id;
});
log('report', reportId);
await page.goto(`${BASE}/sessions/${reportId}`);
const box = page.locator('.mention-input-field').first();
await box.waitFor({ state: 'visible', timeout: 120000 });
await page.waitForTimeout(1500);
await box.click();
await box.fill('Write a short document describing the Chinook data model');
const send = page.locator('button.w-7.h-7.rounded-full:not([disabled])').last();
await send.waitFor({ state: 'visible', timeout: 15000 });
await send.click();
log('sent');

await page.getByText('Document created').first().waitFor({ timeout: 180000 });
await page.waitForTimeout(3000);
const result = await page.evaluate(() => {
  // The right pane carries the document title in its toolbar / doc body; the
  // chat card also shows the title, so count occurrences.
  const hits = Array.from(document.querySelectorAll('h1, h2')).filter((el) => /Entities|Chinook Music Store/.test(el.textContent || ''));
  return { docHeadingsRendered: hits.length };
});
const paneOpen = result.docHeadingsRendered > 0;
await page.screenshot({ path: `${OUT}/${LABEL}.png` });
console.log(JSON.stringify({ label: LABEL, reportId, paneOpen, ...result }));
await context.close();
await browser.close();
