// File citations on a shared conversation link (/c/<token>), as a signed-out
// visitor: file previews authorize as a signed-in reader, so the page must
// fall back to the file's name and page — chips stay, no broken frames.
//
//   cd frontend && REPORT=<id> node ../tools/agent/file_citations_share_flow.mjs <out-dir>
//
// Env: BOW_ORIGIN, BOW_API, BOW_EMAIL, BOW_PASSWORD, REPORT (a report whose
// answer cites a file — e.g. one made by file_citations_ui_flow.mjs).
import { createRequire } from 'node:module';
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const { chromium } = createRequire(import.meta.url)('playwright');
const OUT = process.argv[2] || 'file-citation-share';
const BASE = process.env.BOW_ORIGIN || 'http://localhost:3000';
const API = process.env.BOW_API || 'http://localhost:8000';
const REPORT = process.env.REPORT;
if (!REPORT) throw new Error('REPORT=<report id> is required');
mkdirSync(OUT, { recursive: true });

const login = await fetch(`${API}/api/auth/jwt/login`, {
  method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
  body: new URLSearchParams({ username: process.env.BOW_EMAIL || 'admin@example.com', password: process.env.BOW_PASSWORD || 'Password123!' }),
});
const { access_token: token } = await login.json();
const org = (await (await fetch(`${API}/api/organizations`, { headers: { Authorization: `Bearer ${token}` } })).json())[0].id;
const H = { Authorization: `Bearer ${token}`, 'X-Organization-Id': org };
let share = await (await fetch(`${API}/api/reports/${REPORT}/conversation-share`, { method: 'POST', headers: H })).json();
// The endpoint toggles: turn it back on if this run switched it off.
if (!share.enabled) share = await (await fetch(`${API}/api/reports/${REPORT}/conversation-share`, { method: 'POST', headers: H })).json();
const shareToken = share.token || share.share_token || share.conversation_share_token;
if (!shareToken) throw new Error(`no share token in ${JSON.stringify(share)}`);

const browser = await chromium.launch();
const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 });
const page = await context.newPage();
const errors = [];
page.on('pageerror', (e) => errors.push(e.message));
page.on('response', (r) => { if (r.status() >= 400) errors.push(`HTTP ${r.status()} ${new URL(r.url()).pathname}`); });
await page.goto(`${BASE}/c/${shareToken}`, { waitUntil: 'domcontentloaded', timeout: 180000 });
await page.waitForTimeout(6000);
const result = await page.evaluate(() => ({
  chips: [...document.querySelectorAll('a.citation-chip')].map((a) => a.textContent),
  stubs: document.querySelectorAll('[data-testid="chat-file-figure-stub"]').length,
  frames: document.querySelectorAll('[data-testid="chat-file-figure"] iframe').length,
  rawMarkers: (document.body.innerText.match(/\{\{\s*(cite|show)[^}]*\}\}/g) || []),
}));
const fig = page.locator('[data-testid="chat-file-figure"]').first();
if (await fig.count()) await fig.scrollIntoViewIfNeeded();
await page.screenshot({ path: join(OUT, '08-shared-link.png') });
const chip = page.locator('a.citation-chip').first();
if (await chip.count()) {
  await chip.click();
  await page.waitForTimeout(800);
  result.pinnedPreview = await page.locator('[data-testid="citation-preview"]').innerText().catch(() => null);
  await page.screenshot({ path: join(OUT, '09-shared-link-chip.png') });
}
result.errors = errors;
writeFileSync(join(OUT, 'share-summary.json'), JSON.stringify(result, null, 2));
console.log(JSON.stringify(result));
await browser.close();
