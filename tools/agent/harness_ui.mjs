// Screenshots of the Harness UI: Admin > Harnesses (the list, the organization
// default with its locks, a harness editor) and the prompt box (the picker and
// the quick edit). Drives the real UI as the signed-in user.
//
//   cd frontend
//   node ../tools/agent/harness_ui.mjs <out_dir> [--as admin|builder|member]
//
// admin (default): locks a setting on the organization default, creates two
//   harnesses, shares one with a role, and edits one from the prompt box.
// builder: someone who may only create harnesses (run
//   tools/agent/harness_policy_live.py once to give builder@example.com that
//   role): what they see, and what the server refuses.
// member: a plain member: no Admin entry, the picker without edit buttons.
// Env: BOW_PASSWORD, BOW_ORIGIN (default http://localhost:3000),
// PW_CHROMIUM (default /opt/pw-browsers/chromium; unset it in a DevBox).
import { createRequire } from 'node:module';
const { chromium } = createRequire(`${process.cwd()}/`)('playwright');
import { mkdirSync } from 'node:fs';

const [outDir, ...rest] = process.argv.slice(2);
if (!outDir) { console.error('usage: node harness_ui.mjs <out_dir> [--as admin|builder|member]'); process.exit(2); }
const who = rest.includes('--as') ? rest[rest.indexOf('--as') + 1] : 'admin';
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
const email = process.env.BOW_EMAIL || `${who}@example.com`;
const password = process.env.BOW_PASSWORD || 'Password123!';
mkdirSync(outDir, { recursive: true });

const launch = process.env.BOW_SANDBOX_DEVBOX === '1' ? {} : { executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' };
const browser = await chromium.launch(launch);
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
const page = await context.newPage();
const problems = [];
page.on('pageerror', e => problems.push(`pageerror: ${e.message}`));
const refused = [];
page.on('response', async r => {
  if (!r.url().includes('/api/harnesses') || r.status() < 400) return;
  let code = ''; try { code = (await r.json()).error_code || ''; } catch {}
  refused.push(`${r.status()} ${r.request().method()} ${new URL(r.url()).pathname} ${code}`);
});
const shot = (name, opts = {}) => page.screenshot({ path: `${outDir}/${name}${who === 'admin' ? '' : '-' + who}.png`, ...opts });
const tid = (id) => page.locator(`[data-testid="${id}"]`);
const settle = (ms = 700) => page.waitForTimeout(ms);
const row = (key) => `[data-testid="harness-setting-${key}"]`;

await page.goto(`${origin}/users/sign-in`, { waitUntil: 'networkidle' }).catch(() => {});
await page.fill('#email', email);
await page.fill('#password', password);
await Promise.all([page.waitForNavigation({ waitUntil: 'networkidle' }).catch(() => {}), page.click('button[type=submit]')]);
await settle(2500);
console.log(`[${who}] old Harnesses entry in the main menu:`, await page.locator('a[href="/harnesses"]').count());

async function openPicker() {
  await page.goto(`${origin}/`, { waitUntil: 'networkidle' }).catch(() => {});
  await settle(3000);
  const button = tid('prompt-setup-button');
  if (!(await button.count())) { console.log(`[${who}] no harness-and-connectors menu in the prompt box`); return false; }
  await button.first().click();
  await settle();
  console.log(`[${who}] menu:`, (await tid('prompt-setup-panel').innerText()).replace(/\n+/g, ' | '));
  console.log(`[${who}] old plug button: ${await tid('connectors-trigger').count()}, connector rows: ${await page.locator('[data-testid^="connector-row-"]').count()}`);
  console.log(`[${who}] edit buttons: ${await page.locator('[data-testid^="harness-edit-"]').count()}, New harness: ${await tid('harness-option-new').count()}`);
  return true;
}

if (who === 'member') {
  await page.goto(`${origin}/settings/harnesses`, { waitUntil: 'networkidle' }).catch(() => {});
  await settle(2000);
  console.log('[member] opening /settings/harnesses lands on:', new URL(page.url()).pathname);
  await openPicker();
  await shot('harness-picker');
} else if (who === 'builder') {
  await page.goto(`${origin}/settings/harnesses`, { waitUntil: 'networkidle' }).catch(() => {});
  await settle(2500);
  console.log('[builder] list rows:', await page.locator('[data-testid^="harness-row-"]').count());
  await shot('harness-list');
  // The default is readable, not editable.
  await tid('harness-row-default').click();
  await tid('harness-editor').waitFor();
  await settle(1500);
  console.log('[builder] save button on the organization default:', await tid('harness-save').count());
  // A new harness: a locked setting offers no change, loosening is refused.
  await page.goto(`${origin}/settings/harnesses/new`, { waitUntil: 'networkidle' }).catch(() => {});
  await tid('harness-name').waitFor();
  await settle(1500);
  await tid('harness-name').fill('Builder experiment');
  console.log('[builder] public switch disabled:', await tid('harness-public').isDisabled());
  await tid('harness-group-toggle-loop').click();
  console.log('[builder] can change the locked "max agent steps":', await tid('harness-change-agent_max_steps').count(),
    '· lock shown:', await tid('harness-locked-agent_max_steps').count());
  await tid('harness-group-toggle-safety').click();
  await tid('harness-change-enable_web_fetch').click();   // organization: off -> on = looser
  await settle();
  await tid('harness-save').click();
  await settle(1800);
  await shot('harness-loosen-refused', { fullPage: true });
  // Tightening is fine.
  await tid('harness-reset-enable_web_fetch').click();
  await tid('harness-change-limit_row_count').click();
  await page.locator(`${row('limit_row_count')} input`).fill('200');
  await tid('harness-save').click();
  await page.waitForURL(/\/settings\/harnesses\/[0-9a-f-]{36}$/, { timeout: 15000 });
  await settle(1500);
  console.log('[builder] saved a tighter harness');
  await tid('harness-delete').click();
  await tid('harness-confirm-delete').click();
  await settle(1500);
} else {
  // 1. The list: only the organization default to begin with.
  await page.goto(`${origin}/settings/harnesses`, { waitUntil: 'networkidle' }).catch(() => {});
  await settle(2500);
  await shot('harness-list-empty');

  // 2. The organization default: values and locks.
  await tid('harness-row-default').click();
  await tid('harness-editor').waitFor();
  await settle(1500);
  await tid('harness-group-toggle-loop').click();
  await tid('harness-lock-agent_max_steps').click();
  await tid('harness-group-toggle-safety').click();
  await settle();
  await tid('harness-save').click();
  await settle(1800);
  await shot('harness-org-default', { fullPage: true });

  // 3. A harness for all conversations, offered to everyone.
  await page.goto(`${origin}/settings/harnesses/new`, { waitUntil: 'networkidle' }).catch(() => {});
  await tid('harness-name').waitFor();
  await settle(1500);
  await tid('harness-name').fill('Fast answers');
  await tid('harness-description').fill('Short runs with no sub-agents');
  await tid('harness-public').click();
  await tid('harness-group-toggle-sub_agents').click();
  await tid('harness-change-enable_sub_agents').click();
  await tid('harness-group-toggle-limits').click();
  await tid('harness-change-prompt_rate_limit_per_minute').click();
  await page.locator(`${row('prompt_rate_limit_per_minute')} input`).fill('3');
  await tid('harness-group-toggle-loop').click();
  console.log('[admin] the admin cannot change the locked setting either:', await tid('harness-change-agent_max_steps').count() === 0);
  await tid('harness-save').click();
  await page.waitForURL(/\/settings\/harnesses\/[0-9a-f-]{36}$/, { timeout: 15000 });
  await settle(2500);
  await shot('harness-editor', { fullPage: true });

  // 4. A private one, shared with a role.
  await page.goto(`${origin}/settings/harnesses/new`, { waitUntil: 'networkidle' }).catch(() => {});
  await tid('harness-name').waitFor();
  await settle(1500);
  await tid('harness-name').fill('Analyst deep dive');
  await tid('harness-group-toggle-behaviour').click();
  await tid('harness-change-enable_follow_ups').click();
  await tid('harness-save').click();
  await page.waitForURL(/\/settings\/harnesses\/[0-9a-f-]{36}$/, { timeout: 15000 });
  await settle(2500);
  await tid('harness-access-add').click();
  await settle();
  await page.getByRole('option').filter({ hasText: /^member/i }).first().click();
  await tid('harness-access-add-button').click();
  await settle(1500);
  await tid('harness-access').scrollIntoViewIfNeeded();
  await shot('harness-access');

  await page.goto(`${origin}/settings/harnesses`, { waitUntil: 'networkidle' }).catch(() => {});
  await settle(2500);
  console.log('[admin] list rows (with the default):', await page.locator('[data-testid^="harness-row-"]').count());
  await shot('harness-list');

  // 5. The prompt box: pick, and edit without leaving the conversation.
  await openPicker();
  await shot('harness-picker');
  // Pick one: the menu stays open, and the button names the harness.
  await page.locator('[data-testid^="harness-option-"]:not([data-testid$="-default"]):not([data-testid$="-new"])').first().click();
  await settle(1200);
  console.log('[admin] after a pick the button reads:', (await tid('prompt-setup-button').innerText()).trim(),
    '· menu still open:', await tid('prompt-setup-panel').count() === 1);
  await shot('harness-picked');
  await page.locator('[data-testid^="harness-edit-"]').first().click();
  await tid('harness-quick-edit').waitFor();
  await settle(1500);
  console.log('[admin] quick edit, used by:', (await tid('harness-quick-used-by').innerText()).trim());
  await tid('harness-quick-add').click();
  await settle();
  await page.getByRole('option').filter({ hasText: /Limit row count/i }).first().click();
  await settle();
  await shot('harness-quick-edit');
  await tid('harness-quick-copy').click();
  await settle(2500);
  console.log('[admin] after "Save as copy" the chip reads:', (await tid('prompt-setup-button').innerText()).trim());
  await shot('harness-quick-copy-picked');
}

console.log(`[${who}] refused by the server: ${refused.length ? refused.join('; ') : 'nothing'}`);
console.log(problems.length ? `problems:\n  ${problems.join('\n  ')}` : `[${who}] no page errors`);
await browser.close();
