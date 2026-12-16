// Screenshot the "Tools & MCP" section of /settings/ai_settings; with "toggle",
// switch "Defer rarely used tools" and log the PUT status. Run from frontend/:
//   node ../tools/agent/ai_setting_shot.cjs <out.png> [toggle]
const { chromium } = require('playwright');
const [out, action] = process.argv.slice(2);
const origin = 'http://localhost:3000';
(async () => {
  const browser = await chromium.launch({ executablePath: '/opt/pw-browsers/chromium', args: ['--no-sandbox'] });
  const context = await browser.newContext({ viewport: { width: 1280, height: 1000 }, deviceScaleFactor: 2 });
  const page = await context.newPage();
  await page.goto(`${origin}/users/sign-in`, { waitUntil: 'networkidle' }).catch(() => {});
  await page.fill('#email', process.env.BOW_EMAIL || 'admin@example.com');
  await page.fill('#password', process.env.BOW_PASSWORD || 'Password123!');
  await Promise.all([page.waitForNavigation({ waitUntil: 'networkidle' }).catch(() => {}), page.click('button[type=submit]')]);
  await page.waitForTimeout(1500);
  if (page.url().includes('/onboarding')) {
    await page.getByText('Skip onboarding', { exact: false }).click({ timeout: 4000 }).catch(() => {});
    await page.waitForTimeout(1500);
  }
  await page.goto(`${origin}/settings/ai_settings`, { waitUntil: 'networkidle' }).catch(() => {});
  await page.waitForTimeout(2500);
  const section = page.locator('[data-testid="ai-section-tools"]');
  if ((await section.getAttribute('aria-expanded').catch(() => null)) !== 'true') {
    await section.locator('button[aria-expanded]').first().click().catch(() => {});
  }
  await page.waitForTimeout(1000);
  const row = page.locator('[data-testid="ai-setting-defer_builtin_tools"]');
  console.log('row present:', await row.count());
  if (action === 'toggle' && await row.count()) {
    const resp = page.waitForResponse(r => r.url().includes('/settings') && r.request().method() === 'PUT', { timeout: 10000 }).catch(() => null);
    await row.locator('button[role="switch"]').first().click();
    const r = await resp; console.log('PUT status:', r && r.status());
    await page.waitForTimeout(1000);
  }
  await section.scrollIntoViewIfNeeded();
  await section.screenshot({ path: out });
  await browser.close();
})();
