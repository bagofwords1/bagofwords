// File citations in answers ({{cite:<file id> page="N"}}, {{show:<file id> page="N"}}),
// driven on the real stack with a real LLM: build a multi-page PDF, attach it
// to a new report, ask about it, then check and capture the answer — chips
// that carry the page, the hover preview at that page, the side panel opened
// at that page, the page shown inline, and the sources row.
//
//   cd frontend && node ../tools/agent/file_citations_ui_flow.mjs <out-dir>
//
// Env: BOW_ORIGIN (default http://localhost:3000), BOW_API (default
//      http://localhost:8000), BOW_EMAIL, BOW_PASSWORD, REPORT=<id> (reuse a
//      finished report instead of asking again), PROMPT=<text>, HEADED=1 (run
//      a headed Chromium — the headless shell has no PDF viewer, so document
//      frames screenshot blank; use `xvfb-run -a` on a machine without a display).
// Prints one JSON summary line: chips, pages cited, figures, raw markers
// leaked, the page each viewer opened at, console errors.
import { createRequire } from 'node:module';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const { chromium } = createRequire(import.meta.url)('playwright');
const OUT = process.argv[2] || 'file-citation-shots';
const BASE = process.env.BOW_ORIGIN || 'http://localhost:3000';
const API = process.env.BOW_API || 'http://localhost:8000';
const EMAIL = process.env.BOW_EMAIL || 'admin@example.com';
const PASSWORD = process.env.BOW_PASSWORD || 'Password123!';
mkdirSync(OUT, { recursive: true });
const log = (...a) => console.log('[file-citations]', ...a);

// One fact per page, so a citation's page can be checked against the source.
// No printed page numbers: the agent must learn the page from the read itself.
const PAGES = [
  ['Northwind Analytics — Q3 2026 Board Report', ['Prepared for the board meeting of October 14, 2026.', 'Contents: revenue, customers, people, risks, outlook.']],
  ['1. Revenue', ['Q3 2026 revenue was $48.2M, up 14% year over year.', 'Subscription revenue made up 81% of the total; services the remaining 19%.']],
  ['2. Customers', ['Net revenue retention reached 118% in Q3.', 'Logo churn was 3.4% for the quarter, down from 4.1% in Q2.']],
  ['3. People', ['Headcount ended the quarter at 412 employees across 9 countries.', 'Engineering is 46% of headcount.']],
  ['4. Risks', ['The largest customer accounts for 9% of revenue.', 'Two enterprise renewals worth $3.1M are due in Q4.']],
  ['5. Outlook', ['Q4 2026 revenue guidance is $52M to $54M.', 'Full-year operating margin is expected at 11%.']],
];
const DEFAULT_PROMPT = 'Using the attached board report: what was Q3 revenue, what were net revenue retention and churn, and what is the Q4 revenue guidance? Cite the page each number is on, and show me the page with the revenue figure.';

async function buildPdf(browser, path) {
  const page = await browser.newPage();
  const html = `<html><head><style>
    body { font-family: Georgia, serif; margin: 0; }
    section { page-break-after: always; padding: 72px; height: 900px; }
    section:last-child { page-break-after: auto; }
    h1 { font-size: 28px; margin: 0 0 24px; } p { font-size: 17px; line-height: 1.6; }
    footer { position: absolute; bottom: 40px; font-size: 12px; color: #888; }
  </style></head><body>${PAGES.map(([h, ps]) => `<section><h1>${h}</h1>${ps.map((p) => `<p>${p}</p>`).join('')}</section>`).join('')}</body></html>`;
  await page.setContent(html);
  await page.pdf({ path, format: 'Letter' });
  await page.close();
}

async function login() {
  const r = await fetch(`${API}/api/auth/jwt/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ username: EMAIL, password: PASSWORD }),
  });
  const { access_token: token } = await r.json();
  const orgs = await (await fetch(`${API}/api/organizations`, { headers: { Authorization: `Bearer ${token}` } })).json();
  return { token, org: orgs[0].id };
}
const H = ({ token, org }, json = true) => ({ Authorization: `Bearer ${token}`, 'X-Organization-Id': org, ...(json ? { 'Content-Type': 'application/json' } : {}) });

async function waitIdle(auth, reportId, timeoutMs = 420000) {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    const r = await (await fetch(`${API}/api/reports/${reportId}/completions?limit=50`, { headers: H(auth) })).json();
    const comps = r.completions || [];
    if (comps.length > 1 && !comps.some((c) => ['in_progress', 'queued'].includes(c.status))) return comps;
    await new Promise((res) => setTimeout(res, 3000));
  }
  throw new Error('report did not go idle');
}

async function seed(browser) {
  const pdfPath = join(OUT, 'board-report-q3.pdf');
  await buildPdf(browser, pdfPath);
  const auth = await login();
  const report = await (await fetch(`${API}/api/reports`, {
    method: 'POST', headers: H(auth),
    body: JSON.stringify({ title: 'Q3 board report', files: [], data_sources: [] }),
  })).json();
  const fd = new FormData();
  fd.append('file', new Blob([readFileSync(pdfPath)], { type: 'application/pdf' }), 'board-report-q3.pdf');
  fd.append('report_id', report.id);
  const up = await fetch(`${API}/api/files`, { method: 'POST', headers: H(auth, false), body: fd });
  if (!up.ok) throw new Error(`upload failed ${up.status} ${await up.text()}`);
  const r = await fetch(`${API}/api/reports/${report.id}/completions?background=true`, {
    method: 'POST', headers: H(auth),
    body: JSON.stringify({ prompt: { content: process.env.PROMPT || DEFAULT_PROMPT, mentions: [], mode: 'chat' } }),
  });
  if (!r.ok) throw new Error(`completion failed ${r.status} ${await r.text()}`);
  log('report', report.id, '— waiting for the run');
  const comps = await waitIdle(auth, report.id);
  return { reportId: report.id, comps };
}

async function openReport(browser, reportId, { dark = false, locale = null, width = 1440 } = {}) {
  const context = await browser.newContext({ viewport: { width, height: 900 }, deviceScaleFactor: 2, colorScheme: dark ? 'dark' : 'light' });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
  // Name the URL behind a "Failed to load resource" console line.
  page.on('response', (r) => { if (r.status() >= 400) errors.push(`HTTP ${r.status()} ${new URL(r.url()).pathname}`); });
  await page.goto(`${BASE}/users/sign-in`, { waitUntil: 'domcontentloaded', timeout: 180000 });
  await page.evaluate(({ l, d }) => {
    if (l) localStorage.setItem('bow.locale', l);
    if (d) localStorage.setItem('nuxt-color-mode', 'dark');
  }, { l: locale, d: dark });
  await page.locator('#email').waitFor({ timeout: 120000 });
  await page.fill('#email', EMAIL);
  await page.fill('#password', PASSWORD);
  await page.click('button[type="submit"]');
  await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 60000 });
  await page.goto(`${BASE}/sessions/${reportId}`, { waitUntil: 'domcontentloaded', timeout: 180000 });
  await page.locator('[data-completion-footer]').last().waitFor({ timeout: 120000 }).catch(() => {});
  await page.waitForTimeout(4000);
  return { context, page, errors };
}

async function audit(page) {
  return page.evaluate(() => {
    const answers = [...document.querySelectorAll('.assistant-content')];
    const text = answers.map((a) => a.innerText).join('\n');
    const chips = [...document.querySelectorAll('a.citation-chip')].map((a) => ({ n: a.textContent, href: a.getAttribute('href'), label: a.getAttribute('aria-label') }));
    const figures = [...document.querySelectorAll('[data-testid="chat-file-figure"]')].map((f) => ({
      kind: f.getAttribute('data-kind'), page: f.getAttribute('data-page'),
      caption: f.querySelector('figcaption')?.innerText?.trim(),
      frame: f.querySelector('iframe')?.getAttribute('src')?.replace(/^.*#/, '#') || null,
    }));
    const sources = [...document.querySelectorAll('[data-testid="run-source"]')].map((b) => b.innerText.trim());
    // Anywhere on the page — the answer, and a doc or app the run opened.
    const everything = document.body.innerText;
    return { chips, figures, sources, rawMarkers: (everything.match(/\{\{\s*(cite|show)[^}]*\}\}/g) || []), text: text.slice(0, 2000) };
  });
}

const browser = await chromium.launch(process.env.HEADED
  ? { headless: false, executablePath: process.env.CHROMIUM || '/opt/pw-browsers/chromium' }
  : {});
let reportId = process.env.REPORT;
if (!reportId) ({ reportId } = await seed(browser));
writeFileSync(join(OUT, 'report-id.txt'), reportId);

// --- light, desktop: the whole flow -----------------------------------------
const { context, page, errors } = await openReport(browser, reportId);
const result = await audit(page);
log(JSON.stringify(result, null, 1));

const answer = page.locator('.assistant-content').last();
await answer.scrollIntoViewIfNeeded();
await page.screenshot({ path: join(OUT, '01-answer.png'), fullPage: false });
// No element screenshot of the whole answer: Playwright grows the viewport to
// capture an element taller than it, and the embedded PDF viewer re-lays out
// at its first page — a capture artefact, not what a reader sees.

// Hover a chip that carries a page: the preview opens that page.
// A chip that carries a page, else any chip (a sandbox file has no page).
const pagedChip = (await page.locator('a.citation-chip[href*="~p"]').count())
  ? page.locator('a.citation-chip[href*="~p"]').first()
  : page.locator('a.citation-chip').first();
let previewPage = null;
let panelFrame = null;
if (await pagedChip.count()) {
  await pagedChip.scrollIntoViewIfNeeded();
  await pagedChip.hover();
  await page.locator('[data-testid="citation-preview"]').waitFor({ timeout: 10000 });
  await page.waitForTimeout(3500);
  previewPage = await page.locator('[data-testid="citation-preview-page"]').innerText().catch(() => null);
  await page.screenshot({ path: join(OUT, '02-chip-hover-preview.png') });

  // Click: the side panel opens the document at the cited page.
  await pagedChip.click();
  await page.waitForTimeout(4500);
  panelFrame = await page.evaluate(() => [...document.querySelectorAll('iframe')].map((f) => f.getAttribute('src') || '').filter((s) => s.includes('#page=')).map((s) => s.replace(/^.*#/, '#')));
  await page.screenshot({ path: join(OUT, '03-chip-click-panel.png') });
}

// The page shown inline in the answer.
const figures = page.locator('[data-testid="chat-file-figure"]');
for (let i = 0; i < await figures.count(); i++) {
  const figure = figures.nth(i);
  await page.keyboard.press('Escape');
  await figure.scrollIntoViewIfNeeded();
  await page.waitForTimeout(3000);
  await figure.hover();
  await page.waitForTimeout(400);
  await figure.screenshot({ path: join(OUT, `04-inline-figure-${i + 1}.png`) });
}

// The sources row under the answer.
const row = page.locator('[data-testid="run-sources"]').last();
if (await row.count()) {
  await row.scrollIntoViewIfNeeded();
  await page.screenshot({ path: join(OUT, '05-sources-row.png') });
}
await context.close();

// --- dark mode, Hebrew UI ----------------------------------------------------
for (const v of [{ name: '06-dark', dark: true }, { name: '07-hebrew-ui', locale: 'he' }]) {
  const o = await openReport(browser, reportId, v);
  const a = o.page.locator('.assistant-content').last();
  await a.scrollIntoViewIfNeeded();
  const chip = o.page.locator('a.citation-chip[href*="~p"]').first();
  if (await chip.count()) {
    await chip.hover();
    await o.page.waitForTimeout(3500);
  }
  await o.page.screenshot({ path: join(OUT, `${v.name}.png`) });
  errors.push(...o.errors.map((e) => `${v.name}: ${e}`));
  await o.context.close();
}

const summary = {
  reportId,
  chips: result.chips.length,
  pagedChips: result.chips.filter((c) => c.href.includes('~p')).map((c) => ({ n: c.n, page: Number(c.href.split('~p')[1]), label: c.label })),
  figures: result.figures,
  sources: result.sources,
  rawMarkers: result.rawMarkers,
  previewPage,
  panelFrame,
  consoleErrors: errors.filter((e) => !/favicon|ResizeObserver/.test(e)),
};
writeFileSync(join(OUT, 'summary.json'), JSON.stringify(summary, null, 2));
console.log(JSON.stringify(summary));
await browser.close();
