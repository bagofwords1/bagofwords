// Live loop for the per-organization AI setting "Code sandbox confinement"
// (code_sandbox_confinement). Drives the real AI settings page as an admin,
// checks GET /api/organization/code_sandbox after each choice, and checks that
// a member cannot change it.
//
// Run from frontend/ against a stack whose backend was started on a simulated
// kernel without Landlock (see the loop doc), seeded with admin@example.com
// and member@example.com:
//   node ../docs/feedback-loops/2026-12-17-org-code-sandbox-confinement.verify.mjs <outDir>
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
const status = async (s) => (await fetch(`${api}/api/organization/code_sandbox`, { headers: h(s) })).json();
const put = (s, value) => fetch(`${api}/api/organization/settings`, {
  method: 'PUT', headers: h(s), body: JSON.stringify({ config: { code_sandbox_confinement: { value } } }),
});

async function openSandboxSection(s) {
  await s.page.goto(`${origin}/settings/ai_settings`, { waitUntil: 'load', timeout: 180000 });
  const section = s.page.getByTestId('ai-section-sandbox');
  await section.waitFor({ timeout: 60000 });
  const header = section.locator('button[aria-expanded]').first();
  if ((await header.getAttribute('aria-expanded')) !== 'true') await header.click();
  await s.page.getByTestId('ai-setting-code_sandbox_confinement').waitFor({ timeout: 30000 });
  await s.page.waitForTimeout(800);
  return section;
}

const admin = await login('admin@example.com');
const member = await login('member@example.com');

// Start from the default.
check('admin resets to host', (await put(admin, 'host')).status === 200);
let st = await status(admin);
check('host kernel has no Landlock (simulated)', st.landlock_abi === 0 && st.available === false, JSON.stringify(st));
check('default choice follows the host rule: required, cannot run', st.choice === 'host' && st.effective_required === true && st.can_run === false);

let section = await openSandboxSection(admin);
check('UI shows the host cannot confine', await admin.page.getByTestId('code-sandbox-host-status').isVisible());
check('UI says code cannot run', await admin.page.getByTestId('code-sandbox-cannot-run').isVisible());
check('Server default radio is selected', (await admin.page.getByTestId('code-sandbox-host').getAttribute('aria-checked')) === 'true');
await section.screenshot({ path: `${outDir}/after-host.png` });

// The admin picks "When available" in the UI.
await admin.page.getByTestId('code-sandbox-best_effort').click();
await admin.page.getByTestId('code-sandbox-unconfined').waitFor({ timeout: 15000 });
check('UI selects When available', (await admin.page.getByTestId('code-sandbox-best_effort').getAttribute('aria-checked')) === 'true');
st = await status(admin);
check('API: best_effort → not required, can run', st.choice === 'best_effort' && st.effective_required === false && st.can_run === true, JSON.stringify(st));
await admin.page.reload({ waitUntil: 'load' });
section = await openSandboxSection(admin);
check('choice persists across reload', (await admin.page.getByTestId('code-sandbox-best_effort').getAttribute('aria-checked')) === 'true');
await section.screenshot({ path: `${outDir}/after-best-effort.png` });

// "Required" from the UI.
await admin.page.getByTestId('code-sandbox-required').click();
await admin.page.getByTestId('code-sandbox-cannot-run').waitFor({ timeout: 15000 });
st = await status(admin);
check('API: required → required, cannot run', st.choice === 'required' && st.effective_required === true && st.can_run === false);

// A member can read the status but cannot change the choice.
const mr = await put(member, 'best_effort');
check('member PUT is refused with 403', mr.status === 403, `got ${mr.status}`);
st = await status(member);
check('member reads the status; choice unchanged', st.choice === 'required');

// Bad values are refused.
check('unknown value is refused with 400', (await put(admin, 'off')).status === 400);

// Hebrew (RTL) rendering of the control.
await put(admin, 'best_effort');
const he = await login('admin@example.com', 'he');
section = await openSandboxSection(he);
check('Hebrew page renders RTL', (await he.page.evaluate(() => document.documentElement.dir)) === 'rtl');
await section.screenshot({ path: `${outDir}/after-best-effort-he.png` });

// Leave the org on the default.
await put(admin, 'host');
await browser.close();
const failed = results.filter(r => !r.ok).length;
console.log(`\n${results.length - failed}/${results.length} checks passed`);
process.exit(failed ? 1 : 0);
