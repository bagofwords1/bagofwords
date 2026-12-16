// Drive per-user sign-in as a real person, through the UI with a real LLM.
//
//   cd frontend && node ../tools/agent/per_user_catalog_ui.mjs <outDir> <scenario>
//
// Setup: tools/agent/per_user_catalog_setup.py (a per-user Jira agent and a
// per-user SharePoint Lists agent on the mock servers) and two members.
//
// Each scenario signs in as one app user and asks one agent a question:
//   - a member who has not signed in to the source gets the in-chat sign-in
//     card, connects with their OWN identity, and asks again;
//   - the answer must come from that identity's data (checked by `expect`
//     and `forbid` patterns on the final reply).
//
// Env: BOW_ORIGIN (default http://localhost:3000). Scenarios are JSON in
// SCENARIO (see per_user_catalog_run.sh for the ones the loop uses).
import { mkdirSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
let chromium;
try { ({ chromium } = require(require.resolve('@playwright/test', { paths: [process.cwd()] }))); }
catch { ({ chromium } = require('playwright')); }

const OUT = process.argv[2];
const S = JSON.parse(process.env.SCENARIO);
const BASE = process.env.BOW_ORIGIN || 'http://localhost:3000';
mkdirSync(OUT, { recursive: true });

const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' });
const ctx = await browser.newContext({
  viewport: { width: 1280, height: 900 },
  deviceScaleFactor: 2,
  recordVideo: { dir: `${OUT}/video`, size: { width: 1280, height: 900 } },
});
const page = await ctx.newPage();
page.setDefaultTimeout(30000);
const log = [];
const note = (m) => { console.log(m); log.push(`${new Date().toISOString()} ${m}`); };
const shot = async (name) => { await page.waitForTimeout(600); await page.screenshot({ path: `${OUT}/${name}` }); note(`captured ${name}`); };
const finish = async (code, why) => {
  if (why) note(why);
  writeFileSync(`${OUT}/log.txt`, log.join('\n') + '\n');
  await ctx.close(); await browser.close(); process.exit(code);
};
const fail = async (why) => { await page.screenshot({ path: `${OUT}/FAIL.png`, fullPage: true }); await finish(1, `FAIL: ${why}`); };

async function waitFor(predicate, timeoutMs) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    if (await predicate()) return true;
    await page.waitForTimeout(2000);
  }
  return false;
}

// The run is over when the composer no longer offers Stop.
const idle = async () => (await page.locator('button[aria-label*="Stop" i], [data-testid=stop-button]').count()) === 0;

// Sign in to the app.
await page.goto(`${BASE}/users/sign-in`, { waitUntil: 'networkidle' }).catch(() => {});
await page.fill('#email', S.email);
await page.fill('#password', S.password || 'Password123!');
await Promise.all([page.waitForNavigation({ waitUntil: 'networkidle' }).catch(() => {}), page.click('button[type=submit]')]);
await page.waitForTimeout(2000);
await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded' }).catch(() => {});
await page.waitForTimeout(4000);
note(`signed in to the app as ${S.email}`);

// Sign in to each per-user source from the home page's sign-in strip (the
// chips under the composer), with this person's OWN identity there.
async function fillCredentials(sig) {
  await page.locator('input[type=password]').first().waitFor({ timeout: 15000 }).catch(() => fail('credentials modal did not open'));
  await page.waitForTimeout(800);
  if (sig.authModeLabel) {
    const dialog = page.locator('[role=dialog]').last();
    const want = new RegExp(sig.authModeLabel, 'i');
    const native = dialog.locator('select:visible').first();
    if (await native.count()) {
      const opts = await native.locator('option').allTextContents();
      const match = opts.find((o) => want.test(o));
      if (!match) await fail(`no "${sig.authModeLabel}" sign-in method; options: ${opts.join(' | ')}`);
      await native.selectOption({ label: match });
    } else {
      // A custom dropdown: open it, then pick the option by its text.
      const trigger = dialog.locator('button[aria-haspopup], [role=combobox], button:has-text("(")').first();
      if (!(await trigger.count())) await fail('no sign-in method picker');
      if (!want.test(await trigger.innerText())) {
        await trigger.click();
        const option = page.getByRole('option', { name: want }).first();
        if (!(await option.count())) {
          const opts = await page.getByRole('option').allTextContents();
          await fail(`no "${sig.authModeLabel}" sign-in method; options: ${opts.join(' | ')}`);
        }
        await option.click();
      }
    }
    await page.waitForTimeout(600);
  }
  for (const [label, value] of sig.credentials) {
    // The form's labels are not all tied to their inputs: take the first
    // input after the label with this text.
    const dialog = page.locator('[role=dialog]').last();
    let field = dialog.locator('label').filter({ hasText: new RegExp(label, 'i') }).first().locator('xpath=following::input[1]');
    if (!(await field.count())) {
      const labels = await dialog.locator('label').allTextContents();
      await fail(`no "${label}" field in the sign-in form; labels: ${labels.join(' | ')}`);
    }
    await field.fill(value);
  }
}

async function saveCredentials(tag) {
  const saved = page.waitForResponse((r) => /my-credentials$/.test(r.url()) && r.request().method() === 'POST', { timeout: 30000 });
  await page.getByRole('button', { name: /^Save$/ }).click();
  const resp = await saved.catch(() => null);
  if (!resp) await fail(`${tag}: saving the sign-in did not reach the server`);
  const body = await resp.json().catch(() => ({}));
  note(`${tag}: POST ${new URL(resp.url()).pathname} -> ${resp.status()} indexing_started=${body.indexing_started} identity=${body.identity ?? '-'}`);
  if (resp.status() !== 200) await fail(`${tag}: sign-in refused: ${JSON.stringify(body)}`);
  return body;
}

for (const [i, sig] of (S.signin || []).entries()) {
  const chip = page.locator(`[data-testid="connector-strip-signin-conn:${sig.connectionId}"]`);
  if (!(await waitFor(async () => (await chip.count()) > 0, 20000))) await fail(`no sign-in chip for ${sig.tag}`);
  await shot(`0${i + 1}a-signin-strip-${sig.tag}.png`);
  await chip.first().click();
  await fillCredentials(sig);
  await shot(`0${i + 1}b-credentials-${sig.tag}.png`);
  const body = await saveCredentials(sig.tag);
  if (S.expectIndexingStarted !== false && body.indexing_started !== true) await fail(`${sig.tag}: the save did not start the member's catalog sync`);
  await page.waitForTimeout(1500);
  await shot(`0${i + 1}c-signed-in-${sig.tag}.png`);
}

const box = page.locator('[contenteditable=true]').first();
await box.click();
await page.keyboard.type(S.question, { delay: 8 });
await page.waitForTimeout(500);
await shot('10-question.png');
await page.keyboard.press('Enter');
if (!(await page.waitForURL(/\/reports\//, { timeout: 30000 }).then(() => true).catch(() => false))) await fail('the question could not be sent');
note(`asked: ${S.question}`);
await page.waitForTimeout(4000);

// Wait for the final answer of the (re-)run.
if (!(await waitFor(async () => (await idle()) && (await page.locator('.markdown-wrapper').count()) > 0, 300000))) await fail('the run did not finish');
await page.waitForTimeout(4000);
const answer = await page.locator('.markdown-wrapper').last().innerText();
await page.screenshot({ path: `${OUT}/11-answer.png`, fullPage: true });
note('captured 11-answer.png');
writeFileSync(`${OUT}/answer.txt`, answer);
note(`answer: ${answer.replace(/\s+/g, ' ').slice(0, 600)}`);

const missing = (S.expect || []).filter((p) => !new RegExp(p, 'i').test(answer));
const leaked = (S.forbid || []).filter((p) => new RegExp(p, 'i').test(answer));
if (missing.length || leaked.length) await fail(`answer check: missing ${JSON.stringify(missing)} leaked ${JSON.stringify(leaked)}`);
await finish(0, 'PASS');
