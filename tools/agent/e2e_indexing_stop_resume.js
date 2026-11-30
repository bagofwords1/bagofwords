// UI loop: stop a long schema index from the UI, then continue it.
//
//   1. Connect data -> SQLite -> a large file (e.g. 100k tables) -> Connect
//   2. Once the progress bar passes 25%, click Stop: the run stops and the
//      dialog says how many tables it kept.
//   3. Reopen the connection -> Manage connection -> Refresh shared schema:
//      the run continues from the kept tables and completes, showing
//      "N reused from the previous attempt".
//
// Usage (stack up; signs in with BOW_EMAIL / BOW_PASSWORD when the storage
// state is missing or expired):
//   node tools/agent/e2e_indexing_stop_resume.js <sqlite-file> [state.json] [outDir]
// Screenshots + videos land in outDir (default ./indexing-evidence).
const { chromium } = require('playwright');
const path = require('path');

const [DB, STATE = 'state.json', OUT = 'indexing-evidence'] = process.argv.slice(2);
const BASE = process.env.BOW_BASE_URL || 'http://localhost:3000';
const NAME = `Stop-resume ${Date.now() % 100000}`;
const shot = (page, name) => page.screenshot({ path: path.join(OUT, `${name}.png`) });
const nameRe = new RegExp(NAME);

(async () => {
  if (!DB) { console.error('usage: e2e_indexing_stop_resume.js <sqlite-file> [state.json] [outDir]'); process.exit(2); }
  const browser = await chromium.launch();
  const ctx = await browser.newContext({
    viewport: { width: 1400, height: 900 }, deviceScaleFactor: 2,
    storageState: require('fs').existsSync(STATE) ? STATE : undefined,
    recordVideo: { dir: path.join(OUT, 'video'), size: { width: 1400, height: 900 } },
  });
  const page = await ctx.newPage();
  page.setDefaultTimeout(180000);

  await page.goto(`${BASE}/agents`, { waitUntil: 'domcontentloaded' });
  // The redirect to sign-in happens client-side, once the app has loaded.
  const signedOut = await Promise.race([
    page.waitForSelector('#email').then(() => true),
    page.getByText(/^Connections$/i).first().waitFor().then(() => false),
  ]);
  if (signedOut) {
    await page.goto(`${BASE}/users/sign-in?local=true`, { waitUntil: 'domcontentloaded' });
    await page.fill('#email', process.env.BOW_EMAIL || 'admin@example.com');
    await page.fill('#password', process.env.BOW_PASSWORD || 'Password123!');
    await page.click('button[type=submit]');
    await page.waitForURL(u => !u.toString().includes('sign-in'));
    await ctx.storageState({ path: STATE });
    await page.goto(`${BASE}/agents`, { waitUntil: 'domcontentloaded' });
  }

  // 1-2. Create, then stop mid-crawl.
  // Empty org: the "Connect data" call to action. Otherwise the dashed "+"
  // next to CONNECTIONS in the explorer footer.
  await page.getByText(/^Connections$/i).first().waitFor();
  const cta = page.getByRole('button', { name: 'Connect data' });
  if (await cta.count()) await cta.click();
  else await page.getByText(/^Connections$/i).first().locator('xpath=ancestor::div[.//button[contains(@class,"border-dashed")]][1]')
    .locator('button.border-dashed').first().click();
  await page.getByPlaceholder(/search/i).last().fill('sqlite');
  await page.getByText('SQLite', { exact: true }).first().click();
  await page.fill('#connection-name', NAME);
  await page.fill('#database', DB);
  await page.getByRole('button', { name: 'Connect', exact: true }).click();
  const stop = page.getByRole('button', { name: /^Stop$/ });
  await stop.waitFor();
  await page.waitForFunction(() => {
    const bar = document.querySelector('[role=progressbar][aria-valuenow]');
    return bar && Number(bar.getAttribute('aria-valuenow')) >= 25;
  });
  await shot(page, '1-running');
  await stop.click();
  await page.getByText('Indexing stopped').waitFor({ timeout: 30000 });
  const kept = page.getByTestId('indexing-progress-kept');
  await kept.waitFor({ timeout: 30000 });
  await shot(page, '2-stopped');
  console.log('stopped:', await kept.innerText());
  await page.getByRole('button', { name: 'Done' }).click();

  // 3. Reopen and continue.
  const viewAlls = page.getByText('View all', { exact: true });
  for (let i = (await viewAlls.count()) - 1; i >= 0; i--) {
    await viewAlls.nth(i).click();
    await page.waitForTimeout(1500);
    if (await page.getByRole('button', { name: nameRe }).count()) break;
    await page.keyboard.press('Escape');
  }
  await page.getByRole('button', { name: nameRe }).first().click();
  await page.getByText('Manage connection').click();
  await page.getByRole('button', { name: /Refresh shared schema/ }).click();
  const reused = page.getByTestId('indexing-units-reused');
  await reused.waitFor({ timeout: 900000 });
  await shot(page, '3-completed-resumed');
  console.log('completed:', (await reused.innerText()).trim());
  await ctx.close();
  await browser.close();
})();
