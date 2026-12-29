// One chat turn through the real UI, for the private-connectors-in-Monitoring loop.
//
//   cd frontend && node ../tools/agent/private_monitoring_chat.mjs <email> <outDir> <label> <agentName|-> <question>
//
// Signs in as <email> (seed password), optionally pins one agent, sends the
// question and waits for the answer. With tools/agent/private_monitoring_stub_llm.py
// as the model, the question carries the tool call to make. Prints the report id
// and whether the conversation shows its "Private conversation" lock.
// Env: EXPECT (regex the answer must contain); EWS_USER / EWS_PASSWORD to fill
// a sign-in card when the reply offers one.
import { mkdirSync, appendFileSync } from 'node:fs';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const { chromium } = require('playwright');
const [email, OUT, label, agentName, question] = process.argv.slice(2);
const BASE = 'http://localhost:3000';
mkdirSync(OUT, { recursive: true });
const browser = await chromium.launch();
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
const page = await ctx.newPage();
page.setDefaultTimeout(30000); page.setDefaultNavigationTimeout(240000);
page.on('response', r => { if (r.url().includes('/api/') && r.status() >= 400) appendFileSync(`${OUT}/${label}-api-errors.log`, `${r.status()} ${r.request().method()} ${r.url().replace(BASE, '')}\n`); });
const shot = async n => { await page.waitForTimeout(700); await page.screenshot({ path: `${OUT}/${n}` }); console.log('captured', n); };
const fail = async why => { await page.screenshot({ path: `${OUT}/FAIL-${label}.png`, fullPage: true }); console.error('FAIL:', why); await browser.close(); process.exit(1); };
const waitFor = async (p, ms = 300000, step = 2500) => { const t = Date.now(); while (Date.now() - t < ms) { if (await p()) return true; await page.waitForTimeout(step); } return false; };
const bodyText = () => page.locator('body').innerText();
await page.goto(`${BASE}/users/sign-in`, { waitUntil: 'domcontentloaded' });
await page.locator('#email').waitFor({ timeout: 180000 });
await page.fill('#email', email); await page.fill('#password', 'Password123!');
await page.click('button[type=submit]');
await page.waitForURL(u => !String(u).includes('/users/sign-in'), { timeout: 90000 }).catch(() => fail('sign-in did not complete'));
await page.waitForTimeout(2500);
await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded' });
const box = page.locator('[contenteditable=true]').first();
await box.waitFor({ timeout: 180000 });
await page.waitForTimeout(2500);
if (agentName && agentName !== '-') {
  await page.locator('[data-testid=agent-scope-trigger]').first().click();
  const panel = page.locator('[data-testid=agent-scope-panel]');
  await panel.waitFor({ timeout: 15000 });
  const search = panel.locator('[data-testid=agent-scope-search]');
  if (await search.count()) await search.fill(agentName);
  await panel.getByText(agentName, { exact: true }).first().click();
  await page.keyboard.press('Escape').catch(() => {});
  await page.waitForTimeout(500);
}
await box.click();
await page.keyboard.type(question, { delay: 3 });
await page.keyboard.press('Enter');
await page.waitForURL(/\/sessions\//, { timeout: 90000 }).catch(() => fail('the question did not start a report'));
const reportId = page.url().split('/sessions/')[1].split(/[?#/]/)[0];
const finished = async () => (await page.locator('[data-testid="stop-button"]').count()) === 0 && (await page.locator('.markdown-wrapper').count()) > 0;
if (process.env.EWS_USER) {
  const card = page.locator('[data-testid=request-agent-signin]');
  const connect = card.locator('[data-testid=signin-connect]');
  if (!(await waitFor(async () => (await connect.count()) > 0, 240000))) await fail('no Connect card in the reply');
  await card.scrollIntoViewIfNeeded();
  await connect.first().click();
  await page.locator('input[type=password]').first().waitFor({ timeout: 20000 });
  await page.waitForTimeout(1500);
  const note = page.locator('[data-testid=connection-privacy-note]');
  console.log('privacy note:', (await note.count()) ? `${await note.getAttribute('data-level')} | ${(await note.innerText()).trim()}` : '(none)');
  await page.locator('input[type=text]:visible').last().fill(process.env.EWS_USER);
  await page.locator('input[type=password]').first().fill(process.env.EWS_PASSWORD);
  await shot(`${label}-signin-dialog.png`);
  await page.getByRole('button', { name: /^Save$/ }).click();
  if (!(await waitFor(async () => (await card.locator('[data-testid=signin-connected]').count()) > 0, 90000))) await fail('the card did not flip to Connected');
  await card.locator('[data-testid=signin-ask-again]').click();
  await page.waitForTimeout(4000);
}
const expect = process.env.EXPECT ? new RegExp(process.env.EXPECT, 'i') : null;
if (!(await waitFor(async () => (await finished()) && (!expect || expect.test(await bodyText())), 420000))) await fail(`not answered${expect ? ' with ' + expect : ''}`);
await page.waitForTimeout(4000);
await shot(`${label}-answer.png`);
const lock = page.locator('[data-testid=report-private-lock]');
console.log('conversation lock:', (await lock.count()) ? (await lock.first().innerText()).trim() || 'shown' : '(none)');
console.log(`REPORT ${label} ${reportId}`);
await browser.close();
