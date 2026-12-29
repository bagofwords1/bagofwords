// Ask the real agent something and record how it used saved queries.
//
//   node tools/agent/saved_query_search_live.mjs <out-dir> --name <slug> --prompt "<ask>"
//        [--locale he] [--open <n>] [--report <id>] [--timeout 240]
//
// Part of docs/feedback-loops/2026-12-22-search-saved-queries.md. Signs in,
// asks (on the home page, or as a follow-up in --report), waits for the run to
// end, reloads the report, opens the search card and its n-th result, and
// writes:
//   <slug>.png   the page with the card open (when the tool was used)
//   <slug>.json  tool calls with arguments and result sizes, card text, reply
import { createRequire } from 'node:module';
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const requireFromFrontend = createRequire(new URL('../../frontend/package.json', import.meta.url));
const { chromium } = requireFromFrontend('@playwright/test');
const args = process.argv.slice(2);
const outDir = args[0];
const opt = (name, fallback) => (args.indexOf(`--${name}`) >= 0 ? args[args.indexOf(`--${name}`) + 1] : fallback);
const name = opt('name', 'search');
const prompt = opt('prompt', '');
if (!outDir || !prompt) { console.error('usage: node saved_query_search_live.mjs <out-dir> --name <slug> --prompt "<ask>"'); process.exit(2); }
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
const timeoutMs = Number(opt('timeout', '240')) * 1000;
mkdirSync(outDir, { recursive: true });

const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' });
const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 });
context.setDefaultNavigationTimeout(120000);
await context.addInitScript((code) => { try { localStorage.setItem('bow.locale', code) } catch {} }, opt('locale', 'en'));
const page = await context.newPage();
const errors = [];
page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text().slice(0, 300)); });
page.on('pageerror', (e) => errors.push(`pageerror: ${e.message.slice(0, 300)}`));

await page.goto(`${origin}/users/sign-in`, { waitUntil: 'domcontentloaded' });
await page.waitForSelector('#email');
await page.waitForTimeout(1500);
await page.fill('#email', process.env.BOW_EMAIL || 'admin@example.com');
await page.fill('#password', process.env.BOW_PASSWORD || 'Password123!');
await page.click('button[type=submit]');
await page.waitForURL((url) => !url.pathname.startsWith('/users/'), { timeout: 120000 });
errors.length = 0;

const api = (path) => page.evaluate(async (p) => {
  const token = decodeURIComponent((document.cookie.split('; ').find((c) => c.startsWith('auth.token=')) || '').split('=')[1] || '');
  const headers = { Authorization: `Bearer ${token}` };
  const org = (await (await fetch('/api/organizations', { headers })).json())[0].id;
  const res = await fetch(p, { headers: { ...headers, 'X-Organization-Id': org } });
  return res.ok ? res.json() : { status: res.status };
}, path);

const existing = opt('report', '');
await page.goto(existing ? `${origin}/sessions/${existing}` : `${origin}/`, { waitUntil: 'domcontentloaded' });
const input = page.locator('[contenteditable="true"]').first();
await input.waitFor({ timeout: 120000 });
await page.waitForTimeout(3000);
await input.click();
await page.keyboard.type(prompt, { delay: 4 });
await page.waitForTimeout(600);
await page.locator('button[class*="rounded-full"]').last().click();
await page.waitForURL(/\/sessions\/[0-9a-f-]{36}/, { timeout: 60000 });
const reportId = page.url().match(/sessions\/([0-9a-f-]{36})/)[1];

// Live header while the run works, e.g. "Searching saved queries for …".
const liveHeaders = new Set();
const started = Date.now();
let quiet = 0;
while (Date.now() - started < timeoutMs) {
  await page.waitForTimeout(300);
  for (const h of await page.locator('.tool-call-label').allInnerTexts().catch(() => [])) liveHeaders.add(h.trim());
  quiet = (await page.locator('[data-testid="stop-button"]').count()) ? 0 : quiet + 1;
  if (quiet >= 15 && Date.now() - started > 12000) break;
}

const completions = (await api(`/api/reports/${reportId}/completions?limit=20`)).completions || [];
const last = completions.filter((x) => x.role === 'system').pop() || {};
const tools = (last.completion_blocks || []).filter((b) => b.tool_execution).map((b) => ({
  tool: b.tool_execution.tool_name, status: b.tool_execution.status, args: b.tool_execution.arguments_json,
  found: b.tool_execution.result_json?.saved_queries?.length, total: b.tool_execution.result_json?.total,
  title: b.tool_execution.result_json?.title,
}));

await page.reload({ waitUntil: 'domcontentloaded' });
await page.waitForTimeout(5000);
let card = null;
if (tools.some((t) => t.tool === 'search_saved_queries')) {
  // A finished run may be folded into one line: open what hides the card.
  const label = page.locator('.tool-call-control', { hasText: /\u00b7 [\d.,٠-٩]+/ }).last();
  for (let i = 0; i < 4 && !(await label.isVisible().catch(() => false)); i++) {
    const folds = page.locator('button[aria-expanded="false"]:not(.tool-call-control)');
    for (let j = 0; j < await folds.count(); j++) {
      const text = await folds.nth(j).innerText().catch(() => '');
      if (/\n|\w/.test(text) && await folds.nth(j).isVisible()) await folds.nth(j).click({ timeout: 2000 }).catch(() => {});
      if (await label.isVisible().catch(() => false)) break;
    }
  }
  if (await label.isVisible().catch(() => false)) {
    await label.click();
    const details = page.locator('[data-testid="search-saved-queries-details"]').last();
    await details.waitFor({ timeout: 5000 });
    const items = details.locator('[data-testid="search-saved-queries-item"]');
    if (await items.count()) await items.nth(Number(opt('open', '0'))).locator('button').first().click();
    await page.waitForTimeout(500);
    await label.scrollIntoViewIfNeeded();
    card = { header: (await label.innerText()).trim(), text: (await details.innerText()).slice(0, 1200), rows: await items.count() };
  }
}
await page.waitForTimeout(400);
await page.screenshot({ path: join(outDir, `${name}.png`) });
const reply = (last.completion_blocks || []).map((b) => b.content).filter(Boolean).pop() || last.completion?.content || '';
const out = { name, prompt, reportId, status: last.status, seconds: Math.round((Date.now() - started) / 1000), tools, liveHeaders: [...liveHeaders], card, reply: String(reply).slice(0, 900), errors };
writeFileSync(join(outDir, `${name}.json`), JSON.stringify(out, null, 2));
console.log(JSON.stringify(out, null, 1));
await browser.close();
