// Screenshots of the decision actions: the harness editor's Decisions group
// (when each action runs, the continue-or-stop condition) and conversations
// where a decision stopped a run or acted between steps.
//
//   cd frontend
//   node ../tools/agent/harness_actions_ui.mjs <out_dir> [<stopped_report_id> [<every_step_report_id>]]
//
// The report ids come from tools/agent/harness_actions_live.py (reports titled
// actions-live-guard-off-topic and actions-live-every-step).
// Env: BOW_EMAIL, BOW_PASSWORD, BOW_ORIGIN, PW_CHROMIUM (see harness_ui.mjs).
import { createRequire } from 'node:module';
const { chromium } = createRequire(`${process.cwd()}/`)('playwright');
import { mkdirSync } from 'node:fs';

const [outDir, stoppedId, stepId] = process.argv.slice(2);
if (!outDir) { console.error('usage: node harness_actions_ui.mjs <out_dir> [<stopped_report_id> [<every_step_report_id>]]'); process.exit(2); }
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
const email = process.env.BOW_EMAIL || 'admin@example.com';
const password = process.env.BOW_PASSWORD || 'Password123!';
mkdirSync(outDir, { recursive: true });

const launch = process.env.BOW_SANDBOX_DEVBOX === '1' ? {} : { executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' };
const browser = await chromium.launch(launch);
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
const page = await context.newPage();
const problems = [];
page.on('pageerror', e => problems.push(`pageerror: ${e.message}`));
const tid = (id) => page.locator(`[data-testid="${id}"]`);
const settle = (ms = 700) => page.waitForTimeout(ms);
const shot = (name, opts = {}) => page.screenshot({ path: `${outDir}/${name}.png`, ...opts });

await page.goto(`${origin}/users/sign-in`, { waitUntil: 'networkidle' }).catch(() => {});
await page.fill('#email', email);
await page.fill('#password', password);
await Promise.all([page.waitForNavigation({ waitUntil: 'networkidle' }).catch(() => {}), page.click('button[type=submit]')]);
await settle(2500);

// 1. The editor: when each decision runs.
await page.goto(`${origin}/harnesses/new`, { waitUntil: 'networkidle' }).catch(() => {});
await tid('harness-name').waitFor();
await settle(1500);
await tid('harness-name').fill('Music store only');
await tid('harness-description').fill('Stops requests that are not about the store, cleans context as it goes');
await tid('harness-group-toggle-decisions').click();
await settle();
const rows = await page.locator('[data-testid="harness-group-decisions"] [data-testid^="harness-setting-"]').count();
console.log('settings in the Decisions group:', rows);
await tid('harness-change-decision_guard').click();
await page.locator('[data-testid="harness-setting-decision_guard"] select').selectOption('step');
await tid('harness-change-decision_guard_condition').click();
await page.locator('[data-testid="harness-setting-decision_guard_condition"] input')
  .fill("The request is about the music store's data");
await tid('harness-change-decision_clean_context').click();
await page.locator('[data-testid="harness-setting-decision_clean_context"] select').selectOption('step');
await tid('harness-change-decision_saved_query').click();
await page.locator('[data-testid="harness-setting-decision_saved_query"] select').selectOption('off');
const savedChoices = await page.locator('[data-testid="harness-setting-decision_saved_query"] select option').allInnerTexts();
console.log('saved-query choices:', savedChoices.join(' | '));
await settle();
await tid('harness-group-decisions').scrollIntoViewIfNeeded();
await shot('actions-editor', { fullPage: true });
await tid('harness-save').click();
await page.waitForURL(/\/harnesses\/[0-9a-f-]{36}$/, { timeout: 15000 });
await settle(2000);
console.log('saved; changed in Decisions:', (await tid('harness-group-count-decisions').innerText()).trim());
const harnessUrl = page.url();

// 2. Conversations.
async function conversation(id, name) {
  if (!id) return;
  await page.goto(`${origin}/sessions/${id}`, { waitUntil: 'networkidle' }).catch(() => {});
  await settle(4000);
  const fold = page.locator('[data-testid="run-fold-toggle"], button:has-text("step")').first();
  if (!(await page.locator('[data-testid^="decision-"]').count()) && await fold.count()) {
    await fold.click().catch(() => {});
    await settle(800);
  }
  console.log(`${name}: decision steps shown:`, await page.locator('[data-testid^="decision-"]').count());
  await shot(name);
}
await conversation(stoppedId, 'actions-stopped');
await conversation(stepId, 'actions-every-step');

// Leave nothing behind.
await page.goto(harnessUrl, { waitUntil: 'networkidle' }).catch(() => {});
await settle(1500);
await tid('harness-delete').click();
await tid('harness-confirm-delete').click();
await settle(1500);

console.log(problems.length ? `problems:\n  ${problems.join('\n  ')}` : 'no page errors');
await browser.close();
