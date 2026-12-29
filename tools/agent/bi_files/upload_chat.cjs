(async () => {
// Sign in, attach a QVF + a TWBX in a new chat, ask about them, wait for the
// answer, and log every /api response. Usage: node 01_upload_chat.mjs <out dir> <file>...
const { chromium } = require('playwright');
const { mkdirSync, appendFileSync, writeFileSync } = require('node:fs');

const [out, ...files] = process.argv.slice(2);
mkdirSync(out, { recursive: true });
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
const page = await ctx.newPage();
const apiLog = `${out}/api.jsonl`;
writeFileSync(apiLog, '');
page.on('response', async (r) => {
  if (!r.url().includes('/api/')) return;
  let body = '';
  try { if ((r.headers()['content-type'] || '').includes('json')) body = (await r.text()).slice(0, 4000); } catch {}
  appendFileSync(apiLog, JSON.stringify({ m: r.request().method(), u: r.url(), s: r.status(), req: (r.request().postData() || '').slice(0, 2000), body }) + '\n');
});
const shot = async (n) => page.screenshot({ path: `${out}/${n}.png` });

await page.goto(`${origin}/users/sign-in`);
await page.fill('#email', process.env.BOW_EMAIL || 'admin@example.com');
await page.fill('#password', process.env.BOW_PASSWORD || 'Password123!');
await page.click('button[type=submit]');
await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 60000 });
await page.waitForTimeout(4000);
if (page.url().includes('onboarding')) {
  const skip = page.getByText('Skip onboarding');
  await skip.waitFor({ timeout: 60000 });
  await skip.click();
  await page.waitForTimeout(3000);
}
await page.goto(`${origin}/`);
const input = page.locator('[contenteditable="true"]').first();
await input.waitFor({ timeout: 120000 });
await shot('01_home');

await page.locator('button:has([class*="paper-clip"])').first().click();
const fileInput = page.locator('input[type="file"]').first();
await fileInput.waitFor({ state: 'attached', timeout: 30000 });
await fileInput.setInputFiles(files);
await page.waitForTimeout(8000);
await shot('02_attached_modal');
await page.mouse.click(1300, 150);
await page.waitForTimeout(1000);

await input.click();
await page.keyboard.type('From the uploaded files: how is Sales $ defined, and what does GDP per capita compute?');
await shot('03_draft');
await page.locator('button[class*="rounded-full"]').last().click();
await page.waitForURL(/\/sessions\//, { timeout: 60000 });
console.log('report', page.url());
await page.waitForTimeout(5000);
for (let i = 0; i < 90; i++) {
  const busy = (await page.locator('[data-testid="stop-button"]').count()) > 0;
  if (!busy) break;
  await page.waitForTimeout(2000);
}
await page.waitForTimeout(3000);
await shot('04_answer');
await page.screenshot({ path: `${out}/05_answer_full.png`, fullPage: true });
await ctx.storageState({ path: `${out}/state.json` });
await browser.close();
})().catch(e => { console.error(e); process.exit(1); });
