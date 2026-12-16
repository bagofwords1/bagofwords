// Feedback loop for docs/feedback-loops/2026-12-16-evals-tests-main-run-to-case.md
// usage (from frontend/, stack up, admin@example.com seeded):
//   OUT=/tmp/shots node ../docs/feedback-loops/evals-tests-main-run-to-case/evals_loop.mjs after <agentId> ["<case prompt>"] [tag]
//   label "before" stops after the landing screenshot.
import { chromium } from '@playwright/test';
import fs from 'node:fs';
const [label, agent, caseName = 'How many artists are in the store?', tag = ''] = process.argv.slice(2);
const OUT = process.env.OUT; fs.mkdirSync(OUT, { recursive: true });
const browser = await chromium.launch({ executablePath: '/opt/pw-browsers/chromium' });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
const page = await ctx.newPage();
const api = []; page.on('response', r => { if (r.url().includes('/api/tests')) api.push(`${r.status()} ${r.request().method()} ${r.url().replace(/^.*\/api/, '/api')}`) });
const shot = async n => page.screenshot({ path: `${OUT}/${label}${tag}-${n}.png` });
await page.goto('http://localhost:3000/users/sign-in', { timeout: 180000, waitUntil: 'domcontentloaded' }); await page.waitForSelector('#email', { timeout: 180000 }); await page.fill('#email', 'admin@example.com'); await page.fill('#password', 'Password123!');
await page.click('button[type=submit]'); await page.waitForTimeout(3000);
if (page.url().includes('/onboarding')) { await page.getByText('Skip onboarding').click().catch(()=>{}); await page.waitForTimeout(1500) }
await page.goto(`http://localhost:3000/agents/${agent}/evals`, { timeout: 180000, waitUntil: 'domcontentloaded' });
await page.getByText('test cases', { exact: false }).first().waitFor({ timeout: 120000 });
await page.waitForTimeout(2500);
const tabs = await page.locator('div.flex.items-center.gap-1 > button').allInnerTexts();
const firstVisible = await page.locator('table thead th').allInnerTexts().catch(()=>[]);
console.log(JSON.stringify({ step: 'landing', tabs: tabs.slice(0, 2), tableHeaders: firstVisible }));
await shot('01-landing');
if (label === 'before') { console.log(api.join('\n')); await browser.close(); process.exit(0) }
await page.getByRole('button', { name: 'Test Runs', exact: true }).click(); await page.waitForTimeout(1500);
await shot('02-runs');
await page.locator('button.text-blue-600').filter({ hasText: caseName }).first().click();
await page.getByText(caseName).first().waitFor();
await page.waitForTimeout(1500);
// expand the case row
await page.waitForTimeout(1500); if (!(await page.getByTestId('open-test-case').count())) await page.locator('button').filter({ hasText: caseName }).first().click();
await page.waitForTimeout(1500); await shot('03a-run-detail'); await page.getByTestId('open-test-case').waitFor({ timeout: 30000 });
await page.waitForTimeout(1000); await shot('03-run-expanded');
await page.getByTestId('open-test-case').click();
await page.waitForTimeout(2500);
const hl = await page.locator('tr.bg-blue-50').count();
const hlText = hl ? await page.locator('tr.bg-blue-50').first().innerText() : '';
const pager = await page.getByText(/Page \d|Showing/).first().innerText().catch(()=> '');
const modalOpen = await page.locator('[role=dialog]').count();
const modalPrompt = modalOpen ? (await page.locator('[role=dialog]').first().innerText()).slice(0, 200) : '';
console.log(JSON.stringify({ step: 'after-open-case', highlighted: hl, hlText: hlText.slice(0,80), pager, modalOpen, modalPrompt }));
await shot('04-case-editor');
await page.mouse.click(30, 30); await page.keyboard.press('Escape'); await page.waitForTimeout(1200);
await shot('05-case-highlighted');
console.log(api.join('\n'));
await browser.close();
