// Screenshots of the Harness UI: the list, the editor, sharing, and the
// harness picker in the prompt box. Drives the real UI as the signed-in user.
//
//   cd frontend
//   node ../tools/agent/harness_ui.mjs <out_dir> [--member] [--dark]
//
// Default (admin): creates two harnesses through the editor and captures each
// step. --member: signs in as a plain member and captures what they see (no
// Harnesses entry in the menu; the picker in the prompt box).
// Env: BOW_EMAIL, BOW_PASSWORD, BOW_ORIGIN (default http://localhost:3000),
// PW_CHROMIUM (default /opt/pw-browsers/chromium; unset it in a DevBox).
import { createRequire } from 'node:module';
const { chromium } = createRequire(`${process.cwd()}/`)('playwright');
import { mkdirSync } from 'node:fs';

const [outDir, ...rest] = process.argv.slice(2);
if (!outDir) { console.error('usage: node harness_ui.mjs <out_dir> [--member] [--dark]'); process.exit(2); }
const member = rest.includes('--member');
const dark = rest.includes('--dark');
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
const email = process.env.BOW_EMAIL || (member ? 'member@example.com' : 'admin@example.com');
const password = process.env.BOW_PASSWORD || 'Password123!';
mkdirSync(outDir, { recursive: true });

const launch = process.env.BOW_SANDBOX_DEVBOX === '1' ? {} : { executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' };
const browser = await chromium.launch(launch);
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2, colorScheme: dark ? 'dark' : 'light' });
const page = await context.newPage();
const problems = [];
page.on('pageerror', e => problems.push(`pageerror: ${e.message}`));
page.on('response', r => { if (r.url().includes('/api/harnesses') && r.status() >= 400) problems.push(`${r.status()} ${r.request().method()} ${r.url()}`); });
const suffix = `${member ? '-member' : ''}${dark ? '-dark' : ''}`;
const shot = (name, opts = {}) => page.screenshot({ path: `${outDir}/${name}${suffix}.png`, ...opts });
const tid = (id) => page.locator(`[data-testid="${id}"]`);
const settle = (ms = 700) => page.waitForTimeout(ms);

await page.goto(`${origin}/users/sign-in`, { waitUntil: 'networkidle' }).catch(() => {});
await page.fill('#email', email);
await page.fill('#password', password);
await Promise.all([page.waitForNavigation({ waitUntil: 'networkidle' }).catch(() => {}), page.click('button[type=submit]')]);
await settle(2500);

async function openPicker(name) {
  await page.goto(`${origin}/`, { waitUntil: 'networkidle' }).catch(() => {});
  await settle(3000);
  const button = tid('harness-picker-button');
  console.log('picker shown:', await button.count(), 'label:', (await button.first().innerText().catch(() => '')).trim());
  if (await button.count()) {
    await button.first().click();
    await settle();
    console.log('picker options:', (await tid('harness-picker-panel').innerText()).replace(/\n+/g, ' | '));
  }
  await shot(name);
  await page.keyboard.press('Escape');
}

if (member) {
  console.log('Harnesses in the menu:', await page.locator('a[href="/harnesses"]').count());
  await openPicker('harness-picker');
  await page.goto(`${origin}/harnesses`, { waitUntil: 'networkidle' }).catch(() => {});
  await settle(2000);
  console.log('member opening /harnesses lands on:', new URL(page.url()).pathname);
} else {
  console.log('Harnesses in the menu:', await page.locator('a[href="/harnesses"]').count());
  await page.goto(`${origin}/harnesses`, { waitUntil: 'networkidle' }).catch(() => {});
  await settle(2500);
  await shot('harness-list-empty');

  // 1. A global harness anyone can pick.
  await tid('harness-new').click();
  await tid('harness-name').waitFor();
  await settle(1500);
  await tid('harness-name').fill('Fast answers');
  await tid('harness-description').fill('Short runs with no sub-agents');
  await tid('harness-public').click();
  await tid('harness-group-toggle-loop').click();
  await tid('harness-change-agent_max_steps').click();
  await page.locator('[data-testid="harness-setting-agent_max_steps"] input').fill('6');
  await tid('harness-group-toggle-sub_agents').click();
  await tid('harness-change-enable_sub_agents').click();
  await tid('harness-group-toggle-limits').click();
  await tid('harness-change-prompt_rate_limit_per_minute').click();
  await page.locator('[data-testid="harness-setting-prompt_rate_limit_per_minute"] input').fill('3');
  await settle();
  await page.evaluate(() => window.scrollTo(0, 0));
  await shot('harness-editor-new', { fullPage: true });
  await tid('harness-save').click();
  await page.waitForURL(/\/harnesses\/[0-9a-f-]{36}$/, { timeout: 15000 });
  await settle(2500);
  await shot('harness-editor-saved', { fullPage: true });

  // Share it with the member.
  const add = tid('harness-access-add');
  if (await add.count()) {
    await add.click();
    await settle();
    const option = page.getByRole('option').filter({ hasText: /member/i }).first();
    if (await option.count()) {
      await option.click();
      await tid('harness-access-add-button').click();
      await settle(1500);
    } else { await page.keyboard.press('Escape'); console.log('no member to share with'); }
    await tid('harness-access').scrollIntoViewIfNeeded();
    await shot('harness-access');
  }

  // 2. A harness for specific agents.
  await page.goto(`${origin}/harnesses/new`, { waitUntil: 'networkidle' }).catch(() => {});
  await tid('harness-name').waitFor();
  await settle(1500);
  await tid('harness-name').fill('Sales guardrails');
  await tid('harness-description').fill('Tighter limits for the Sales agent');
  await tid('harness-scope-agents').click();
  await tid('harness-agents').click();
  await settle();
  await page.getByRole('option').filter({ hasText: /^Sales$/ }).first().click();
  await page.keyboard.press('Escape');
  await tid('harness-group-toggle-safety').click();
  await tid('harness-change-enable_web_fetch').click();
  await tid('harness-change-limit_row_count').click();
  await settle();
  await shot('harness-editor-agents');
  await tid('harness-save').click();
  await page.waitForURL(/\/harnesses\/[0-9a-f-]{36}$/, { timeout: 15000 });
  await settle(1500);

  await page.goto(`${origin}/harnesses`, { waitUntil: 'networkidle' }).catch(() => {});
  await settle(2500);
  console.log('rows in the list:', await page.locator('[data-testid^="harness-row-"]').count());
  await shot('harness-list');
  await openPicker('harness-picker');
}

console.log(problems.length ? `problems:\n  ${problems.join('\n  ')}` : 'no page errors, no failed harness requests');
await browser.close();
