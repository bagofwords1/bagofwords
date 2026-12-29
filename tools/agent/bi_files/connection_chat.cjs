// Create a report on one agent (data source) through the API, ask a question
// in the UI and wait for the answer. Reuses upload_chat.cjs's session.
//   node tools/agent/bi_files/connection_chat.cjs <out dir> <state.json> <data_source_id> <question>
// Env: BOW_ORIGIN (default http://localhost:3000)
const { chromium } = require('playwright');
const { mkdirSync, appendFileSync, writeFileSync } = require('node:fs');
(async () => {
  const [out, state, dsId, question] = process.argv.slice(2);
  const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
  mkdirSync(out, { recursive: true });
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, storageState: state });
  const page = await ctx.newPage();
  writeFileSync(`${out}/api.jsonl`, '');
  page.on('response', async (r) => {
    if (!r.url().includes('/api/')) return;
    let body = '';
    try { if ((r.headers()['content-type'] || '').includes('json')) body = (await r.text()).slice(0, 4000); } catch {}
    appendFileSync(`${out}/api.jsonl`, JSON.stringify({ m: r.request().method(), u: r.url(), s: r.status(), body }) + '\n');
  });
  await page.goto(`${origin}/`);
  await page.locator('[contenteditable="true"]').first().waitFor({ timeout: 120000 });
  const rep = await page.evaluate(async (dsId) => {
    const tok = decodeURIComponent((document.cookie.match(/auth\.token=([^;]+)/) || [])[1] || '');
    const orgs = await (await fetch('/api/organizations', { headers: { Authorization: `Bearer ${tok}` } })).json();
    const H = { Authorization: `Bearer ${tok}`, 'X-Organization-Id': orgs[0].id, 'Content-Type': 'application/json' };
    const r = await fetch('/api/reports', { method: 'POST', headers: H, body: JSON.stringify({ title: 'BI connection', data_sources: [dsId], files: [] }) });
    return { s: r.status, j: await r.json() };
  }, dsId);
  console.log('create report', rep.s, rep.j.id);
  await page.goto(`${origin}/sessions/${rep.j.id}`);
  const input = page.locator('[contenteditable="true"]').first();
  await input.waitFor({ timeout: 120000 });
  await page.waitForTimeout(2000);
  await input.click();
  await page.keyboard.type(question);
  await page.screenshot({ path: `${out}/01_draft.png` });
  await page.locator('button[class*="rounded-full"]').last().click();
  await page.waitForTimeout(6000);
  for (let i = 0; i < 90; i++) {
    if ((await page.locator('[data-testid="stop-button"]').count()) === 0) break;
    await page.waitForTimeout(2000);
  }
  await page.waitForTimeout(3000);
  await page.screenshot({ path: `${out}/02_answer.png` });
  await page.screenshot({ path: `${out}/03_answer_full.png`, fullPage: true });
  writeFileSync(`${out}/report_id`, rep.j.id);
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
