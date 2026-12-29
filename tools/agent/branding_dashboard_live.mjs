// Ask the real agent for a dashboard and capture what it built.
//
//   node tools/agent/branding_dashboard_live.mjs <out-dir> --name <slug> --prompt "<ask>"
//        [--locale he] [--scheme dark] [--timeout 480]
//        [--report <id> --prompt -]     capture an existing report, ask nothing
//        [--report <id> --prompt "…"]   ask a follow-up in an existing report
//
// Part of the dashboard-branding feedback loop
// (docs/feedback-loops/2026-12-19-dashboard-branding.md). It signs in, types
// the prompt into the home composer the way a person does, waits for the run
// to finish, and writes:
//
//   <slug>.page.png       the report page, conversation and dashboard side by side
//   <slug>.dashboard.png  the dashboard alone, as its iframe draws it
//   <slug>.json           report id, the facts read from inside the dashboard
//                         (brand, colours, fonts, logo), and console errors
//
// The organization's branding and the LLM are whatever the workspace has; set
// them first (Settings → Branding, Settings → LLM).
import { createRequire } from 'node:module';
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const requireFromFrontend = createRequire(new URL('../../frontend/package.json', import.meta.url));
const { chromium } = requireFromFrontend('@playwright/test');

const args = process.argv.slice(2);
const outDir = args[0];
const opt = (name, fallback) => (args.indexOf(`--${name}`) >= 0 ? args[args.indexOf(`--${name}`) + 1] : fallback);
const name = opt('name', 'dashboard');
const prompt = opt('prompt', '');
if (!outDir || !prompt) {
  console.error('usage: node branding_dashboard_live.mjs <out-dir> --name <slug> --prompt "<ask>" [--locale he] [--scheme dark] [--timeout 480]');
  process.exit(2);
}
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
const locale = opt('locale', 'en');
const scheme = opt('scheme', 'light');
const timeoutMs = Number(opt('timeout', '480')) * 1000;
mkdirSync(outDir, { recursive: true });

const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' });
const context = await browser.newContext({ viewport: { width: 1680, height: 1000 }, colorScheme: scheme });
context.setDefaultNavigationTimeout(120000);
await context.addInitScript((code) => { try { localStorage.setItem('bow.locale', code) } catch {} }, locale);
const page = await context.newPage();
const errors = [];
page.on('console', (msg) => { if (msg.type() === 'error') errors.push(msg.text().slice(0, 300)); });

await page.goto(`${origin}/users/sign-in`, { waitUntil: 'domcontentloaded' });
await page.waitForSelector('#email', { timeout: 120000 });
await page.fill('#email', process.env.BOW_EMAIL || 'admin@example.com');
await page.fill('#password', process.env.BOW_PASSWORD || 'Password123!');
await page.click('button[type=submit]');
await page.waitForURL(url => !url.pathname.startsWith('/users/'), { timeout: 120000 });
errors.length = 0;

const existing = opt('report', '');
if (existing) await page.goto(`${origin}/sessions/${existing}`, { waitUntil: 'domcontentloaded' });
else await page.goto(`${origin}/`, { waitUntil: 'domcontentloaded' });
const input = page.locator('[contenteditable="true"]').first();
await input.waitFor({ timeout: 120000 });
await page.waitForTimeout(2500);
if (prompt !== '-') {
  await input.click();
  await page.keyboard.type(prompt, { delay: 4 });
  await page.waitForTimeout(600);
  // On a report page the dashboard pane has round buttons of its own; Enter sends.
  if (existing) await page.keyboard.press('Enter');
  else await page.locator('button[class*="rounded-full"]').last().click();
}
await page.waitForURL(/\/sessions\/[0-9a-f-]{36}/, { timeout: 60000 });
const reportId = page.url().match(/sessions\/([0-9a-f-]{36})/)[1];
console.log(`report ${reportId}`);

// The run is over when the stop button has been gone for a few seconds.
const started = Date.now();
let quiet = 0;
while (Date.now() - started < timeoutMs) {
  await page.waitForTimeout(3000);
  const running = await page.locator('[data-testid="stop-button"]').count();
  quiet = running ? 0 : quiet + 1;
  if (quiet >= 3 && Date.now() - started > 20000) break;
}
const finished = quiet >= 3;

// The dashboard opens beside the conversation when its card is clicked. The
// card carries the first eight characters of the dashboard's id, which is the
// one piece of text on it that does not depend on the language.
// (Any other frame on the page is not it: a finished run can leave one behind.)
const hasFrame = async () => {
  for (const f of page.frames()) {
    if (f !== page.mainFrame() && await f.evaluate(() => !!window.ARTIFACT_DATA).catch(() => false)) return true;
  }
  return false;
};
for (let attempt = 0; attempt < 6 && !(await hasFrame()); attempt++) {
  // Straight after a run the card does not always open the pane; a reload does.
  if (attempt === 2) {
    await page.goto(`${origin}/sessions/${reportId}`, { waitUntil: 'domcontentloaded' });
    await page.locator('[contenteditable="true"]').first().waitFor({ timeout: 120000 });
    await page.waitForTimeout(3000);
  }
  const ids = await page.evaluate(async (rid) => {
    const token = decodeURIComponent((document.cookie.split('; ').find(c => c.startsWith('auth.token=')) || '').split('=')[1] || '');
    const org = localStorage.getItem('bow.selectedOrganizationId');
    const orgs = org ? null : await (await fetch('/api/organizations', { headers: { Authorization: `Bearer ${token}` } })).json();
    const res = await fetch(`/api/artifacts/report/${rid}`, { headers: { Authorization: `Bearer ${token}`, 'X-Organization-Id': org || orgs[0].id } });
    const list = res.ok ? await res.json() : [];
    return (Array.isArray(list) ? list : []).map(a => String(a.id || ''));
  }, reportId).catch(() => []);
  for (const id of ids) {
    const card = page.getByText(id.slice(0, 8), { exact: true }).last();
    if (await card.count()) { await card.click().catch(() => {}); break; }
  }
  await page.waitForTimeout(4000);
}

// The dashboard's iframe: wait for it to have drawn something.
let facts = null;
let frame = null;
for (let i = 0; i < 40 && !frame; i++) {
  for (const f of page.frames()) {
    if (f === page.mainFrame()) continue;
    const ok = await f.evaluate(() => !!(window.ARTIFACT_DATA && document.getElementById('root')?.children.length)).catch(() => false);
    if (ok) { frame = f; break; }
  }
  if (!frame) await page.waitForTimeout(1500);
}
if (frame) {
  await page.waitForTimeout(3500);
  facts = await frame.evaluate(async () => {
    try { await document.fonts.ready; } catch {}
    const cs = getComputedStyle(document.documentElement);
    const v = n => cs.getPropertyValue(n).trim();
    const logo = document.querySelector('[data-bow-org-logo]');
    const h1 = document.querySelector('h1');
    return {
      runtime: window.ARTIFACT_DATA?.runtime || null,
      brand: window.__bowBrand || null,
      theme: document.documentElement.getAttribute('data-bow-theme'),
      dark: document.documentElement.classList.contains('dark'),
      bg: v('--bow-bg'), surface: v('--bow-surface'), accent: v('--bow-accent'),
      chart: [1, 2, 3, 4].map(i => v(`--bow-chart-${i}`)),
      radiusLg: v('--bow-radius-lg'),
      fontBody: v('--bow-font-body'), fontDisplay: v('--bow-font-display'),
      bodyFontUsed: getComputedStyle(document.body).fontFamily,
      headingFontUsed: h1 ? getComputedStyle(h1).fontFamily : null,
      heading: h1 ? h1.textContent.trim().slice(0, 120) : null,
      fontsLoaded: [...document.fonts].filter(f => f.status === 'loaded').map(f => f.family.replace(/["']/g, '')).filter((x, i, a) => a.indexOf(x) === i),
      canvases: document.querySelectorAll('canvas').length,
      logo: logo ? {
        placement: logo.getAttribute('data-bow-org-logo'), tone: logo.getAttribute('data-logo-tone'),
        plate: logo.getAttribute('data-logo-plate'), visible: getComputedStyle(logo).opacity === '1',
        width: Math.round(logo.getBoundingClientRect().width), height: Math.round(logo.getBoundingClientRect().height),
      } : null,
      logoCount: document.querySelectorAll('[data-bow-org-logo]').length,
      text: document.body.innerText.slice(0, 400),
    };
  }).catch(e => ({ error: String(e) }));
  const element = await frame.frameElement();
  await element.screenshot({ path: join(outDir, `${name}.dashboard.png`) }).catch(() => {});
}
await page.screenshot({ path: join(outDir, `${name}.page.png`) });
writeFileSync(join(outDir, `${name}.json`), JSON.stringify({ name, prompt, locale, scheme, reportId, finished, hasDashboard: !!frame, facts, errors }, null, 2));
console.log(JSON.stringify({ finished, hasDashboard: !!frame, facts }, null, 1));
await browser.close();
process.exit(frame ? 0 : 1);
