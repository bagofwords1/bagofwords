import { session, shot, ORIGIN } from './lib.mjs';
const [prompt, tag, reportId] = process.argv.slice(2);
const { browser, page } = await session();
await page.goto(ORIGIN + (reportId ? `/reports/${reportId}` : '/'), { waitUntil: 'domcontentloaded', timeout: 240000 });
const input = page.locator('[contenteditable="true"]').last();
await input.waitFor({ timeout: 120000 });
await page.waitForTimeout(3000);
await input.click();
await page.keyboard.type(prompt, { delay: 5 });
await page.waitForTimeout(800);
await shot(page, `${tag}_typed`);
await page.locator('button[class*="rounded-full"]').last().click();
await page.waitForURL(/\/reports\//, { timeout: 60000 });
console.log('report', page.url().split('/reports/')[1]);
const want = Number(process.argv[5] || 1);
const t0 = Date.now();
while (Date.now() - t0 < 240000) {
  const cards = await page.getByText('Save Query', { exact: true }).count() + await page.getByText('Saved Query', { exact: true }).count();
  const busy = await page.locator('[data-testid="stop-button"]').count();
  if (cards >= want && !busy) break;
  await page.waitForTimeout(2000);
}
console.log('done in', Math.round((Date.now() - t0) / 1000), 's');
await page.waitForTimeout(2000);
await shot(page, `${tag}_done`);
console.log('saveButtons', await page.getByText('Save Query', { exact: true }).count());
await browser.close();
