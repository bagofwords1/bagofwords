// Screenshots for prompt rate limits. Run from frontend/:
//   node ../tools/agent/prompt_rate_limit_shots.cjs <out-dir> <locale> settings
//   node ../tools/agent/prompt_rate_limit_shots.cjs <out-dir> <locale> chat <report-id>
// "settings": the Prompt rate limits section and the webhook rows of
// /settings/ai_settings. "chat": sends one prompt in the report (the caller has
// already used the budget) and captures the refusal (toast + error block).
const { chromium } = require('playwright');
const [outDir, locale, mode, reportId] = process.argv.slice(2);
const origin = 'http://localhost:3000';
(async () => {
  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 });
  await context.addInitScript((loc) => { try { localStorage.setItem('bow.locale', loc) } catch (e) {} }, locale);
  const page = await context.newPage();
  await page.goto(`${origin}/users/sign-in`, { waitUntil: 'networkidle' }).catch(() => {});
  await page.fill('#email', process.env.BOW_EMAIL || 'admin@example.com');
  await page.fill('#password', process.env.BOW_PASSWORD || 'Password123!');
  await Promise.all([page.waitForNavigation({ waitUntil: 'networkidle' }).catch(() => {}), page.click('button[type=submit]')]);
  await page.waitForTimeout(1500);

  if (mode === 'settings') {
    await page.goto(`${origin}/settings/ai_settings`, { waitUntil: 'networkidle' }).catch(() => {});
    await page.waitForTimeout(2500);
    for (const id of ['rate_limits', 'workspace']) {
      const section = page.locator(`[data-testid="ai-section-${id}"]`);
      console.log(id, 'present:', await section.count());
      if (!(await section.count())) continue;
      if ((await section.getAttribute('aria-expanded').catch(() => null)) !== 'true') {
        await section.locator('button[aria-expanded]').first().click().catch(() => {});
      }
      await page.waitForTimeout(800);
      await section.scrollIntoViewIfNeeded();
      await section.screenshot({ path: `${outDir}/settings-${id}-${locale}.png` });
    }
  } else if (mode === 'chat') {
    await page.goto(`${origin}/sessions/${reportId}`, { waitUntil: 'networkidle' }).catch(() => {});
    await page.waitForTimeout(3000);
    const box = page.locator('[contenteditable="true"]').last();
    await box.click();
    await page.keyboard.type(locale === 'he' ? 'כמה שירים יש?' : 'How many tracks are there?');
    const resp = page.waitForResponse(r => r.url().includes('/completions') && r.request().method() === 'POST', { timeout: 15000 }).catch(() => null);
    await page.keyboard.press('Enter');
    const r = await resp;
    console.log('POST status:', r && r.status());
    await page.waitForTimeout(1500);
    await page.screenshot({ path: `${outDir}/chat-refused-${locale}.png` });
  }
  await browser.close();
})();
