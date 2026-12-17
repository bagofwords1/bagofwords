// Live loop for the per-organization AI setting "Landlock" (landlock:
// default / yes / no). Drives the real AI settings page as an admin, checks the
// stored value over HTTP, and checks that a member cannot change it.
//
// Run from frontend/ against a booted + seeded stack (admin@example.com and
// member@example.com, see the loop doc):
//   node ../docs/feedback-loops/2026-12-17-org-code-sandbox-confinement.verify.mjs <outDir>
// Cloud sandbox with another pinned Playwright: BOW_CHROMIUM=/opt/pw-browsers/chromium
import { createRequire } from 'node:module';
const { chromium } = createRequire(`${process.cwd()}/package.json`)('playwright');

const [outDir = '.'] = process.argv.slice(2);
const origin = 'http://localhost:3000';
const api = 'http://localhost:8000';
const PASSWORD = process.env.BOW_PASSWORD || 'Password123!';
const results = [];
const check = (name, ok, extra = '') => { results.push({ name, ok }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${extra ? '  ' + extra : ''}`); };

const browser = await chromium.launch(process.env.BOW_CHROMIUM ? { executablePath: process.env.BOW_CHROMIUM } : {});

async function sessionToken(page) {
  for (const c of await page.context().cookies(origin)) {
    const v = decodeURIComponent(c.value).replace(/^Bearer\s+/, '');
    if (/^eyJ[\w-]+\.[\w-]+\.[\w-]+$/.test(v)) return v;
  }
  return null;
}

async function login(email, locale) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 }, deviceScaleFactor: 2 });
  if (locale) await ctx.addInitScript(l => localStorage.setItem('bow.locale', l), locale);
  const page = await ctx.newPage();
  await page.goto(`${origin}/users/sign-in`, { waitUntil: 'networkidle' }).catch(() => {});
  await page.waitForSelector('#email', { timeout: 120000 });
  await page.fill('#email', email);
  await page.fill('#password', PASSWORD);
  await Promise.all([page.waitForNavigation({ waitUntil: 'networkidle' }).catch(() => {}), page.click('button[type=submit]')]);
  await page.waitForTimeout(1500);
  if (page.url().includes('/onboarding')) { try { await page.getByText('Skip onboarding').click({ timeout: 4000 }); await page.waitForTimeout(1500) } catch {} }
  const token = await sessionToken(page);
  const me = await (await fetch(`${api}/api/users/whoami`, { headers: { Authorization: `Bearer ${token}` } })).json();
  return { page, token, org: me.organizations[0].id };
}

const h = (s) => ({ Authorization: `Bearer ${s.token}`, 'X-Organization-Id': s.org, 'Content-Type': 'application/json' });
const stored = async (s) => (await (await fetch(`${api}/api/organization/settings`, { headers: h(s) })).json()).config.landlock.value;
const put = (s, value) => fetch(`${api}/api/organization/settings`, {
  method: 'PUT', headers: h(s), body: JSON.stringify({ config: { landlock: { value } } }),
});

async function openRow(s) {
  await s.page.goto(`${origin}/settings/ai_settings`, { waitUntil: 'load', timeout: 180000 });
  const section = s.page.getByTestId('ai-section-sandbox');
  await section.waitFor({ timeout: 60000 });
  const header = section.locator('button[aria-expanded]').first();
  if ((await header.getAttribute('aria-expanded')) !== 'true') await header.click();
  const row = s.page.getByTestId('ai-setting-landlock');
  await row.waitFor({ timeout: 30000 });
  await s.page.waitForTimeout(800);
  return row;
}

const admin = await login('admin@example.com');
const member = await login('member@example.com');

check('admin resets to default', (await put(admin, 'default')).status === 200);
let row = await openRow(admin);
const select = admin.page.getByTestId('select-landlock');
check('row shows a Default/Yes/No dropdown on Default', (await select.inputValue()) === 'default');
await row.screenshot({ path: `${outDir}/after-default.png` });

await select.selectOption('no');
await admin.page.waitForTimeout(1500);
check('choosing No in the UI saves "no"', (await stored(admin)) === 'no');
await admin.page.reload({ waitUntil: 'load' });
row = await openRow(admin);
check('No persists across reload', (await admin.page.getByTestId('select-landlock').inputValue()) === 'no');
await row.screenshot({ path: `${outDir}/after-no.png` });

await admin.page.getByTestId('select-landlock').selectOption('yes');
await admin.page.waitForTimeout(1500);
check('choosing Yes in the UI saves "yes"', (await stored(admin)) === 'yes');

const mr = await put(member, 'no');
check('member PUT is refused with 403', mr.status === 403, `got ${mr.status}`);
check('value unchanged after member attempt', (await stored(admin)) === 'yes');
check('unknown value is refused with 400', (await put(admin, 'off')).status === 400);

const he = await login('admin@example.com', 'he');
row = await openRow(he);
check('Hebrew page renders RTL', (await he.page.evaluate(() => document.documentElement.dir)) === 'rtl');
await row.screenshot({ path: `${outDir}/after-he.png` });

await put(admin, 'default');
await browser.close();
const failed = results.filter(r => !r.ok).length;
console.log(`\n${results.length - failed}/${results.length} checks passed`);
process.exit(failed ? 1 : 0);
