// Ask the agent questions against the music-store SQL Server agent through
// the chat UI and save a screenshot + the report id per prompt.
// Setup: tools/agent/procedure_exec_live.py (see its docstring).
//
//   cd frontend
//   node ../tools/agent/procedure_exec_ui.mjs <out dir> "<prompt>" ["<prompt>" ...]
//
// Env: BOW_EMAIL, BOW_PASSWORD, BOW_ORIGIN (default http://localhost:3000)
import { createRequire } from 'node:module';
import { mkdirSync, writeFileSync, appendFileSync } from 'node:fs';

// Resolve Playwright from the cwd (frontend/), not from this file's folder.
const { chromium } = createRequire(`${process.cwd()}/`)('playwright');

const [outDir, ...prompts] = process.argv.slice(2);
if (!outDir || !prompts.length) {
  console.error('usage: node procedure_exec_ui.mjs <out dir> "<prompt>" ...');
  process.exit(2);
}
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
mkdirSync(outDir, { recursive: true });

const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' });
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
const page = await context.newPage();
page.on('response', (r) => {
  if (r.url().includes('/api/')) appendFileSync(`${outDir}/http.jsonl`, JSON.stringify({ url: r.url(), status: r.status() }) + '\n');
});

await page.goto(`${origin}/users/sign-in`);
await page.waitForSelector('#email', { timeout: 120000 });
await page.fill('#email', process.env.BOW_EMAIL || 'admin@example.com');
await page.fill('#password', process.env.BOW_PASSWORD || 'Password123!');
await page.click('button[type=submit]');
await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 60000 });

const results = [];
const seen = new Set();
for (const [i, prompt] of prompts.entries()) {
  await page.goto(`${origin}/`);
  const input = page.locator('[contenteditable="true"]').first();
  await input.waitFor({ timeout: 120000 });
  await page.waitForTimeout(2000);
  // BOW_AGENT scopes the chat to one agent (default: Auto).
  if (process.env.BOW_AGENT) {
    // The picker is a multi-select that remembers the last choice: reset to
    // Auto first, then pick the one agent.
    await page.getByTestId('agent-scope-trigger').click();
    await page.getByTestId('agent-scope-auto').click();
    await page.waitForTimeout(500);
    if (!(await page.getByTestId('agent-scope-panel').count())) await page.getByTestId('agent-scope-trigger').click();
    await page.getByTestId('agent-scope-panel').getByText(process.env.BOW_AGENT, { exact: true }).click();
    await page.waitForTimeout(800);
    await page.mouse.click(1000, 820);  // empty main area, away from the sidebar
  }
  await input.click();
  await page.keyboard.type(prompt);
  await page.screenshot({ path: `${outDir}/${i + 1}_draft.png` });
  await page.locator('button[class*="rounded-full"]').last().click();
  // A new report each time: skip any report id this run already saw.
  const idOf = (u) => (String(u).split('/sessions/')[1] || '').split(/[?#/]/)[0];
  await page.waitForURL((u) => idOf(u) && !seen.has(idOf(u)), { timeout: 60000 });
  const reportId = idOf(page.url());
  seen.add(reportId);
  // Done when the stop button is gone for a few seconds in a row.
  let quiet = 0;
  for (let t = 0; t < 300 && quiet < 4; t++) {
    await page.waitForTimeout(2000);
    const busy = await page.locator('[data-testid="stop-button"]').count();
    quiet = busy ? 0 : quiet + 1;
  }
  await page.waitForTimeout(2000);
  await page.screenshot({ path: `${outDir}/${i + 1}_done.png`, fullPage: true });
  results.push({ prompt, reportId });
  console.log(JSON.stringify({ prompt, reportId }));
}
writeFileSync(`${outDir}/reports.json`, JSON.stringify(results, null, 2));
await browser.close();
