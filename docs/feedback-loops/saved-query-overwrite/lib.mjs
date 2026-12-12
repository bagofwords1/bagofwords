import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
export const { chromium } = require('playwright');
import fs from 'node:fs';
export const ORIGIN = 'http://localhost:3000';
export const DIR = process.env.LOOP_DIR || process.cwd();
export async function session(email = process.env.WHO || 'admin@example.com', name = (process.env.WHO || 'admin').split('@')[0], scale = Number(process.env.SCALE || 1)) {
  const browser = await chromium.launch();
  const stateFile = `${DIR}/state-${name}.json`;
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: scale,
    storageState: fs.existsSync(stateFile) ? stateFile : undefined });
  const page = await context.newPage();
  const log = fs.createWriteStream(`${DIR}/http-${name}.jsonl`, { flags: 'a' });
  page.on('response', async (r) => {
    const u = r.url();
    if (!u.includes('/api/')) return;
    if (!/entities|queries/.test(u)) return;
    let body = null;
    if (/entities/.test(u) && r.request().method() !== 'GET' || /overwrite_targets/.test(u)) { try { body = (await r.text()).slice(0, 600); } catch {} }
    log.write(JSON.stringify({ t: Date.now(), m: r.request().method(), u: u.replace(ORIGIN, ''), s: r.status(), req: r.request().postData()?.slice(0, 400) || null, body }) + '\n');
  });
  page.on('pageerror', (e) => console.log('PAGEERROR', e.message.slice(0, 300)));
  page.on('console', (m) => { if (m.type() === 'error' && !/favicon|Failed to load resource/.test(m.text())) console.log('CONSOLE', m.text().slice(0, 300)); });
  if (!fs.existsSync(stateFile)) {
    await page.goto(`${ORIGIN}/users/sign-in`, { waitUntil: 'domcontentloaded', timeout: 240000 });
    await page.waitForSelector('#email', { timeout: 120000 });
    await page.fill('#email', email);
    await page.fill('#password', 'Password123!');
    await page.click('button[type=submit]');
    await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 120000 });
    await page.waitForTimeout(2000);
    if (page.url().includes('/onboarding')) { try { await page.getByText('Skip onboarding').click({ timeout: 8000 }); await page.waitForTimeout(1500); } catch {} }
    await context.storageState({ path: stateFile });
  }
  return { browser, context, page };
}
export const shot = (page, name) => page.screenshot({ path: `${DIR}/shots/${name}.png` });
