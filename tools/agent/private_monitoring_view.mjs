// What one viewer gets in Monitoring for a set of conversations, through the
// real UI session: the conversation and trace endpoints, the runs table row,
// the report page, and a screenshot of the row and the trace.
//
//   cd frontend && node ../tools/agent/private_monitoring_view.mjs <viewerEmail> <outDir> <prefix> <label=reportId>...
//
// Prints (and writes <prefix>-summary.json) per conversation: whether content
// is withheld, what the row and the trace carry, the report page's status,
// and which of NEEDLES (a |-separated list of strings that only the content
// holds) are on screen.
import { mkdirSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const { chromium } = require('playwright');
const [viewer, OUT, prefix, ...pairs] = process.argv.slice(2);
const BASE = 'http://localhost:3000';
mkdirSync(OUT, { recursive: true });
const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
const page = await ctx.newPage();
page.setDefaultTimeout(30000); page.setDefaultNavigationTimeout(240000);
await page.goto(`${BASE}/users/sign-in`, { waitUntil: 'domcontentloaded' });
await page.locator('#email').waitFor({ timeout: 180000 });
await page.fill('#email', viewer); await page.fill('#password', 'Password123!');
await page.click('button[type=submit]');
await page.waitForURL(u => !String(u).includes('/users/sign-in'), { timeout: 90000 });
await page.waitForTimeout(2500);
const api = (path, method = 'GET') => page.evaluate(async ([p, m]) => {
  const token = decodeURIComponent((document.cookie.split('; ').find(c => c.startsWith('auth.token=')) || '').split('=').slice(1).join('=')).replace(/^Bearer\s+/i, '');
  const orgs = await (await fetch('/api/organizations', { headers: { Authorization: `Bearer ${token}` } })).json();
  const r = await fetch(p, { method: m, headers: { Authorization: `Bearer ${token}`, 'X-Organization-Id': orgs[0].id } });
  let body = null; try { body = await r.json(); } catch {}
  return { status: r.status, body };
}, [path, method]);
const summary = {};
const runs = await api('/api/console/diagnosis/runs?limit=50');
const items = runs.body?.items || [];
for (const pair of pairs) {
  const [label, reportId] = pair.split('=');
  const conv = await api(`/api/console/reports/${reportId}/conversation`);
  const turns = conv.body?.turns || [];
  const out = { conversation_status: conv.status, report_title: conv.body?.report_title ?? null, private_turns: conv.body?.private_turns ?? null, turns: [] };
  for (const t of turns) {
    const tr = await api(`/api/console/agent_executions/${t.agent_execution_id}`);
    const blocks = tr.body?.completion_blocks || [];
    const tools = blocks.filter(b => b.tool_execution).map(b => ({
      tool: b.tool_execution.tool_name, status: b.tool_execution.status,
      has_arguments: !!(b.tool_execution.arguments_json && Object.keys(b.tool_execution.arguments_json).length),
      has_result: !!(b.tool_execution.result_json || b.tool_execution.result_summary),
    }));
    const row = items.find(i => i.id === t.agent_execution_id);
    out.turns.push({ trace_status: tr.status, content_withheld: !!(t.content_withheld || tr.body?.content_withheld), can_reveal: !!tr.body?.can_reveal,
      prompt: (t.user_prompt || '').slice(0, 70) || null, answer: (t.assistant_content || '').replace(/\s+/g, ' ').slice(0, 110) || null,
      tools, error_json: tr.body?.agent_execution?.error_json ?? null,
      row: row ? { user: row.user?.name || row.user?.email, prompt: (row.prompt || '').slice(0, 50) || null, report_title: row.report?.title ?? null, status: row.status, tools: row.tools?.total ?? row.tool_count ?? null, cost: row.cost_usd ?? row.cost ?? null } : null });
  }
  const report = await api(`/api/reports/${reportId}`);
  out.report_page_status = report.status;
  summary[label] = out;
  // UI: open the trace of this report's last run from the runs table
  await page.goto(`${BASE}/monitoring/diagnosis?q=${encodeURIComponent('report_id:' + reportId)}`, { waitUntil: 'domcontentloaded' });
  await page.locator('[data-testid=run-row]').first().waitFor({ timeout: 180000 }).catch(() => {});
  await page.waitForTimeout(2500);
  if (await page.locator('[data-testid=run-row]').count()) {
    await page.locator('[data-testid=expand-row]').first().click().catch(() => {});
    await page.waitForTimeout(1500);
    await page.screenshot({ path: `${OUT}/${prefix}-${label}-row.png` });
    await page.locator('[data-testid=run-row]').first().locator('td').nth(1).click();
    await page.waitForTimeout(6000);
    await page.screenshot({ path: `${OUT}/${prefix}-${label}-trace.png` });
    out.ui_shows = { private_banner: await page.locator('[data-testid=trace-private-banner]').count() > 0, private_row: await page.locator('[data-testid=run-private-content]').count() > 0 };
    out.ui_body = await page.locator('body').innerText();
  }
}
const needles = (process.env.NEEDLES || '').split('|').filter(Boolean);
for (const [label, out] of Object.entries(summary)) {
  out.ui_content_found = needles.filter(n => new RegExp(n, 'i').test(out.ui_body || ''));
  delete out.ui_body;
}
writeFileSync(`${OUT}/${prefix}-summary.json`, JSON.stringify(summary, null, 1));
console.log(JSON.stringify(summary, null, 1));
await browser.close();
