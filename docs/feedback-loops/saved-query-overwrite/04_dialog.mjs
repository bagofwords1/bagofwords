// Open the report, expand every result card, click the Nth card's "Save Query",
// then act: "new" (save as new), "update" (switch + update), "look" (screenshots only).
import { session, shot, ORIGIN } from './lib.mjs';
const [reportId, tag, nth = '0', action = 'look', who = 'admin', search = ''] = process.argv.slice(2);
const { browser, page } = await session(who === 'admin' ? 'admin@example.com' : who, who.split('@')[0]);
await page.goto(`${ORIGIN}/reports/${reportId}`, { waitUntil: 'domcontentloaded', timeout: 240000 });
await page.getByText(/Worked for/).first().waitFor({ timeout: 120000 });
await page.waitForTimeout(2000);
for (const el of await page.getByText(/Worked for/).all()) { await el.click(); await page.waitForTimeout(400); }
for (const el of await page.getByText(/^Created “/).all()) { await el.click(); await page.waitForTimeout(700); }
await page.waitForTimeout(1500);
const badges = await page.locator('button:has-text("Save Query"), span:has-text("Saved Query")').allInnerTexts();
console.log('cards', JSON.stringify(badges.map(s => s.trim())));
const btn = page.getByText('Save Query', { exact: true }).nth(Number(nth));
await btn.scrollIntoViewIfNeeded();
await btn.click();
await page.getByTestId('entity-save-submit').waitFor({ timeout: 30000 });
await page.waitForTimeout(2500);
await shot(page, `${tag}_1_dialog`);
const toggle = await page.getByTestId('entity-save-mode').count();
const panel = await page.getByTestId('entity-update-panel').count();
console.log('toggle', toggle, 'updatePanelOpenByDefault', panel, 'submit', (await page.getByTestId('entity-save-submit').innerText()).trim());
if (action === 'update') {
  if (!panel) await page.getByTestId('entity-save-mode-update').click();
  await page.waitForTimeout(1500);
  if (search) {
    await page.getByTestId('entity-update-target').click();
    await page.waitForTimeout(600);
    await shot(page, `${tag}_2a_picker`);
    await page.keyboard.type(search, { delay: 30 });
    await page.waitForTimeout(1500);
    await shot(page, `${tag}_2b_search`);
    await page.locator('[data-testid^="entity-update-option-"]').first().click();
    await page.waitForTimeout(1500);
  }
  await shot(page, `${tag}_2_update`);
  console.log('target', (await page.getByTestId('entity-update-target').innerText()).trim());
  console.log('hint', await page.getByTestId('entity-update-suggested').count() ? (await page.getByTestId('entity-update-suggested').innerText()).trim() : null);
  console.log('warning', (await page.getByTestId('entity-update-warning').innerText()).replace(/\s+/g, ' ').trim());
  console.log('titleField', await page.locator('input[placeholder="Revenue by month"]').inputValue());
  await page.getByTestId('entity-save-submit').click();
} else if (action === 'new') {
  await page.getByTestId('entity-save-submit').click();
}
if (action !== 'look') {
  await page.waitForTimeout(2500);
  await shot(page, `${tag}_3_after`);
  const after = await page.locator('button:has-text("Save Query"), span:has-text("Saved Query")').allInnerTexts();
  console.log('cardsAfter', JSON.stringify(after.map(s => s.trim())));
}
await browser.close();
