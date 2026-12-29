// Drive "private connections in Monitoring" through the real UI, as four
// people, and capture a screenshot at each stage.
//
//   cd frontend && node ../tools/agent/private_content_ui.mjs <stage> <outDir>
//
// Setup: tools/agent/private_content_setup.py (see
// the "Feedback loops" folder in Linear, private connectors in Monitoring). Stages:
//
//   member    dana connects her own mailbox (the sign-in dialog states what
//             Monitoring will show), asks about her mail on "My mail", then
//             asks the shared "Support inbox" a question
//   admin     the full admin opens Monitoring: dana's mail run is a row with
//             its content withheld, the support run reads as before; the
//             report itself does not open; the connection's Monitoring level
//   manager   mia (manages both agents) sees the same withheld row
//   settings  sam (custom role: manage_settings only) sees it too and cannot
//             turn the reveal setting on
//   reveal    the full admin turns the org setting on, reveals the run, and
//             the audit log shows both entries
//   connection  the full admin opens the connection's settings: the Monitoring level
//   owner     dana reads her own run in full (she is given manage on the agent)
//
// Env: BOW_ORIGIN (default http://localhost:3000), BOW_PASSWORD (all four
// accounts share the seed password), EWS_USER / EWS_PASSWORD (dana's lab
// mailbox login on tools/agent/mock_exchange_server.py), PW_CHROMIUM.
import { mkdirSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
let chromium;
try { ({ chromium } = require(require.resolve('@playwright/test', { paths: [process.cwd()] }))); }
catch { ({ chromium } = require('playwright')); }

const STAGE = process.argv[2] || 'member';
const OUT = process.argv[3] || '../media/private-connection-monitoring';
const BASE = process.env.BOW_ORIGIN || 'http://localhost:3000';
const PASSWORD = process.env.BOW_PASSWORD || 'Password123!';
const EWS_USER = process.env.EWS_USER || 'CORP\\dana';
const EWS_PASSWORD = process.env.EWS_PASSWORD || '';
const LOCALE = process.env.BOW_LOCALE || '';
const WHO = { member: 'dana', owner: 'dana', admin: 'admin', reveal: 'admin', connection: 'admin', manager: 'mia', settings: 'sam' }[STAGE];
if (!WHO) { console.error(`unknown stage ${STAGE}`); process.exit(2); }
mkdirSync(OUT, { recursive: true });

// Names the personal agent: in Auto the shared team mailbox is in reach too.
const MAIL_QUESTION = 'Use the My mail agent (my own personal mailbox, not the support team mailbox): which unread emails do I have? List sender and subject.';
const SUPPORT_QUESTION = 'Which unread support emails are there in the team mailbox? List sender and subject.';

const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2 });
if (LOCALE) await ctx.addInitScript(l => localStorage.setItem('bow.locale', l), LOCALE);
const page = await ctx.newPage();
page.setDefaultTimeout(30000);
const api = [];
page.on('response', r => { if (r.url().includes('/api/')) api.push(`${r.status()} ${r.request().method()} ${r.url().replace(BASE, '')}`); });
const shot = async (name, opts = {}) => { await page.waitForTimeout(700); await page.screenshot({ path: `${OUT}/${name}`, ...opts }); console.log('captured', name); };
const done = async (code = 0) => { writeFileSync(`${OUT}/${STAGE}-api.log`, api.join('\n')); await ctx.close(); await browser.close(); process.exit(code); };
const fail = async (why) => { await page.screenshot({ path: `${OUT}/FAIL-${STAGE}.png`, fullPage: true }); console.error('FAIL:', why); await done(1); };
const waitFor = async (predicate, timeoutMs = 240000, step = 2500) => {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) { if (await predicate()) return true; await page.waitForTimeout(step); }
  return false;
};
const bodyText = () => page.locator('body').innerText();

// --- sign in -----------------------------------------------------------------
// A dev server compiles each page on first hit: allow for it.
page.setDefaultNavigationTimeout(240000);
await page.goto(`${BASE}/users/sign-in`, { waitUntil: 'domcontentloaded' });
await page.locator('#email').waitFor({ timeout: 120000 });
await page.fill('#email', `${WHO}@example.com`);
await page.fill('#password', PASSWORD);
await page.click('button[type=submit]');
await page.waitForURL(u => !String(u).includes('/users/sign-in'), { timeout: 60000 }).catch(() => fail('sign-in did not complete'));
await page.waitForTimeout(2500);

const turnFinished = async () => (await page.locator('[data-testid="stop-button"]').count()) === 0
  && (await page.locator('.markdown-wrapper').count()) > 0;

async function ask(question, agentName) {
  await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded' });
  const box = page.locator('[contenteditable=true]').first();
  await box.waitFor({ timeout: 120000 });
  await page.waitForTimeout(2500);
  if (agentName) {
    // Pin one agent so the run is attributed to it alone (Auto may pick another).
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
  await page.keyboard.type(question, { delay: 5 });
  return box;
}

if (STAGE === 'member') {
  // An agent that still needs dana's sign-in is not in the selector: ask in Auto.
  await ask(MAIL_QUESTION);
  await shot('01-member-question.png');
  await page.keyboard.press('Enter');
  await page.waitForURL(/\/sessions\//, { timeout: 60000 }).catch(() => fail('the question did not start a report'));

  // The mailbox needs dana's own sign-in: the reply offers Connect.
  const card = page.locator('[data-testid=request-agent-signin]');
  const connect = card.locator('[data-testid=signin-connect]');
  if (!(await waitFor(async () => (await connect.count()) > 0))) await fail('no Connect card in the reply');
  await card.scrollIntoViewIfNeeded();
  await shot('02-member-connect-card.png');
  await connect.first().click();
  const note = page.locator('[data-testid=connection-privacy-note]');
  await note.waitFor({ timeout: 20000 }).catch(() => fail('the sign-in dialog shows no privacy note'));
  console.log('privacy note:', await note.getAttribute('data-level'), '|', (await note.innerText()).trim());
  await page.locator('input[type=password]').first().waitFor({ timeout: 15000 });
  await page.locator('input[type=text]:visible').last().fill(EWS_USER);
  await page.locator('input[type=password]').first().fill(EWS_PASSWORD);
  await shot('03-member-signin-privacy-note.png');
  await page.getByRole('button', { name: /^Save$/ }).click();
  const connected = card.locator('[data-testid=signin-connected]');
  if (!(await waitFor(async () => (await connected.count()) > 0, 60000))) await fail('the card did not flip to Connected');
  await card.locator('[data-testid=signin-ask-again]').click();
  if (!(await waitFor(async () => /Q3 revenue|Apollo/i.test(await bodyText()) && await turnFinished(), 300000)))
    await fail('the mailbox question was not answered from the mailbox');
  await page.waitForTimeout(4000);
  await shot('04-member-mail-answer.png');
  console.log('mail report:', page.url().split('/sessions/')[1]);

  await ask(SUPPORT_QUESTION, 'Support inbox');
  await page.keyboard.press('Enter');
  await page.waitForURL(/\/sessions\//, { timeout: 60000 }).catch(() => fail('the support question did not start a report'));
  if (!(await waitFor(async () => /password reset|log in/i.test(await bodyText()) && await turnFinished(), 300000)))
    await fail('the support question was not answered from the team mailbox');
  await page.waitForTimeout(4000);
  await shot('05-member-support-answer.png');
  console.log('support report:', page.url().split('/sessions/')[1]);
  console.log('PASS member');
  await done();
}

// --- Monitoring, as someone other than the person who ran it ----------------------
async function openDiagnosis() {
  await page.goto(`${BASE}/monitoring/diagnosis`, { waitUntil: 'domcontentloaded' });
  if (!(await waitFor(async () => (await page.locator('[data-testid=run-private-content]').count()) > 0
      || (await page.locator('tbody tr').count()) > 0, 120000))) await fail('Monitoring shows no runs');
  await page.waitForTimeout(2500);
}

async function openPrivateTrace() {
  const row = page.locator('tbody tr', { has: page.locator('[data-testid=run-private-content]') }).first();
  if (!(await row.count())) await fail('no private row in Monitoring');
  await row.locator('[data-testid=expand-row]').click();
  await page.locator('[data-testid=call-private-content]').first().waitFor({ timeout: 30000 }).catch(() => fail('tool calls of the private run are not marked private'));
  await shot(`${PREFIX}-monitoring-private-row.png`);
  await row.locator('td').nth(1).click();
  await page.locator('[data-testid=trace-private-banner]').waitFor({ timeout: 60000 }).catch(() => fail('the trace shows no private banner'));
  await page.locator('[data-testid=trace-private-turn]').first().waitFor({ timeout: 30000 }).catch(() => fail('the conversation shows no private turn'));
  await page.waitForTimeout(2500);
}

const PREFIX = { admin: '10-admin', manager: '20-manager', settings: '30-settings', reveal: '40-reveal', owner: '50-owner', connection: '15-connection' }[STAGE];
const SECRETS = [/Q3 revenue/i, /Apollo launch/i, /Lunch on Thursday/i, /which unread emails do I have/i, /Maya Rosen/i];
const assertNoSecrets = async (where) => {
  const text = await bodyText();
  const hit = SECRETS.find(s => s.test(text));
  if (hit) await fail(`${where}: mailbox content is on screen (${hit})`);
  console.log(`${where}: no mailbox content on screen`);
};

if (STAGE === 'admin' || STAGE === 'manager' || STAGE === 'settings') {
  await openDiagnosis();
  await assertNoSecrets('runs table');
  if (!/unread support emails/i.test(await bodyText())) await fail('the support run should read as before');
  await openPrivateTrace();
  await assertNoSecrets('trace of the private run');
  if (await page.locator('[data-testid=trace-reveal-button]').count()) await fail('reveal is offered while the setting is off');
  await shot(`${PREFIX}-trace-content-hidden.png`);
  // A search for what the mailbox said finds nothing.
  await page.keyboard.press('Escape');
  await page.goto(`${BASE}/monitoring/diagnosis?q=${encodeURIComponent('tool.output:revenue')}`, { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(6000);
  if (await page.locator('[data-testid=run-private-content]').count()) await fail('a content search matched the private run');
  await shot(`${PREFIX}-search-finds-nothing.png`);

  if (STAGE === 'admin') {
    // Outside Monitoring: the report page does not open for the admin either.
    const reportId = process.env.MAIL_REPORT_ID;
    if (reportId) {
      const status = await page.evaluate(async (id) => {
        const token = document.cookie.split('; ').find(c => c.startsWith('auth.token='))?.split('=')[1];
        const org = (await (await fetch('/api/organizations', { headers: { Authorization: `Bearer ${decodeURIComponent(token)}` } })).json())[0].id;
        const r = await fetch(`/api/reports/${id}/completions`, { headers: { Authorization: `Bearer ${decodeURIComponent(token)}`, 'X-Organization-Id': org } });
        return r.status;
      }, reportId);
      console.log('admin GET /api/reports/<mail report>/completions ->', status);
      if (status !== 403) await fail(`the admin could open the private report directly (${status})`);
      await page.goto(`${BASE}/sessions/${reportId}`, { waitUntil: 'domcontentloaded' });
      await page.waitForTimeout(6000);
      await assertNoSecrets('report page as admin');
      await shot(`${PREFIX}-report-does-not-open.png`);
    }
    // The connection's Monitoring level, where an admin sets it.
    await page.goto(`${BASE}/integrations`, { waitUntil: 'domcontentloaded' }).catch(() => {});
    await page.waitForTimeout(4000);
  }
  if (STAGE === 'settings') {
    // manage_settings is not full admin: the switch refuses.
    const status = await page.evaluate(async () => {
      const token = decodeURIComponent(document.cookie.split('; ').find(c => c.startsWith('auth.token='))?.split('=')[1]);
      const org = (await (await fetch('/api/organizations', { headers: { Authorization: `Bearer ${token}` } })).json())[0].id;
      const r = await fetch('/api/organization/settings', { method: 'PUT',
        headers: { Authorization: `Bearer ${token}`, 'X-Organization-Id': org, 'Content-Type': 'application/json' },
        body: JSON.stringify({ config: { allow_admin_private_content: { value: true } } }) });
      return r.status;
    });
    console.log('settings-role PUT allow_admin_private_content ->', status);
    if (status !== 403) await fail(`a manage_settings role changed the reveal setting (${status})`);
  }
  console.log(`PASS ${STAGE}`);
  await done();
}

if (STAGE === 'reveal') {
  await page.goto(`${BASE}/settings/ai_settings`, { waitUntil: 'domcontentloaded' });
  const row = page.locator('[data-testid="ai-setting-allow_admin_private_content"]');
  await row.waitFor({ timeout: 120000 }).catch(() => fail('the setting is not on the AI settings page'));
  await row.scrollIntoViewIfNeeded();
  await shot(`${PREFIX}-setting-off.png`);
  await row.locator('button[role=switch]').click();
  await page.waitForTimeout(3000);
  await row.scrollIntoViewIfNeeded();
  await shot(`${PREFIX}-setting-on.png`);

  await openDiagnosis();
  await openPrivateTrace();
  await assertNoSecrets('trace before the reveal');
  const reveal = page.locator('[data-testid=trace-reveal-button]');
  await reveal.waitFor({ timeout: 30000 }).catch(() => fail('reveal is not offered to the full admin'));
  await shot(`${PREFIX}-trace-reveal-offered.png`);
  await reveal.click();
  await page.locator('[data-testid=trace-revealed-banner]').waitFor({ timeout: 60000 }).catch(() => fail('the reveal did not open the run'));
  if (!(await waitFor(async () => /which unread emails do I have/i.test(await bodyText()), 30000))) await fail('the revealed turn shows no prompt');
  await page.waitForTimeout(2500);
  await shot(`${PREFIX}-trace-revealed.png`);
  await page.keyboard.press('Escape');

  await page.goto(`${BASE}/settings/audit`, { waitUntil: 'domcontentloaded' });
  if (!(await waitFor(async () => /private content revealed/i.test(await bodyText()), 60000))) await fail('the audit log shows no reveal entry');
  await page.waitForTimeout(2000);
  await shot(`${PREFIX}-audit-log.png`);
  console.log('PASS reveal');
  await done();
}

if (STAGE === 'connection') {
  // Where an admin sets what Monitoring shows about a connection.
  // Agents → Connections → the connection → Manage connection.
  const openSettings = async () => {
    await page.goto(`${BASE}/agents`, { waitUntil: 'domcontentloaded' });
    await page.getByRole('button', { name: /^view all$/i }).first().click({ timeout: 120000 });
    await page.locator('[data-testid=connections-row]', { hasText: 'Personal mail' }).first().click();
    await page.getByRole('button', { name: /manage connection/i }).first().click();
  };
  await openSettings();
  const section = page.locator('[data-testid=connection-monitoring-level]');
  await section.waitFor({ timeout: 120000 }).catch(() => fail('the connection settings show no Monitoring section'));
  await section.locator('summary').click();
  await section.scrollIntoViewIfNeeded();
  const summary = section.locator('[data-testid=connection-monitoring-level-summary]');
  const checked = () => section.locator('input[type=radio]:checked').getAttribute('value');
  if (await checked() !== 'metadata') await fail(`a personal mailbox should start at metadata, got ${await checked()}`);
  await shot(`${PREFIX}-monitoring-level.png`);
  // Changing it saves at once; put it back.
  await section.locator('[data-testid=connection-monitoring-level-full] input').check();
  await page.waitForTimeout(2500);
  console.log('after choosing full:', (await summary.innerText()).trim());
  await shot(`${PREFIX}-monitoring-level-full.png`);
  await section.locator('[data-testid=connection-monitoring-level-metadata] input').check();
  await page.waitForTimeout(2500);
  await openSettings();
  await section.waitFor({ timeout: 120000 });
  await section.locator('summary').click();
  if (await checked() !== 'metadata') await fail('the level did not persist');
  console.log('after reload:', await checked());
  console.log('PASS connection');
  await done();
}

if (STAGE === 'owner') {
  await openDiagnosis();
  if (await page.locator('[data-testid=run-private-content]').count()) await fail('the owner sees their own run as private');
  if (!/which unread emails do I have/i.test(await bodyText())) await fail('the owner does not see their own prompt');
  await shot(`${PREFIX}-monitoring-own-run.png`);
  console.log('PASS owner');
  await done();
}
