// Screenshot the first delegate card of a report, opened, for before/after UI
// evidence of the sub-agent scope line (docs/feedback-loops/sub-agent-scope.md).
//   node ../tools/agent/capture_delegate_card.mjs <report_id> <out.png> [locale]
import { createRequire } from 'node:module';
const { chromium } = createRequire(import.meta.url)('playwright');

const [reportId, out, locale = 'en'] = process.argv.slice(2);
const BASE = process.env.BOW_FRONTEND_URL || 'http://localhost:3000';
const EMAIL = process.env.BOW_ADMIN_EMAIL || 'admin@example.com';
const PASSWORD = process.env.BOW_ADMIN_PASSWORD || 'Password123!';

const browser = await chromium.launch({ args: ['--no-proxy-server'] });
const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 });
await context.addInitScript((loc) => { try { localStorage.setItem('bow.locale', loc); } catch {} }, locale);
const page = await context.newPage();
await page.goto(`${BASE}/users/sign-in`, { waitUntil: 'domcontentloaded', timeout: 300000 });
await page.fill('#email', EMAIL);
await page.fill('#password', PASSWORD);
await page.click('button[type="submit"]');
await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 60000 });
await page.goto(`${BASE}/sessions/${reportId}`, { waitUntil: 'domcontentloaded', timeout: 300000 });
await page.locator('div.mention-input-field[contenteditable="true"]').first().waitFor({ state: 'visible', timeout: 300000 });
await page.waitForTimeout(2500);
const fold = page.locator('button[aria-expanded="false"]').filter({ has: page.locator('text=/\\d+\\s*(s|ש)/') }).first();
await fold.click().catch(() => {});
const card = page.locator('[data-testid^="delegate-card-"]').first();
await card.waitFor({ state: 'visible', timeout: 60000 }).catch(async () => {
  // Fold label is localized; open every collapsed run fold instead.
  for (const b of await page.locator('button[aria-expanded="false"]').all()) await b.click().catch(() => {});
});
await card.waitFor({ state: 'visible', timeout: 60000 });
const head = card.locator('button.tool-call-control').first();
if ((await head.getAttribute('aria-expanded')) !== 'true') await head.click();
await page.waitForTimeout(1500);
await card.scrollIntoViewIfNeeded();
await card.screenshot({ path: out });
console.log('saved', out);
await browser.close();
