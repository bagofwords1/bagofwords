// node 05_evidence.mjs <reportId> <name> <locale> <dark:0|1> <mode:new|update>
import { session, ORIGIN, DIR } from './lib.mjs';
const [reportId, name, locale = 'en', dark = '0', mode = 'update'] = process.argv.slice(2);
const { browser, page } = await session();
await page.addInitScript(([l, d]) => { localStorage.setItem('bow.locale', l); localStorage.setItem('nuxt-color-mode', d === '1' ? 'dark' : 'light'); }, [locale, dark]);
await page.goto(`${ORIGIN}/reports/${reportId}`, { waitUntil: 'domcontentloaded', timeout: 240000 });
await page.locator('[contenteditable="true"]').last().waitFor({ timeout: 120000 });
await page.waitForTimeout(4000);
const worked = page.locator('span.cursor-pointer, button, div').filter({ hasText: /^(Worked for|עבד|עבדתי)/ });
// expand: click the collapsed reasoning headers and the created-data rows by structure
for (const el of await page.locator('text=/Worked for|עבד/').all()) { try { await el.click({ timeout: 2000 }); await page.waitForTimeout(400); } catch {} }
for (const el of await page.locator('text=/^(Created|נוצר|יצר)/').all()) { try { await el.click({ timeout: 2000 }); await page.waitForTimeout(700); } catch {} }
await page.waitForTimeout(1500);
const btn = page.locator('button:has(.i-heroicons-bookmark), button:has([class*="bookmark"])').first();
console.log('saveBtns', await btn.count());
await btn.scrollIntoViewIfNeeded(); await btn.click();
await page.getByTestId('entity-save-submit').waitFor({ timeout: 30000 });
await page.waitForTimeout(2500);
if (mode !== 'new') {
  await page.getByTestId('entity-update-target').click(); await page.waitForTimeout(900);
  if (mode === 'picker') { await page.screenshot({ path: `${DIR}/shots/ev_${name}.png` }); await browser.close(); process.exit(0); }
  await page.locator('[data-testid^="entity-update-option-"]:not([data-testid$="-new"])').first().click(); await page.waitForTimeout(1800);
  if (mode === 'details') { await page.getByTestId('entity-update-edit-details').click(); await page.waitForTimeout(800); }
  if (mode === 'submit') { await page.getByTestId('entity-save-submit').click(); await page.waitForTimeout(2500); }
}
await page.screenshot({ path: `${DIR}/shots/ev_${name}.png` });
console.log('dir', await page.evaluate(() => document.documentElement.dir), 'dark', await page.evaluate(() => document.documentElement.classList.contains('dark')));
await browser.close();
