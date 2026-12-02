// Loop B — log in as each person of the seeded nested-folder org and check, in
// the real UI, what they see. Run from frontend/ against a booted stack seeded
// by 2026-12-02-saved-query-monitoring-lineage.seed.py:
//
//   node ../docs/feedback-loops/2026-12-02-saved-query-monitoring-lineage.verify.mjs seed.json out-dir
//
// Prints one PASS/FAIL line per check and saves a screenshot per check.
import { createRequire } from 'node:module';
import { readFileSync, mkdirSync, existsSync } from 'node:fs';
const require = createRequire(new URL('../../frontend/package.json', import.meta.url));
const { chromium } = require('@playwright/test');

const [seedFile, outDir = 'lineage-evidence'] = process.argv.slice(2);
const seed = JSON.parse(readFileSync(seedFile, 'utf8'));
const PASSWORD = process.env.BOW_PASSWORD || 'Password123!';
const BASE = process.env.BOW_UI || 'http://localhost:3000';
mkdirSync(outDir, { recursive: true });

// A project-pinned Playwright may expect another browser build: use the
// sandbox's pre-installed Chromium when there is one.
const browser = await chromium.launch(existsSync('/opt/pw-browsers/chromium') ? { executablePath: '/opt/pw-browsers/chromium' } : {});
const results = [];

async function as(person, fn) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
  const page = await ctx.newPage();
  await page.goto(`${BASE}/users/sign-in`);
  await page.fill('#email', seed.people[person] || person);
  await page.fill('#password', PASSWORD);
  await page.click('button[type=submit]');
  await page.waitForURL((u) => !u.toString().includes('sign-in'), { timeout: 60000 });
  await page.waitForTimeout(2500);
  try { await fn(page); } finally { await ctx.close(); }
}

async function check(name, page, ok) {
  let pass = false, detail = '';
  try { pass = await ok(); } catch (e) { detail = String(e).slice(0, 200); }
  await page.screenshot({ path: `${outDir}/${name}.png` });
  results.push({ name, pass });
  console.log(`${pass ? 'PASS' : 'FAIL'} ${name}${detail ? ' — ' + detail : ''}`);
}

// Waits up to 15s for the text (isVisible() alone does not wait).
const visible = (page, text) => page.getByText(text, { exact: false }).first()
  .waitFor({ state: 'visible', timeout: 15000 }).then(() => true, () => false);
// The sidebar lists this exact conversation (by id: titles can repeat).
const listed = (page, reportId) => page.locator(`a[href*="/reports/${reportId}"]`).first()
  .waitFor({ state: 'visible', timeout: 15000 }).then(() => true, () => false);

// The author's own conversation stays in their sidebar and opens.
await as('lead', async (page) => {
  await check('lead-sidebar-shows-own-conversation', page, () => listed(page, seed.review));
  await page.goto(`${BASE}/reports/${seed.review}`);
  await page.waitForTimeout(4000);
  await check('lead-opens-own-conversation', page, async () =>
    !(await page.getByText(/not found|access denied|don't have access/i).first().isVisible().catch(() => false))
    && (await visible(page, 'Weekly review')));
});

// A "can query" reader of Agent Alpha sees, opens and runs the saved query.
await as('alpha_analyst', async (page) => {
  await page.goto(`${BASE}/agents/${seed.agents.alpha}`);
  await page.waitForTimeout(4000);
  const queriesTab = page.getByText(/^Queries/).first();
  if (await queriesTab.isVisible().catch(() => false)) { await queriesTab.click(); await page.waitForTimeout(2500); }
  await check('alpha-reader-sees-saved-query-on-agent', page, () => visible(page, 'Album count'));
  await page.goto(`${BASE}/queries/${seed.saved}`);
  await page.waitForTimeout(5000);
  await check('alpha-reader-opens-saved-query-with-rows', page, () => visible(page, '347'));
  await page.goto(`${BASE}/queries/${seed.monitoring}`);
  await page.waitForTimeout(4000);
  await check('alpha-reader-sees-monitoring-query-without-rows', page, async () =>
    (await visible(page, 'Run status counts')) && !(await page.getByText('success', { exact: true }).first().isVisible().catch(() => false)));
  // Running it checks the RUNNER's own monitoring access: a "can query" reader
  // is told why, instead of getting a bare error.
  await page.getByRole('button', { name: /^Run$/ }).first().click().catch(() => {});
  await check('alpha-reader-running-monitoring-query-is-told-why', page, () => visible(page, 'reads monitoring data'));
});

// The analyst keeps their own folder conversation after losing the folder.
await as('analyst', async (page) => {
  await check('analyst-sidebar-keeps-own-folder-conversation', page, () => listed(page, seed.folder_chat));
  await page.goto(`${BASE}/reports/${seed.folder_chat}`);
  await page.waitForTimeout(4000);
  await check('analyst-opens-own-folder-conversation', page, async () =>
    !(await page.getByText(/not found|access denied|don't have access/i).first().isVisible().catch(() => false)));
});

// Nobody else sees them.
await as('squad_analyst', async (page) => {
  await page.goto(`${BASE}/reports/${seed.folder_chat}`);
  await page.waitForTimeout(4000);
  await check('other-person-cannot-open-the-folder-conversation', page, async () =>
    !(await page.getByText('Team 1 questions').first().isVisible().catch(() => false)));
  await page.goto(`${BASE}/queries/${seed.saved}`);
  await page.waitForTimeout(4000);
  await check('other-branch-reader-cannot-open-the-saved-query', page, async () =>
    !(await page.getByText('347').first().isVisible().catch(() => false)));
});

await browser.close();
const failed = results.filter((r) => !r.pass).length;
console.log(`\n${results.length - failed}/${results.length} checks passed`);
process.exit(failed ? 1 : 0);
