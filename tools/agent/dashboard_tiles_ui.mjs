// Drive the per-tile loading flow in a browser
// (docs/feedback-loops/2026-12-04-dashboard-per-tile-loading.md, Loop A).
//
//   NODE_PATH=$(npm root -g) node tools/agent/dashboard_tiles_ui.mjs <page path> <out dir> [--run | --click <selector>] [--stop-after N [--then-rest]] [--reload-at S] [--until S]
//
// Signs in (BOW_EMAIL / BOW_PASSWORD), opens the page, optionally presses
// Run (the ⋮ menu's "Run"), then every second records: the progress bar's
// text, and per chart card inside the artifact frame its run state
// (data-bow-run-state). `--click <selector>` presses that instead (on
// /reports/{id}: [data-testid=artifact-refresh]). Screenshots at 1 s, 5 s, the first chart, and the
// end. `--stop-after N` presses Stop once N charts are no longer updating;
// `--then-rest` then presses "Run the rest" 3 s after the Stop.
// `--reload-at S` reloads the page at S seconds (the runs must carry on).
// Prints a JSON timeline; console errors are listed.
import { createRequire } from 'node:module';
import { mkdirSync, writeFileSync } from 'node:fs';

// The preinstalled Playwright (global): NODE_PATH=$(npm root -g).
const { chromium } = createRequire(import.meta.url)('playwright');

const [path, outDir, ...rest] = process.argv.slice(2);
const arg = (name, dflt) => { const i = rest.indexOf(name); return i >= 0 ? rest[i + 1] : dflt; };
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
const doRun = rest.includes('--run');
const clickSel = arg('--click', null);
const stopAfter = Number(arg('--stop-after', 0));
const reloadAt = Number(arg('--reload-at', 0));
const thenRest = rest.includes('--then-rest');
const until = Number(arg('--until', 120));
mkdirSync(outDir, { recursive: true });

const browser = await chromium.launch();
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, deviceScaleFactor: 1 });
const page = await context.newPage();
const consoleErrors = [];
page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(m.text().slice(0, 300)); });
page.on('pageerror', (e) => consoleErrors.push(String(e).slice(0, 300)));

await page.goto(`${origin}/users/sign-in`, { waitUntil: 'networkidle' }).catch(() => {});
await page.fill('#email', process.env.BOW_EMAIL);
await page.fill('#password', process.env.BOW_PASSWORD);
await Promise.all([page.waitForNavigation({ waitUntil: 'networkidle' }).catch(() => {}), page.click('button[type=submit]')]);
await page.waitForTimeout(1000);

await page.goto(`${origin}${path}`, { waitUntil: 'networkidle' }).catch(() => {});
await page.waitForTimeout(1500);

async function frameStates() {
  for (const f of page.frames()) {
    try {
      const n = await f.evaluate(() => document.querySelectorAll('[data-bow-viz-host],[data-bow-viz]').length);
      if (!n) continue;
      return await f.evaluate(() => {
        const out = { cards: 0, states: {} };
        document.querySelectorAll('[data-bow-viz-host],[data-bow-viz]').forEach((el) => {
          if (el.parentElement && el.parentElement.closest('[data-bow-viz-host]')) return;
          out.cards += 1;
          const s = el.getAttribute('data-bow-run-state') || 'ready';
          out.states[s] = (out.states[s] || 0) + 1;
        });
        return out;
      });
    } catch { /* detached */ }
  }
  return null;
}

async function progressText() {
  const el = page.locator('[data-testid=chart-run-progress-text]');
  return (await el.count()) ? (await el.first().innerText()).trim() : null;
}

const t0 = Date.now();
if (clickSel) {
  await page.click(clickSel);
} else if (doRun) {
  await page.click('[data-testid=app-menu]');
  await page.getByRole('menuitem', { name: /^(Run|Ejecutar|הרצה)$/ }).first().click()
    .catch(async () => { await page.getByText(/^Run$/).first().click(); });
}
const timeline = [];
let shotFirst = false; let stopped = false; let reloaded = false; let stoppedAt = 0; let rested = false;
while ((Date.now() - t0) / 1000 < until) {
  const s = Math.round((Date.now() - t0) / 100) / 10;
  const states = await frameStates();
  const text = await progressText();
  timeline.push({ s, progress: text, states: states?.states, cards: states?.cards });
  if (Math.abs(s - 1) < 0.6 || Math.abs(s - 5) < 0.6) await page.screenshot({ path: `${outDir}/t${Math.round(s)}.png` });
  const busy = (states?.states?.running || 0) + (states?.states?.queued || 0);
  if (!shotFirst && states && busy > 0 && busy < states.cards) { shotFirst = true; await page.screenshot({ path: `${outDir}/first-chart.png` }); }
  if (stopAfter && !stopped && states && busy > 0 && states.cards - busy >= stopAfter) {
    stopped = true; stoppedAt = s;
    await page.click('[data-testid=chart-run-stop]').catch(() => {});
    timeline.push({ s, action: 'stop' });
  }
  if (thenRest && stopped && !rested && s >= stoppedAt + 3) {
    rested = true;
    await page.screenshot({ path: `${outDir}/stopped.png` });
    await page.click('[data-testid=chart-run-rest]').catch(() => {});
    timeline.push({ s, action: 'run-rest' });
  }
  if (reloadAt && !reloaded && s >= reloadAt) {
    reloaded = true;
    timeline.push({ s, action: 'reload' });
    await page.reload({ waitUntil: 'load' }).catch(() => {});
  }
  if (s > 3 && !text && states && !busy && (!thenRest || rested) && (!(doRun || clickSel) || timeline.some((x) => x.progress))) break;
  await page.waitForTimeout(1000);
}
await page.waitForTimeout(800);
await page.screenshot({ path: `${outDir}/end.png` });
const result = { path, timeline, consoleErrors };
writeFileSync(`${outDir}/timeline.json`, JSON.stringify(result, null, 1));
console.log(JSON.stringify({ steps: timeline.length, last: timeline[timeline.length - 1], consoleErrors: consoleErrors.slice(0, 8) }));
await browser.close();
