// Live loop for the artifact_settings agent tool: a user asks, in the real
// chat UI, for a dashboard that is published, shared with the organization,
// refreshed weekly and emailed to them. The run uses the real LLM.
// Captures the chat card, the artifact pane, and a SECOND user opening the
// returned link (the proof that the link works), plus a video of the flow.
//
//   cd frontend && node ../tools/agent/artifact_settings_ui.mjs <out-dir>
//
// Env: BOW_ORIGIN (default http://localhost:3000), BOW_EMAIL / BOW_PASSWORD
//      (the asker, default admin@example.com), READER_EMAIL / READER_PASSWORD
//      (an org member, default member@example.com), BOW_LOCALE (default en),
//      PROMPT (override the request), REPORT_ID (re-shoot an existing run),
//      OUTSIDER_EMAIL (an org member NOT named in the share: must be refused;
//      e.g. with PROMPT='... share it only with member@example.com ...').
import { createRequire } from 'node:module';
import { mkdirSync, writeFileSync } from 'node:fs';

const { chromium } = createRequire(import.meta.url)('playwright');
const [OUT = 'artifact-settings'] = process.argv.slice(2);
const BASE = process.env.BOW_ORIGIN || 'http://localhost:3000';
const LOCALE = process.env.BOW_LOCALE || 'en';
const EMAIL = process.env.BOW_EMAIL || 'admin@example.com';
const PASSWORD = process.env.BOW_PASSWORD || 'Password123!';
const READER = process.env.READER_EMAIL || 'member@example.com';
const READER_PW = process.env.READER_PASSWORD || 'Password123!';
const OUTSIDER = process.env.OUTSIDER_EMAIL || '';
const PROMPT = process.env.PROMPT || (LOCALE === 'he'
  ? 'בנה דשבורד קטן של 5 האמנים עם הכי הרבה שירים, פרסם אותו, שתף אותו עם כל הארגון, תזמן רענון בכל יום שני ב-8 בבוקר ושלח לי את הקישור במייל אחרי כל רענון.'
  : 'Build a small dashboard of the top 5 artists by number of tracks. Then publish it, share it with everyone in the organization, refresh it every Monday at 8am and email me the link after each refresh.');
mkdirSync(OUT, { recursive: true });
const shot = (s) => `${OUT}/${LOCALE}-${s}.png`;
const log = (...a) => console.log('[artifact-settings]', ...a);

async function signIn(page, email, password) {
  await page.goto(`${BASE}/users/sign-in`);
  await page.fill('#email', email);
  await page.fill('#password', password);
  await page.click('button[type="submit"]');
  await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 60000 });
}

const browser = await chromium.launch();
const context = await browser.newContext({
  viewport: { width: 1440, height: 1000 }, deviceScaleFactor: 1,
  recordVideo: process.env.REPORT_ID ? undefined : { dir: OUT, size: { width: 1440, height: 1000 } },
});
await context.addInitScript((l) => localStorage.setItem('bow.locale', l), LOCALE);
const page = await context.newPage();
page.setDefaultNavigationTimeout(120000);
const pageErrors = [];
page.on('pageerror', (e) => { pageErrors.push(e.message); log('pageerror', e.message); });

await signIn(page, EMAIL, PASSWORD);

let reportId = process.env.REPORT_ID;
if (!reportId) {
  reportId = await page.evaluate(async () => {
    const token = decodeURIComponent((document.cookie.match(/(?:^|; )auth\.token=([^;]*)/) || [])[1] || '');
    const auth = token.startsWith('Bearer') ? token : `Bearer ${token}`;
    const orgs = await (await fetch('/api/organizations', { headers: { Authorization: auth } })).json();
    const H = { Authorization: auth, 'X-Organization-Id': orgs[0].id, 'Content-Type': 'application/json' };
    const ds = await (await fetch('/api/data_sources', { headers: H })).json();
    const music = ds.find((d) => /music/i.test(d.name)) || ds[0];
    const r = await (await fetch('/api/reports', { method: 'POST', headers: H, body: JSON.stringify({ title: 'Top artists', data_sources: [music.id] }) })).json();
    return r.id;
  });
  log('report', reportId);
  await page.goto(`${BASE}/sessions/${reportId}`);
  const input = page.locator('[data-testid="composer-surface"] [contenteditable="true"]').first();
  await input.waitFor({ state: 'visible', timeout: 60000 });
  await input.click();
  await page.keyboard.type(PROMPT, { delay: 5 });
  await page.waitForTimeout(400);
  await page.keyboard.press('Enter');
  log('prompt sent');
} else {
  await page.goto(`${BASE}/sessions/${reportId}`);
}

// The tool's card, with the link, is the run's proof.
const card = page.locator('[data-testid="artifact-settings-card"]').last();
const t0 = Date.now();
await card.waitFor({ state: 'visible', timeout: 10 * 60 * 1000 });
log(`artifact_settings card after ${Math.round((Date.now() - t0) / 1000)}s`);
// Let the run finish (the agent's closing answer) before the final shots.
await page.locator('[data-testid="run-fold-toggle"]').first().waitFor({ state: 'visible', timeout: 5 * 60 * 1000 }).catch(() => log('no fold row'));
await page.waitForTimeout(3000);

const url = await page.locator('[data-testid="artifact-settings-url"]').last().getAttribute('href').catch(() => null);
const cardText = await card.innerText();
log('card text:', JSON.stringify(cardText));
log('link:', url);

await page.screenshot({ path: shot('report-page') });
// Scroll to the end first: mid-transcript, a 'Jump to latest' pill covers the card.
await page.mouse.wheel(0, 20000);
await page.waitForTimeout(800);
await card.scrollIntoViewIfNeeded();
const box = await card.boundingBox();
await page.screenshot({ path: shot('card'), clip: { x: box.x - 24, y: box.y - 40, width: box.width + 48, height: box.height + 56 } });
// The pane's Publish/Share controls show the same state: open the dashboard.
if (!(await page.locator('[data-testid="publish-dashboard"]').count())) {
  // The create_artifact result's preview card opens the pane.
  await page.locator('div.cursor-pointer.group').filter({ hasText: /Dashboard/ }).last().click({ timeout: 5000 }).catch((e) => log('open pane failed', e.message));
  await page.waitForTimeout(4000);
}
const paneLive = await page.locator('[data-testid="publish-dashboard"]').first().innerText().catch(() => '');
await page.screenshot({ path: shot('pane') });
log('pane publish button:', JSON.stringify(paneLive));

// What the backend holds, read back through the API the UI uses.
const state = await page.evaluate(async (rid) => {
  const token = decodeURIComponent((document.cookie.match(/(?:^|; )auth\.token=([^;]*)/) || [])[1] || '');
  const auth = token.startsWith('Bearer') ? token : `Bearer ${token}`;
  const orgs = await (await fetch('/api/organizations', { headers: { Authorization: auth } })).json();
  const H = { Authorization: auth, 'X-Organization-Id': orgs[0].id };
  const arts = await (await fetch(`/api/artifacts/report/${rid}`, { headers: H })).json();
  const aid = (arts[0] || {}).artifact_id;
  if (!aid) return { arts };
  const get = async (p) => (await fetch(p, { headers: H })).json();
  return {
    artifact_id: aid,
    sharing: await get(`/api/artifacts/${aid}/sharing`),
    settings: await get(`/api/artifacts/${aid}/settings`),
    publish: await get(`/api/artifacts/${aid}/publish`),
  };
}, reportId);
log('backend state:', JSON.stringify({
  visibility: state.sharing?.visibility, published: state.sharing?.published,
  cron: state.settings?.cron_schedule, subscribers: state.settings?.notification_subscribers,
  latest: state.publish?.latest?.status,
}));

// A second person opens the link: the proof the link works.
let readerOk = false;
if (url) {
  const reader = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 });
  const rp = await reader.newPage();
  await signIn(rp, READER, READER_PW);
  const path = new URL(url).pathname;
  await rp.goto(`${BASE}${path}`);
  await rp.waitForTimeout(8000);
  await rp.screenshot({ path: shot('reader-opens-link') });
  const denied = await rp.getByText(/no access|not found|request access/i).count();
  readerOk = denied === 0 && !rp.url().includes('sign-in');
  log('reader at', rp.url(), 'denied markers:', denied);
  await reader.close();
}

// Someone the share did not name: the link must not open for them.
let outsiderRefused = null;
if (url && OUTSIDER) {
  const other = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 });
  const op = await other.newPage();
  await signIn(op, OUTSIDER, READER_PW);
  await op.goto(`${BASE}${new URL(url).pathname}`);
  await op.waitForTimeout(8000);
  await op.screenshot({ path: shot('outsider-refused') });
  const status = await op.evaluate(async (p) => {
    const token = decodeURIComponent((document.cookie.match(/(?:^|; )auth\.token=([^;]*)/) || [])[1] || '');
    const auth = token.startsWith('Bearer') ? token : `Bearer ${token}`;
    const orgs = await (await fetch('/api/organizations', { headers: { Authorization: auth } })).json();
    return (await fetch(`/api${p}`, { headers: { Authorization: auth, 'X-Organization-Id': orgs[0].id } })).status;
  }, new URL(url).pathname);
  outsiderRefused = status !== 200;
  log('outsider', OUTSIDER, 'GET /api/d ->', status);
  await other.close();
}

writeFileSync(`${OUT}/${LOCALE}-result.json`, JSON.stringify({ reportId, url, cardText, paneLive, state, readerOk, outsiderRefused, pageErrors }, null, 2));
await context.close();
await browser.close();
log('done; readerOk =', readerOk, 'outsiderRefused =', outsiderRefused);
