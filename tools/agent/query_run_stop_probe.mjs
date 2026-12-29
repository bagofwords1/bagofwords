// "Stop a query run" probe: drives the table preview, the custom-query preview
// and the query code editor in the real UI. In each it starts an endless query,
// presses Stop, and checks the connection's running-queries list to confirm
// the statement really ended at the source.
//
// Prereqs (see docs/feedback-loops/2026-12-11-query-run-stop.md):
//   - stack up (tools/agent/boot_stack.sh --dev), org seeded (seed_org.py)
//   - a sqlite source whose `events` table is an endless view after indexing,
//     custom queries enabled, and tools/agent/stop_query_stub_llm.py set as the
//     default model (for the report card that opens the code editor)
//
//   cd frontend
//   node ../tools/agent/query_run_stop_probe.mjs <label> <data_source_id> <connection_id> <out_dir>
//
// <label> "before" only captures the running state (there is no Stop to press);
// any other label presses Stop and asserts the query ended.
// Env: BOW_EMAIL, BOW_PASSWORD, BOW_ORIGIN (default http://localhost:3000),
//      VIDEO=1 to record <out_dir>/<label>.webm
import { createRequire } from 'node:module';
import { mkdirSync, writeFileSync } from 'node:fs';

const require = createRequire(`${process.cwd()}/`);
let chromium;
try { ({ chromium } = require('@playwright/test')); } catch { ({ chromium } = require('playwright')); }

const [label, dsId, connId, outDir] = process.argv.slice(2);
if (!label || !dsId || !connId || !outDir) {
  console.error('usage: node query_run_stop_probe.mjs <label> <data_source_id> <connection_id> <out_dir>');
  process.exit(2);
}
mkdirSync(outDir, { recursive: true });
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
const email = process.env.BOW_EMAIL || 'admin@example.com';
const password = process.env.BOW_PASSWORD || 'Password123!';
const pressStop = label !== 'before';
const SLOW_SQL = 'WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c WHERE x < 3000000000) SELECT count(*) AS n FROM c';
const SLOW_CODE = 'def generate_df(ds_clients, excel_files):\n'
  + '    key = list(ds_clients.keys())[0]\n'
  + `    return ds_clients[key].execute_query(${JSON.stringify(SLOW_SQL)})\n`;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' });
const context = await browser.newContext({
  viewport: { width: 1440, height: 900 },
  permissions: ['clipboard-read', 'clipboard-write'],
  ...(process.env.VIDEO ? { recordVideo: { dir: outDir, size: { width: 1440, height: 900 } } } : {}),
});
const page = await context.newPage();

await page.goto(`${origin}/users/sign-in`, { waitUntil: 'load' });
await page.fill('#email', email);
await page.fill('#password', password);
await page.click('button[type=submit]');
await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 60000 });

const api = (path, method = 'GET', body) => page.evaluate(async ({ path, method, body }) => {
  const token = decodeURIComponent((document.cookie.match(/auth\.token=([^;]+)/) || [])[1] || '').replace(/^Bearer\s+/, '');
  const orgs = await (await fetch('/api/organizations', { headers: { Authorization: `Bearer ${token}` } })).json();
  const r = await fetch(path, {
    method,
    headers: { Authorization: `Bearer ${token}`, 'X-Organization-Id': orgs[0].id, 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  });
  return { status: r.status, json: await r.json().catch(() => null) };
}, { path, method, body });

async function running() {
  const r = await api(`/api/connections/${connId}/queries?scope=running`);
  const items = Array.isArray(r.json) ? r.json : (r.json?.items || r.json?.queries || []);
  return items.length;
}
async function waitRunning(what) {
  const t0 = Date.now();
  while (await running() === 0) {
    if (Date.now() - t0 > 60000) {
      await page.screenshot({ path: `${outDir}/${label}-${what}-never-running.png` });
      throw new Error(`${what}: query never showed as running`);
    }
    await sleep(300);
  }
}
async function goneAfterStop() {
  const t0 = Date.now();
  while (await running() > 0) {
    if (Date.now() - t0 > 30000) return null;
    await sleep(250);
  }
  return Math.round((Date.now() - t0) / 100) / 10;
}
async function paste(locator, text) {
  await page.evaluate((t) => navigator.clipboard.writeText(t), text);
  await locator.click();
  await page.keyboard.press('Control+A');
  await page.keyboard.press('Control+V');
}

const result = { label, surfaces: {} };
async function surface(name, start, stopSel, stoppedSel, close) {
  await start();
  await waitRunning(name);
  await sleep(1200);
  await page.screenshot({ path: `${outDir}/${label}-${name}-running.png` });
  const entry = { stop_buttons_visible: await page.locator(stopSel).count() };
  if (pressStop) {
    await page.locator(stopSel).first().click();
    entry.query_gone_after_s = await goneAfterStop();
    await page.locator(stoppedSel).waitFor({ timeout: 10000 }).catch(() => {});
    entry.stopped_note_visible = await page.locator(stoppedSel).isVisible().catch(() => false);
    await sleep(500);
    await page.screenshot({ path: `${outDir}/${label}-${name}-stopped.png` });
  } else {
    await sleep(3000);
    entry.still_running_after_3s = (await running()) > 0;
  }
  await close();
  if (!pressStop) {
    // Closing the modal: the "before" UI has nothing that ends the query.
    await sleep(2000);
    entry.still_running_after_close = (await running()) > 0;
    await api(`/api/connections/${connId}/queries?scope=running`).then(async (r) => {
      const items = Array.isArray(r.json) ? r.json : (r.json?.items || []);
      for (const q of items) await api(`/api/connections/${connId}/queries/${q.id}/kill`, 'POST');
    });
    const t0 = Date.now();
    while (await running() > 0 && Date.now() - t0 > 30000 === false) await sleep(500);
  }
  result.surfaces[name] = entry;
}

const only = process.env.ONLY || '';  // e.g. ONLY=query-editor

// --- A/B: table preview, custom-query preview (agent tables page) ----------
if (!only || only !== 'query-editor') {
await page.goto(`${origin}/agents/${dsId}/tables`, { waitUntil: 'load' });
await page.locator('[data-testid="table-preview-events"]').waitFor({ timeout: 60000 });
await surface('table-preview',
  async () => {
    await page.click('[data-testid="table-preview-events"]');
    await page.click('[data-testid="table-preview-run"]');
  },
  '[data-testid="table-preview-loading-stop"], [data-testid="table-preview-stop"]',
  '[data-testid="table-preview-stopped"]',
  async () => { await page.keyboard.press('Escape'); await sleep(800); });

await page.click('[data-testid="add-custom-query"]');
const cq = page.locator('[data-testid="custom-query-modal"]');
await cq.waitFor({ timeout: 15000 });
await page.fill('[data-testid="cq-name"]', 'slow_count');
await paste(cq.locator('.monaco-editor').first(), SLOW_SQL);
await surface('custom-query-preview',
  () => page.click('[data-testid="cq-run-preview"]'),
  '[data-testid="cq-stop-preview"]',
  '[data-testid="cq-preview-stopped"]',
  async () => { await cq.locator('button:has-text("Cancel")').click(); await sleep(800); });

}

// --- C: query code editor, opened from a report's data card ----------------
const created = await api('/api/reports', 'POST', { title: `Stop probe (${label})`, data_sources: [dsId] });
if (created.status >= 300) throw new Error(`report create failed: ${created.status}`);
await page.goto(`${origin}/sessions/${created.json.id}`, { waitUntil: 'load' });
const input = page.locator('[contenteditable="true"]').first();
await input.waitFor({ timeout: 120000 });
await input.click();
await page.keyboard.type('List customers SQL: SELECT * FROM customers');
await page.waitForTimeout(500);
await page.locator('button[class*="rounded-full"]').last().click();
// In chat mode the result is a compact link ("Orders by region" is the stub's
// title); opening it shows the full card with its Edit button.
await page.locator('span:visible, a:visible, button:visible').filter({ hasText: /^\s*Orders by region\s*$/ }).last().click({ timeout: 120000 })
  .catch(async (e) => { await page.screenshot({ path: `${outDir}/${label}-no-result.png` }); throw e; });
const edit = page.locator('button[title="Edit query code"]').first();
await edit.waitFor({ timeout: 120000 }).catch(async (e) => {
  await page.screenshot({ path: `${outDir}/${label}-no-card.png` });
  throw e;
});
await sleep(1500);
await page.screenshot({ path: `${outDir}/${label}-card.png` });
await edit.click({ timeout: 30000 });
// Before this change the editor's Run had no test id: its name finds it.
const editorRun = page.locator('[data-testid="query-editor-run"]')
  .or(page.getByRole('button', { name: 'Run', exact: true }));
await editorRun.first().waitFor({ timeout: 20000 });
await paste(page.locator('.monaco-editor').last(), SLOW_CODE);
await surface('query-editor',
  () => editorRun.first().click(),
  '[data-testid="query-editor-stop"]',
  '[data-testid="query-editor-stopped"]',
  async () => { await page.keyboard.press('Escape'); await sleep(800); });

writeFileSync(`${outDir}/${label}.json`, JSON.stringify(result, null, 2));
console.log(JSON.stringify(result, null, 2));
await context.close();
await browser.close();
