// UI evidence for deferred built-in tools.
//
//   node tools/agent/deferred_tools_ui.cjs <out-dir> shot <report-id> <name>
//   node tools/agent/deferred_tools_ui.cjs <out-dir> live "<prompt>" <name>
//
// shot: open a finished report and screenshot the run (tool cards expanded).
// live: start a new report, send <prompt> in the UI and record the run as video
//       plus screenshots at the search and at the end.
// Env: BOW_EMAIL, BOW_PASSWORD, BOW_ORIGIN (default http://localhost:3000)
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const [outDir, mode, arg, name] = process.argv.slice(2);
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
const email = process.env.BOW_EMAIL || 'admin@example.com';
const password = process.env.BOW_PASSWORD || 'Password123!';
fs.mkdirSync(outDir, { recursive: true });

(async () => {
  const browser = await chromium.launch();
  const context = await browser.newContext({
    viewport: { width: 1280, height: 900 },
    deviceScaleFactor: 2,
    ...(mode === 'live' ? { recordVideo: { dir: path.join(outDir, '.video'), size: { width: 1280, height: 900 } } } : {}),
  });
  const page = await context.newPage();
  await page.goto(`${origin}/users/sign-in`, { waitUntil: 'networkidle' }).catch(() => {});
  await page.fill('#email', email);
  await page.fill('#password', password);
  await Promise.all([page.waitForNavigation({ waitUntil: 'networkidle' }).catch(() => {}), page.click('button[type=submit]')]);
  await page.waitForTimeout(1500);

  if (mode === 'shot') {
    await page.goto(`${origin}/sessions/${arg}`, { waitUntil: 'networkidle' }).catch(() => {});
    await page.waitForTimeout(4000);
    // Unfold the run's steps ("Worked for 6s") so the tool cards show.
    await page.getByText(/Worked for/).first().click({ timeout: 5000 }).catch(() => {});
    await page.waitForTimeout(1500);
    await page.screenshot({ path: path.join(outDir, `${name}.png`) });
  } else {
    await page.goto(`${origin}/`, { waitUntil: 'networkidle' }).catch(() => {});
    await page.waitForTimeout(2500);
    // The composer is a textarea on some builds and a contenteditable on others.
    const box = page.locator('textarea:visible, [contenteditable="true"]:visible').first();
    await box.click();
    await page.keyboard.type(arg, { delay: 5 });
    await page.keyboard.press('Enter');
    let shotSearch = false;
    for (let i = 0; i < 120; i++) {
      await page.waitForTimeout(500);
      const body = await page.locator('body').innerText().catch(() => '');
      if (!shotSearch && /Searching tools|Found \d+ tool/.test(body)) {
        await page.screenshot({ path: path.join(outDir, `${name}-search.png`) });
        shotSearch = true;
      }
      // Done when the composer is idle again (no stop button) after some output.
      const stop = await page.locator('button[aria-label*="Stop" i], button:has-text("Stop")').count();
      if (i > 10 && stop === 0) break;
    }
    await page.waitForTimeout(3000);
    await page.screenshot({ path: path.join(outDir, `${name}-done.png`) });
    console.log('url', page.url());
  }
  await context.close();
  await browser.close();
  if (mode === 'live') {
    const dir = path.join(outDir, '.video');
    const f = fs.readdirSync(dir).find((x) => x.endsWith('.webm'));
    if (f) fs.renameSync(path.join(dir, f), path.join(outDir, `${name}.webm`));
    fs.rmSync(dir, { recursive: true, force: true });
  }
})();
