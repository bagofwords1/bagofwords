// Drives the Secrets UI as real people and checks what each of them sees:
// personal secrets in the profile, organization secrets in Admin > Secrets
// (create, share with a person, share with everyone), and what a member the
// secret is shared with, and one it is not, find in their own profile.
//
//   cd frontend
//   node ../tools/agent/secrets_ui.mjs <out_dir> [--chat]
//
// Needs a running stack seeded with admin@example.com plus two members
// (tools/agent/seed_org.py --invite maya@example.com --invite yoav@example.com).
// --chat also asks the agent for something behind a login and fills in the
// request_secret card (needs an LLM: tools/agent/setup_haiku_llm.py).
// Screenshots go to <out_dir>; the secret values typed here are random and are
// checked not to come back in any API response or in the page.
// Env: BOW_PASSWORD, BOW_ORIGIN (default http://localhost:3000),
// PW_CHROMIUM (default /opt/pw-browsers/chromium; unset it in a DevBox).
import { createRequire } from 'node:module';
const { chromium } = createRequire(`${process.cwd()}/`)('playwright');
import { mkdirSync } from 'node:fs';
import { randomBytes } from 'node:crypto';

const [outDir, ...rest] = process.argv.slice(2);
if (!outDir) { console.error('usage: node secrets_ui.mjs <out_dir> [--chat]'); process.exit(2); }
const withChat = rest.includes('--chat');
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
const password = process.env.BOW_PASSWORD || 'Password123!';
mkdirSync(outDir, { recursive: true });

const tag = randomBytes(3).toString('hex').toUpperCase();
const value = () => `ui-${randomBytes(18).toString('base64url')}`;
const SECRETS = {
  personal: { name: `MY_PORTAL_PASSWORD_${tag}`, value: value() },
  replaced: { name: `MY_PORTAL_PASSWORD_${tag}`, value: value() },
  org: { name: `TEAM_API_KEY_${tag}`, value: value() },
  everyone: { name: `COMPANY_WIDE_KEY_${tag}`, value: value() },
  chat: { name: '', value: value() },
};
const VALUES = Object.values(SECRETS).map(s => s.value);

const launch = process.env.BOW_SANDBOX_DEVBOX === '1' ? {} : { executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' };
const browser = await chromium.launch(launch);
const problems = [];
const passed = [];
const check = (ok, what) => { (ok ? passed : problems).push(what); console.log(`${ok ? 'ok  ' : 'FAIL'} ${what}`); };

// Every API response any of the three people receives is checked for a value.
const leaked = new Set();
async function session(who) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
  const page = await context.newPage();
  page.on('pageerror', e => problems.push(`[${who}] pageerror: ${e.message}`));
  page.on('response', async (r) => {
    if (!r.url().includes('/api/')) return;
    let body = ''; try { body = await r.text(); } catch { return; }
    for (const v of VALUES) if (body.includes(v)) leaked.add(`${who}: ${r.request().method()} ${new URL(r.url()).pathname}`);
  });
  // Nuxt dev compiles a page on its first hit: allow for it.
  await page.goto(`${origin}/users/sign-in`, { waitUntil: 'commit', timeout: 180000 });
  await page.waitForSelector('#email', { timeout: 180000 });
  await page.fill('#email', `${who}@example.com`);
  await page.fill('#password', password);
  await Promise.all([page.waitForURL(u => !u.pathname.includes('sign-in'), { timeout: 60000 }), page.click('button[type=submit]')]);
  await page.waitForTimeout(2500);
  const tid = (id) => page.locator(`[data-testid="${id}"]`);
  const shot = (name, opts = {}) => page.screenshot({ path: `${outDir}/${name}.png`, ...opts });
  const openProfileSecrets = async () => {
    await page.goto(`${origin}/`, { waitUntil: 'commit' });
    await page.locator('[aria-haspopup="menu"]').last().waitFor({ timeout: 60000 });
    await page.waitForTimeout(1500);
    // The item lives in the user menu at the foot of the sidebar.
    await page.locator('[aria-haspopup="menu"]').last().click();
    await page.getByText('Account Settings', { exact: true }).first().click();
    await page.getByRole('button', { name: 'Secrets', exact: true }).click();
    await tid('secrets-panel').waitFor({ timeout: 15000 });
    await page.waitForTimeout(600);
  };
  const pageShows = async (v) => (await page.content()).includes(v);
  return { context, page, tid, shot, openProfileSecrets, pageShows, who };
}

// ── admin: a personal secret in the profile ────────────────────────────────
const admin = await session('admin');
await admin.openProfileSecrets();
await admin.shot('01-profile-secrets-start');
await admin.tid('secret-personal-add').click();
await admin.tid('secret-personal-name').fill(`my portal-password ${tag}`);
await admin.tid('secret-personal-value').fill(SECRETS.personal.value);
await admin.tid('secret-personal-description').fill('Password for portal.acme.test');
await admin.tid('secret-personal-description').click();
check(await admin.tid('secret-personal-name').inputValue() === SECRETS.personal.name,
  'the name field normalizes to what the agent writes (capitals and underscores)');
check(await admin.tid('secret-personal-value').getAttribute('type') === 'password', 'the value field is masked');
await admin.shot('02-profile-secret-form');
await admin.tid('secret-personal-save').click();
await admin.tid(`secret-personal-${SECRETS.personal.name}`).waitFor({ timeout: 15000 });
check(true, 'a member saves a personal secret from their profile');
check(!(await admin.pageShows(SECRETS.personal.value)), 'the saved value is nowhere in the page');
await admin.shot('03-profile-secret-saved');

// Replace its value.
await admin.tid(`secret-personal-replace-${SECRETS.personal.name}`).click();
await admin.tid(`secret-personal-replace-value-${SECRETS.personal.name}`).fill(SECRETS.replaced.value);
await admin.page.keyboard.press('Enter');
await admin.page.getByText('Value replaced').first().waitFor({ timeout: 10000 }).then(
  () => check(true, 'a personal secret\'s value can be replaced'),
  () => check(false, 'a personal secret\'s value can be replaced'));

// The same name twice is refused with a readable message.
await admin.tid('secret-personal-add').click();
await admin.tid('secret-personal-name').fill(SECRETS.personal.name);
await admin.tid('secret-personal-value').fill(value());
await admin.tid('secret-personal-save').click();
await admin.page.getByText('A secret with this name already exists').first().waitFor({ timeout: 10000 }).then(
  () => check(true, 'a duplicate name is refused with a translated error'),
  () => check(false, 'a duplicate name is refused with a translated error'));
await admin.shot('04-profile-duplicate-refused');

// ── admin: organization secrets ────────────────────────────────────────────
await admin.page.goto(`${origin}/settings/secrets`, { waitUntil: 'commit' });
await admin.page.locator('[data-testid="secret-list"], [data-testid="secret-empty"]').first().waitFor({ timeout: 30000 });
await admin.page.waitForTimeout(800);
await admin.shot('05-org-secrets-list-before');
check(await admin.page.locator('a[href="/settings/secrets"]').count() > 0, 'Admin navigation has a Secrets entry for an admin');

async function createOrgSecret(s, description, everyone) {
  await admin.page.goto(`${origin}/settings/secrets/new`, { waitUntil: 'commit' });
  await admin.tid('secret-editor').waitFor({ timeout: 30000 });
  await admin.tid('secret-name').fill(s.name);
  await admin.tid('secret-description').fill(description);
  await admin.tid('secret-value').fill(s.value);
  if (everyone) await admin.tid('secret-org-wide').click();
  await admin.page.waitForTimeout(300);
  if (!everyone) await admin.shot('06-org-secret-new');
  await admin.tid('secret-save').click();
  await admin.page.waitForURL(u => /\/settings\/secrets\/[0-9a-f-]{36}$/.test(u.pathname), { timeout: 20000 });
  await admin.tid('secret-access').waitFor({ timeout: 15000 });
  await admin.page.waitForTimeout(600);
}

await createOrgSecret(SECRETS.org, 'Reporting key for api.acme.test, sent as a Bearer token', false);
check(await admin.tid('secret-value-set').count() === 1, 'after saving, the value shows as set with no way to read it');
check(!(await admin.pageShows(SECRETS.org.value)), 'the organization secret\'s value is nowhere in the page');
await admin.shot('07-org-secret-created');

// Share it with Maya only.
await admin.tid('secret-access-add').click();
await admin.page.getByRole('option', { name: /maya/i }).first().click();
await admin.tid('secret-access-add-button').click();
await admin.page.locator('[data-testid^="secret-grant-"]').filter({ hasText: /maya/i }).waitFor({ timeout: 10000 }).then(
  () => check(true, 'an organization secret is shared with one person'),
  () => check(false, 'an organization secret is shared with one person'));
await admin.page.waitForTimeout(500);
await admin.shot('08-org-secret-shared-with-maya', { fullPage: true });

await createOrgSecret(SECRETS.everyone, 'Company-wide key for status.acme.test', true);
await admin.shot('09-org-secret-everyone');

await admin.page.goto(`${origin}/settings/secrets`, { waitUntil: 'commit' });
await admin.tid('secret-list').waitFor({ timeout: 30000 });
await admin.page.waitForTimeout(600);
const sharedOrg = await admin.tid(`secret-shared-${SECRETS.org.name}`).innerText();
const sharedAll = await admin.tid(`secret-shared-${SECRETS.everyone.name}`).innerText();
check(/maya/i.test(sharedOrg), `the list shows who a secret is shared with ("${sharedOrg}")`);
check(sharedAll.trim() === 'Everyone', `the list shows an organization-wide secret as Everyone ("${sharedAll}")`);
await admin.shot('10-org-secrets-list');

// A personal secret named like an organization one is used instead of it.
const overlap = { name: SECRETS.everyone.name, value: value() };
VALUES.push(overlap.value);
await admin.openProfileSecrets();
await admin.tid('secret-personal-add').click();
await admin.tid('secret-personal-name').fill(overlap.name);
await admin.tid('secret-personal-value').fill(overlap.value);
await admin.tid('secret-personal-save').click();
await admin.tid(`secret-personal-${overlap.name}`).waitFor({ timeout: 15000 });
await admin.page.waitForTimeout(800);
const own = await admin.tid(`secret-personal-${overlap.name}`).innerText();
const theirs = await admin.tid(`secret-shared-${overlap.name}`).innerText();
check(/instead of the organization/i.test(own), 'a personal secret with an organization secret\'s name says it is used instead');
check(/Not used/i.test(theirs), 'the organization secret it shadows says it is not used');
await admin.shot('11-profile-own-and-organization');

// ── Maya: the secret shared with her, and the organization-wide one ───────
const maya = await session('maya');
await maya.openProfileSecrets();
check(await maya.tid(`secret-shared-${SECRETS.org.name}`).count() === 1, 'Maya sees the secret shared with her');
check(await maya.tid(`secret-shared-${SECRETS.everyone.name}`).count() === 1, 'Maya sees the organization-wide secret');
check(await maya.tid(`secret-personal-${SECRETS.personal.name}`).count() === 0, 'Maya does not see the admin\'s personal secret');
check(await maya.page.locator(`[data-testid^="secret-personal-replace-${SECRETS.org.name}"]`).count() === 0,
  'a shared secret has no replace or delete control for the person it is shared with');
await maya.shot('12-maya-profile-secrets');
await maya.page.goto(`${origin}/settings/secrets`, { waitUntil: 'commit' });
await maya.page.waitForTimeout(3000);
check(await maya.tid('secret-list').count() === 0 && await maya.tid('secret-new').count() === 0,
  'a member without create_secrets cannot open the organization Secrets page');
await maya.shot('13-maya-settings-secrets-refused');

// ── Yoav: only the organization-wide one ───────────────────────────────────
const yoav = await session('yoav');
await yoav.openProfileSecrets();
check(await yoav.tid(`secret-shared-${SECRETS.everyone.name}`).count() === 1, 'Yoav sees the organization-wide secret');
check(await yoav.tid(`secret-shared-${SECRETS.org.name}`).count() === 0, 'Yoav does not see the secret shared with Maya only');
await yoav.shot('14-yoav-profile-secrets');

// ── the request_secret card in a conversation (real LLM) ───────────────────
if (withChat) {
  const p = maya.page;
  // Something the agent can really do (web fetch is on), so asking makes sense.
  SECRETS.chat.name = `ACME_VAULT_PASSWORD_${tag}`;
  await p.goto(`${origin}/`, { waitUntil: 'commit' });
  const box = p.locator('[contenteditable="true"]').first();
  await box.waitFor({ timeout: 30000 });
  await box.click();
  await p.keyboard.type(
    `Call https://httpbin.org/bearer with my Acme vault token as a Bearer token and tell me if it authenticates. ` +
    `The token is not saved yet: ask me for it as a secret named ${SECRETS.chat.name}.`, { delay: 5 });
  await p.waitForTimeout(500);
  await maya.shot('15-chat-prompt');
  await p.keyboard.press('Enter');
  await p.waitForURL(u => u.pathname.startsWith('/reports/'), { timeout: 60000 }).catch(() => {});
  const card = maya.tid('request-secret-input');
  await card.waitFor({ timeout: 180000 }).then(
    () => check(true, 'the agent shows a request card with a masked input'),
    () => check(false, 'the agent shows a request card with a masked input'));
  if (await card.count()) {
    check(await card.getAttribute('type') === 'password', 'the card\'s input is masked');
    const shown = (await maya.tid('request-secret-name').innerText()).trim();
    check(shown === SECRETS.chat.name, `the card names the secret the agent asked for ("${shown}")`);
    await p.waitForTimeout(1500);
    await maya.shot('16-chat-request-card');
    await card.fill(SECRETS.chat.value);
    await maya.shot('17-chat-request-card-filled');
    await maya.tid('request-secret-save').click();
    await maya.tid('request-secret-saved').waitFor({ timeout: 15000 }).then(
      () => check(true, 'saving from the card stores the secret and shows Saved'),
      () => check(false, 'saving from the card stores the secret and shows Saved'));
    check(!(await maya.pageShows(SECRETS.chat.value)), 'the typed value is gone from the page after saving');
    await maya.shot('18-chat-request-card-saved');
    await p.reload({ waitUntil: 'commit' });
    await maya.tid('request-secret-saved').waitFor({ timeout: 30000 }).then(
      () => check(true, 'after a reload the card still shows Saved'),
      () => check(false, 'after a reload the card still shows Saved'));
    await maya.openProfileSecrets();
    check(await maya.tid(`secret-personal-${SECRETS.chat.name}`).count() === 1, 'the secret saved from the card is in Maya\'s profile');
    await maya.shot('19-maya-profile-after-card');
  }
}

check(leaked.size === 0, `no API response carried a secret value${leaked.size ? ': ' + [...leaked].join('; ') : ''}`);
console.log(`\n${passed.length} passed, ${problems.length} failed. Screenshots: ${outDir}`);
if (problems.length) console.log(problems.map(p => ' - ' + p).join('\n'));
await browser.close();
process.exit(problems.length ? 1 : 0);
