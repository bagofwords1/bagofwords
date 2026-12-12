// Drive the connection's Caching tab and the custom-table modal through a
// refresh job's life in a real browser: start, watch, stop, fail, retry.
// Asserts what the admin sees and captures screenshots.
//
// Prereqs: the stack, a seeded org, the 10M-row database behind
// tools/agent/cache_durability_proxy.py, tools/agent/cache_durability_setup.py,
// and the tables the live loop creates (orders_10m, orders_medium).
//
//   cd frontend
//   node ../tools/agent/cache_durability_ui.mjs "Shop 10M (Postgres)" <out_dir> [--locale he] [--scene tour]
//
// `--scene tour` only opens the tab and takes screenshots (used for the
// other-locale pass); the default drives everything.
// Env: BOW_ORIGIN (default http://localhost:3000), BOW_EMAIL, BOW_PASSWORD,
// PW_CHROMIUM (default /opt/pw-browsers/chromium), CACHE_LOOP_PG_CONTROL (the
// proxy's control URL, for the failure scene; skipped when unset).
import { mkdirSync } from 'node:fs';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
let chromium;
try { ({ chromium } = require('@playwright/test')); } catch { ({ chromium } = require('playwright')); }

const [connectionName, outDir, ...rest] = process.argv.slice(2);
if (!connectionName || !outDir) {
  console.error('usage: node cache_durability_ui.mjs <connection name> <out_dir> [--locale he] [--scene tour]');
  process.exit(2);
}
const flag = (name, fallback) => { const i = rest.indexOf(name); return i >= 0 ? rest[i + 1] : fallback; };
const locale = flag('--locale', 'en');
const scene = flag('--scene', 'all');
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
const email = process.env.BOW_EMAIL || 'admin@example.com';
const password = process.env.BOW_PASSWORD || 'Password123!';
const control = process.env.CACHE_LOOP_PG_CONTROL || '';
const BIG = 'orders_10m';
const MEDIUM = 'orders_medium';
mkdirSync(outDir, { recursive: true });

const checks = [];
const check = (name, ok, detail = '') => {
  checks.push({ name, ok: !!ok, detail });
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? '  — ' + detail : ''}`);
};

const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' });
const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, deviceScaleFactor: 2 });
const page = await context.newPage();
const panel = page.locator('[data-testid="connection-caching"]');
const row = (name) => page.locator(`[data-testid="caching-table-${name}"]`);
const state = (name) => row(name).getAttribute('data-status');
const shot = async (name, target = page) => {
  await target.screenshot({ path: `${outDir}/${name}.png` });
  console.log(`shot  ${outDir}/${name}.png`);
};
const until = async (fn, timeout = 30000, every = 400) => {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    const value = await fn().catch(() => null);
    if (value) return value;
    await page.waitForTimeout(every);
  }
  return null;
};

try {
  await page.goto(`${origin}/users/sign-in`, { waitUntil: 'networkidle' }).catch(() => {});
  await page.fill('#email', email);
  await page.fill('#password', password);
  await Promise.all([
    page.waitForNavigation({ waitUntil: 'networkidle' }).catch(() => {}),
    page.click('button[type=submit]'),
  ]);
  await page.waitForTimeout(1500);
  if (locale !== 'en') await page.evaluate((l) => localStorage.setItem('bow.locale', l), locale);

  // Agents → the connection → Manage connection → Caching.
  await page.goto(`${origin}/agents`, { waitUntil: 'networkidle' }).catch(() => {});
  await page.locator('button, a').filter({ hasText: /^(View all|Ver todo|הצג הכל|הצגת הכול)$/ }).last().click({ timeout: 15000 })
    .catch(async () => { await page.locator('[data-testid="connections-view-all"]').click(); });
  await page.getByRole('button', { name: connectionName }).first().click({ timeout: 15000 })
    .catch(async () => { await page.getByText(connectionName, { exact: true }).last().click(); });
  await page.locator('button.access-meta').filter({ hasText: /./ }).last().click({ timeout: 15000 });
  await page.locator('[data-testid="connection-modal-tabs"]').waitFor({ timeout: 20000 });
  await shot('01-connection-modal-tabs');
  const tab = page.locator('[data-testid="connection-tab-caching"]');
  check('the connection modal has a Caching tab', await tab.count() === 1, (await tab.textContent().catch(() => '')) || '');
  await tab.click();
  await row(BIG).waitFor({ timeout: 20000 });
  await page.waitForTimeout(500);
  {
    // Nothing in the tab may be pushed outside the modal: the buttons live in the last column.
    const fits = await page.evaluate(() => {
      const tab = document.querySelector('[data-testid="connection-caching"]');
      const box = tab.parentElement.getBoundingClientRect();
      return [...tab.querySelectorAll('button')].every((b) => {
        const r = b.getBoundingClientRect();
        return r.width === 0 || (r.left >= box.left - 1 && r.right <= box.right + 1);
      });
    });
    check('every button of the tab is inside the modal', fits);
  }
  await shot('02-caching-tab');
  if (locale === 'he' || locale === 'ar') {
    check('the page is right-to-left', (await page.evaluate(() => document.documentElement.dir)) === 'rtl');
  }

  if (scene === 'tour') {
    await row(BIG).click();
    await page.locator('[data-testid="caching-runs"] button').first().waitFor({ timeout: 15000 });
    await page.locator('[data-testid="caching-runs"] button').first().click();
    await page.locator('[data-testid="caching-run-log"]').waitFor({ timeout: 15000 });
    check('a run opens to its log', await page.locator('[data-testid="caching-run-log"] > div').count() > 3);
    await shot('03-run-log');
  } else {
    check('the 10M table is listed with its row count', /10,000,000/.test(await row(BIG).innerText()),
      (await row(BIG).innerText()).replace(/\s+/g, ' ').slice(0, 120));

    // --- Refresh, watch it run, read the live log, stop it ---------------------
    const clicked = Date.now();
    await page.click(`[data-testid="caching-refresh-${BIG}"]`);
    const active = await until(async () => ['pending', 'running'].includes(await state(BIG)), 5000, 100);
    check('Refresh returns at once and the table shows as queued or running', !!active, `${Date.now() - clicked} ms`);
    await until(async () => /rows so far/.test(await row(BIG).innerText()), 60000);
    check('rows are counted while it loads', /Loading rows.*rows so far/s.test(await row(BIG).innerText()),
      (await page.locator(`[data-testid="caching-table-${BIG}"] [data-testid="caching-status-line"]`).innerText().catch(() => '')));
    check('a Stop button replaces Refresh', await page.locator(`[data-testid="caching-stop-${BIG}"]`).count() === 1
      && await page.locator(`[data-testid="caching-refresh-${BIG}"]`).count() === 0);
    await row(BIG).click();
    await page.locator('[data-testid="caching-run-running"] button').first().click({ timeout: 15000 });
    await page.locator('[data-testid="caching-run-log"]').waitFor({ timeout: 15000 });
    const before = await page.locator('[data-testid="caching-run-log"] > div').count();
    await until(async () => (await page.locator('[data-testid="caching-run-log"] > div').count()) > before, 30000);
    const after = await page.locator('[data-testid="caching-run-log"] > div').count();
    check('the log of the running refresh grows while open', after > before, `${before} → ${after} lines`);
    await shot('03-refresh-running-live-log');

    const stopClicked = Date.now();
    await page.click(`[data-testid="caching-stop-${BIG}"]`);
    const stopped = await until(async () => (await state(BIG)) === 'cancelled', 20000, 200);
    check('Stop ends the refresh within seconds', !!stopped, `${((Date.now() - stopClicked) / 1000).toFixed(1)} s`);
    const text = await row(BIG).innerText();
    check('the table says who stopped it and still has its 10,000,000 rows',
      /Stopped by/.test(text) && /10,000,000/.test(text), text.replace(/\s+/g, ' ').slice(0, 160));
    check('the stopped run is in the history', await page.locator('[data-testid="caching-run-cancelled"]').count() >= 1);
    await shot('04-stopped');
    await row(BIG).click();

    // --- A failure that is retried by itself -----------------------------------
    if (control) {
      await fetch(`${control}/drop?after=20000000&times=1`);
      await page.click(`[data-testid="caching-refresh-${MEDIUM}"]`);
      const retrying = await until(async () => (await state(MEDIUM)) === 'retrying', 90000, 300);
      check('a dropped connection shows as a scheduled retry, with its time', !!retrying
        && /Trying again at/.test(await row(MEDIUM).innerText()),
      (await row(MEDIUM).innerText()).replace(/\s+/g, ' ').slice(0, 160));
      await row(MEDIUM).click();
      await page.locator('[data-testid="caching-run-failed"] button').first().click({ timeout: 15000 });
      const error = await page.locator('[data-testid="caching-run-error"]').innerText({ timeout: 15000 }).catch(() => '');
      check('the failed run says which step failed and why', /Refresh failed while/.test(error), error.replace(/\s+/g, ' ').slice(0, 200));
      await shot('05-failed-retry-scheduled');
      check('the waiting retry can be cancelled', await page.locator(`[data-testid="caching-stop-${MEDIUM}"]`).count() === 1);
      const healed = await until(async () => (await state(MEDIUM)) === 'ok', 180000, 1000);
      const retryRun = await page.locator('[data-testid="caching-runs"]').innerText();
      check('the retry runs by itself and the table is up to date again', !!healed && /Retry/.test(retryRun),
        retryRun.replace(/\s+/g, ' ').slice(0, 140));
      await shot('06-retried-ok');
      await row(MEDIUM).click();
      await fetch(`${control}/pass`);
    }

    // --- The table's own modal follows the run and can stop it -----------------
    await page.click(`[data-testid="caching-edit-${BIG}"]`);
    const modal = page.locator('[data-testid="custom-query-modal"]');
    await modal.waitFor({ timeout: 15000 });
    await page.click('[data-testid="cq-tab-runs"]');
    await page.locator('tr[data-testid^="cq-run-"]').first().waitFor({ timeout: 15000 });
    await page.click('[data-testid="cq-refresh-now"]');
    const strip = page.locator('[data-testid="cq-active-run"]');
    await strip.waitFor({ timeout: 10000 });
    await until(async () => /rows so far/.test(await strip.innerText()), 60000);
    check('the table modal follows the refresh: step, rows and a Stop button',
      /Loading rows/.test(await strip.innerText()) && await page.locator('[data-testid="cq-stop"]').count() === 1,
      (await page.locator('[data-testid="cq-active-run-label"]').innerText()).slice(0, 100));
    check('Refresh is disabled while one is running', await page.locator('[data-testid="cq-refresh-now"]').isDisabled());
    await shot('07-table-modal-running', modal);
    await page.click('[data-testid="cq-stop"]');
    const gone = await until(async () => (await strip.count()) === 0, 20000, 200);
    check('Stop in the table modal ends it', !!gone && await page.locator('tr[data-testid="cq-run-cancelled"]').count() >= 1);
    await page.locator('tr[data-testid="cq-run-cancelled"]').first().click();
    await page.waitForTimeout(800);
    check('the stopped run keeps its log and its reason',
      /Stopped by/.test(await page.locator('[data-testid="cq-run-error"]').innerText().catch(() => ''))
      && await page.locator('[data-testid="cq-run-events"] li').count() > 2);
    await shot('08-table-modal-stopped', modal);
    await modal.getByRole('button', { name: 'Cancel', exact: true }).click();
    await modal.waitFor({ state: 'detached', timeout: 10000 });

    // --- New cached table from the connection ----------------------------------
    await page.click('[data-testid="caching-new"]');
    await modal.waitFor({ timeout: 15000 });
    check('New cached table opens the editor on this connection',
      (await modal.innerText()).includes(connectionName) || await modal.locator('[data-testid="cq-save"]').count() === 1);
    await shot('09-new-cached-table', modal);
  }
} catch (error) {
  check('the script ran to the end', false, String(error).slice(0, 300));
  await shot('error').catch(() => {});
} finally {
  await browser.close();
}

const failed = checks.filter((c) => !c.ok);
console.log(`\n${checks.length - failed.length} passed, ${failed.length} failed`);
process.exit(failed.length ? 1 : 0);
