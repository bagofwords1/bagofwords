// Ask the real agent to change the organization's branding and answer its card.
//
//   node tools/agent/branding_chat_live.mjs <out-dir> --name <slug> --prompt "<ask>"
//        [--answer approve|cancel|none] [--email member@example.com]
//        [--locale he] [--timeout 300]
//
// Part of the branding-from-chat feedback loop
// (docs/feedback-loops/2026-12-19-branding-chat-tool.md). It signs in, types
// the prompt into the home composer, and waits for either the confirmation
// card of `update_branding` or the end of the run. With a card it takes a
// screenshot, presses Apply or Cancel (--answer), waits for the run to end
// and reads the outcome three ways: the card, the page's own colours (the
// workspace must repaint without a reload), and GET /api/organization/theme.
//
//   <slug>.card.png   the card while it waits (when one was shown)
//   <slug>.page.png   the page once the run is over
//   <slug>.json       what was asked, shown, answered, painted and stored
import { createRequire } from 'node:module';
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const requireFromFrontend = createRequire(new URL('../../frontend/package.json', import.meta.url));
const { chromium } = requireFromFrontend('@playwright/test');

const args = process.argv.slice(2);
const outDir = args[0];
const opt = (name, fallback) => (args.indexOf(`--${name}`) >= 0 ? args[args.indexOf(`--${name}`) + 1] : fallback);
const name = opt('name', 'branding-chat');
const prompt = opt('prompt', '');
const answer = opt('answer', 'approve');
if (!outDir || !prompt) {
  console.error('usage: node branding_chat_live.mjs <out-dir> --name <slug> --prompt "<ask>" [--answer approve|cancel|none] [--email <user>] [--locale he]');
  process.exit(2);
}
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
const locale = opt('locale', 'en');
const timeoutMs = Number(opt('timeout', '300')) * 1000;
mkdirSync(outDir, { recursive: true });

const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' });
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
context.setDefaultNavigationTimeout(120000);
await context.addInitScript((code) => { try { localStorage.setItem('bow.locale', code) } catch {} }, locale);
const page = await context.newPage();
const errors = [];
page.on('console', (msg) => { if (msg.type() === 'error') errors.push(msg.text().slice(0, 300)); });

await page.goto(`${origin}/users/sign-in`, { waitUntil: 'domcontentloaded' });
await page.waitForSelector('#email', { timeout: 120000 });
await page.fill('#email', opt('email', process.env.BOW_EMAIL || 'admin@example.com'));
await page.fill('#password', process.env.BOW_PASSWORD || 'Password123!');
await page.click('button[type=submit]');
await page.waitForURL(url => !url.pathname.startsWith('/users/'), { timeout: 120000 });
errors.length = 0;

const api = (path) => page.evaluate(async (p) => {
  const token = decodeURIComponent((document.cookie.split('; ').find(c => c.startsWith('auth.token=')) || '').split('=')[1] || '');
  const headers = { Authorization: `Bearer ${token}` };
  const org = localStorage.getItem('bow.selectedOrganizationId') || (await (await fetch('/api/organizations', { headers })).json())[0].id;
  const res = await fetch(p, { headers: { ...headers, 'X-Organization-Id': org } });
  return res.ok ? res.json() : { status: res.status };
}, path);
// What the page is painted with right now.
const painted = () => page.evaluate(() => {
  const cs = getComputedStyle(document.documentElement);
  return {
    branded: document.documentElement.hasAttribute('data-bow-brand'),
    dark: document.documentElement.classList.contains('dark'),
    accent600: cs.getPropertyValue('--bow-accent-600').trim(),
    font: cs.getPropertyValue('--bow-font-sans').trim().slice(0, 40),
  };
});

await page.goto(`${origin}/`, { waitUntil: 'domcontentloaded' });
const input = page.locator('[contenteditable="true"]').first();
await input.waitFor({ timeout: 120000 });
await page.waitForTimeout(2500);
const before = { theme: (await api('/api/organization/theme')).theme, painted: await painted() };

await input.click();
await page.keyboard.type(prompt, { delay: 4 });
await page.waitForTimeout(600);
await page.locator('button[class*="rounded-full"]').last().click();
await page.waitForURL(/\/reports\/[0-9a-f-]{36}/, { timeout: 60000 });
const reportId = page.url().match(/reports\/([0-9a-f-]{36})/)[1];
console.log(`report ${reportId}`);

// Either the card asks, or the run ends without one.
const card = page.locator('[data-testid="update-branding-card"]');
const confirm = page.locator('[data-testid="update-branding-confirm"]');
const running = () => page.locator('[data-testid="stop-button"]').count();
const started = Date.now();
let asked = null;
let quiet = 0;
while (Date.now() - started < timeoutMs) {
  await page.waitForTimeout(1500);
  if (await confirm.count()) { asked = true; break; }
  if (process.env.BOW_DEBUG_SHOTS && (Date.now() - started) % 12000 < 1600) await page.screenshot({ path: join(outDir, `${name}.debug-${Math.round((Date.now() - started) / 1000)}.png`) });
  quiet = (await running()) ? 0 : quiet + 1;
  if (quiet >= 4 && Date.now() - started > 15000) { asked = false; break; }
}

const rowsOf = () => card.locator('[data-testid="update-branding-changes"] tr').evaluateAll(trs => trs.map(tr => ({
  field: tr.getAttribute('data-field'),
  label: tr.children[0]?.textContent.trim(),
  before: tr.querySelector('[data-part="before"]')?.textContent.trim(),
  after: tr.querySelector('[data-part="after"]')?.textContent.trim(),
}))).catch(() => []);

let shown = null;
let storedWhileAsking = null;
if (asked) {
  await page.waitForTimeout(600);
  shown = {
    rows: await rowsOf(),
    warning: await page.locator('[data-testid="update-branding-everyone"]').textContent().then(s => s.trim()).catch(() => null),
    approveLabel: await page.locator('[data-testid="update-branding-approve"]').textContent().then(s => s.trim()).catch(() => null),
  };
  // Nothing may be stored while the card waits.
  storedWhileAsking = (await api('/api/organization/theme')).theme;
  await card.scrollIntoViewIfNeeded().catch(() => {});
  await page.screenshot({ path: join(outDir, `${name}.card.png`) });
  if (answer === 'approve') await page.click('[data-testid="update-branding-approve"]');
  else if (answer === 'cancel') await page.click('[data-testid="update-branding-cancel"]');
}

// The run is over when the stop button has been gone for a few seconds.
quiet = 0;
const waitStart = Date.now();
while (answer !== 'none' && Date.now() - waitStart < timeoutMs) {
  await page.waitForTimeout(2000);
  quiet = (await running()) ? 0 : quiet + 1;
  if (quiet >= 3) break;
}
await page.waitForTimeout(1500);

const after = { theme: (await api('/api/organization/theme')).theme, painted: await painted() };
const header = await page.locator('[data-testid="update-branding-tool"]').first().innerText().then(s => s.split('\n')[0].trim()).catch(() => null);
const reply = await page.evaluate(() => {
  const blocks = [...document.querySelectorAll('.markdown-wrapper, .prose')].map(e => e.innerText.trim()).filter(Boolean);
  return (blocks[blocks.length - 1] || '').slice(0, 600);
});
await page.screenshot({ path: join(outDir, `${name}.page.png`) });
const result = {
  name, prompt, locale, user: opt('email', 'admin'), answer, reportId,
  cardShown: !!asked, shown, storedWhileAsking, header,
  resultRows: await rowsOf(), before, after, reply, errors,
};
writeFileSync(join(outDir, `${name}.json`), JSON.stringify(result, null, 2));
const slim = t => t && { mode: t.mode, accent: t.accent, background: t.background, font: t.font, heading_font: t.heading_font, radius: t.radius };
console.log(JSON.stringify({ cardShown: !!asked, header, shown, before: slim(before.theme), after: slim(after.theme), paintedBefore: before.painted, paintedAfter: after.painted, reply: reply.slice(0, 240) }, null, 1));
await browser.close();
