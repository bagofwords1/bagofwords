// How long a figure in an answer ({{show:<id>}}) waits before it draws,
// driven like a user on the real stack with a real LLM.
//
//   cd frontend && node ../tools/agent/figure_latency_probe.mjs [runs]
//
// Env: BOW_ORIGIN (default http://localhost:3000), BOW_EMAIL, BOW_PASSWORD,
//      PROMPT (default: two charts in one answer),
//      SHOT=<path.png> (screenshot the first figure 2 s after it appears).
//
// In the page it records, against one clock:
//   - the SSE events that matter (tool.finished for create_data, block.upsert
//     carrying a create_data tool execution, visualization.refined,
//     completion.finished), read from a tee of the run's own stream;
//   - each figure's first appearance and every data-state change.
// It prints one JSON line per run with, per figure, `wait_ms` (appeared ->
// ready) and `ready_after_refined_ms` (ready - the last refined event for its
// tool execution). A figure that turns ready ~VIZ_WAIT_MS (12 s) after it
// appeared, long after its refinement arrived, missed the refinement.
import { createRequire } from 'node:module';

const { chromium } = createRequire(import.meta.url)('playwright');
const BASE = process.env.BOW_ORIGIN || 'http://localhost:3000';
const RUNS = Number(process.argv[2] || 1);
const PROMPT = process.env.PROMPT || 'Chart revenue by billing country as a bar chart, and show the top 5 genres by revenue as a column chart.';

const INIT = () => {
  const t0 = performance.timeOrigin;
  const now = () => Math.round(t0 + performance.now());
  const log = (window.__probe = { events: [], figures: {} });
  // Tee every SSE response and note the events we care about.
  const origFetch = window.fetch;
  window.fetch = async (...args) => {
    const res = await origFetch(...args);
    if (!(res.headers.get('content-type') || '').includes('text/event-stream') || !res.body) return res;
    const [a, b] = res.body.tee();
    (async () => {
      const reader = b.getReader();
      const dec = new TextDecoder();
      let buf = '';
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let i;
        while ((i = buf.indexOf('\n\n')) >= 0) {
          const chunk = buf.slice(0, i); buf = buf.slice(i + 2);
          const ev = (chunk.match(/^event: ?(.*)$/m) || [])[1];
          const dataLine = chunk.split('\n').filter((l) => l.startsWith('data:')).map((l) => l.slice(5).trim()).join('');
          let data = null; try { data = JSON.parse(dataLine); } catch {}
          const d = data?.data || data || {};
          const type = ev || data?.event;
          if (type === 'visualization.refined') log.events.push({ t: now(), type, te: d.tool_execution_id, refined: d.refined });
          else if (type === 'tool.finished' && d.tool_name === 'create_data') log.events.push({ t: now(), type, te: d.tool_execution_id, pending: !!d.result_json?.viz_pending });
          else if (type === 'block.upsert' && d.block?.tool_execution?.tool_name === 'create_data') log.events.push({ t: now(), type, te: d.block.tool_execution.id, pending: !!d.block.tool_execution.result_json?.viz_pending });
          else if (type === 'completion.finished') log.events.push({ t: now(), type });
        }
      }
    })().catch(() => {});
    return new Response(a, { status: res.status, statusText: res.statusText, headers: res.headers });
  };
  // Figure appearances and state changes.
  const seen = () => {
    document.querySelectorAll('[data-testid="chat-figure"]').forEach((f, idx) => {
      const key = f.querySelector('.pf-label')?.textContent?.trim() || `#${idx}`;
      const rec = (log.figures[key] ??= { appeared: now(), states: [] });
      const st = f.getAttribute('data-state');
      if (rec.states.at(-1)?.state !== st) rec.states.push({ t: now(), state: st });
    });
  };
  new MutationObserver(seen).observe(document, { subtree: true, childList: true, attributes: true, attributeFilter: ['data-state'] });
};

const browser = await chromium.launch();
for (let r = 0; r < RUNS; r++) {
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 });
  await context.addInitScript(INIT);
  const page = await context.newPage();
  await page.goto(`${BASE}/users/sign-in`);
  await page.fill('#email', process.env.BOW_EMAIL || 'admin@example.com');
  await page.fill('#password', process.env.BOW_PASSWORD || 'Password123!');
  await page.click('button[type="submit"]');
  await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 60000 });
  await page.goto(`${BASE}/`);
  const box = page.locator('.mention-input-field').first();
  await box.waitFor({ state: 'visible', timeout: 120000 });
  await page.waitForTimeout(1200);
  await box.click();
  await box.fill(PROMPT);
  await page.keyboard.press('Enter');
  await page.waitForURL(/\/sessions\//, { timeout: 60000 });
  const t0 = Date.now();
  let shot = !process.env.SHOT;
  while (Date.now() - t0 < 300000) {
    const p = await page.evaluate(() => window.__probe);
    const first = Object.values(p.figures)[0];
    if (!shot && first && Date.now() - first.appeared > 2000) {
      shot = true;
      const fig = page.locator('[data-testid="chat-figure"]').first();
      await fig.scrollIntoViewIfNeeded().catch(() => {});
      await fig.screenshot({ path: process.env.SHOT }).catch(() => {});
    }
    const finished = p.events.some((e) => e.type === 'completion.finished');
    const figs = Object.values(p.figures);
    if (shot && finished && figs.every((f) => f.states.at(-1)?.state === 'ready')) break;
    await page.waitForTimeout(250);
  }
  await page.waitForTimeout(1000);
  const p = await page.evaluate(() => window.__probe);
  const start = Math.min(...p.events.map((e) => e.t), ...Object.values(p.figures).map((f) => f.appeared));
  const rel = (t) => (t == null ? null : t - start);
  const lastRefined = Math.max(...p.events.filter((e) => e.type === 'visualization.refined').map((e) => e.t), -Infinity);
  const figures = Object.entries(p.figures).map(([k, f]) => {
    const ready = f.states.find((s) => s.state === 'ready')?.t ?? null;
    return {
      figure: k,
      appeared_ms: rel(f.appeared),
      ready_ms: rel(ready),
      wait_ms: ready == null ? null : ready - f.appeared,
      ready_after_refined_ms: ready == null || lastRefined === -Infinity ? null : ready - lastRefined,
      states: f.states.map((s) => `${s.state}@${rel(s.t)}`).join(' '),
    };
  });
  console.log(JSON.stringify({
    run: r + 1,
    url: page.url(),
    events: p.events.map((e) => `${e.type}${e.pending ? '(pending)' : ''}${e.refined != null ? `(refined=${e.refined})` : ''} ${String(e.te || '').slice(0, 8)}@${rel(e.t)}`),
    figures,
  }));
  await context.close();
}
await browser.close();
