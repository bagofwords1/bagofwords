// Approval card when the one-shot tool.confirmation event is lost.
//
// Reproduces "Waiting for your approval to run tool…" with no Allow / Deny
// buttons: the page's stream reader is wrapped so every `tool.confirmation`
// SSE event is dropped (what a reconnect, a reload or a misrouted event does
// in the field). The run then only sees the approval keepalives.
//
//   cd frontend
//   REPORT_ID=<from approval_card_setup.py> OUT=/path/to/dir \
//     node ../tools/agent/approval_card_ui.mjs
//
// Env: BOW_EMAIL, BOW_PASSWORD, BOW_ORIGIN, DROP_CONFIRMATION (default 1),
//      CARD_WAIT_MS (default 30000; one keepalive is 15s).
// Prints a JSON verdict; exit 1 when no card appears or the run does not finish.
import { existsSync, mkdirSync } from 'node:fs';
import { createRequire } from 'node:module';

// Resolve Playwright from the working directory (frontend/) or the global
// install: ESM imports resolve from this file's folder, which has neither.
const require = createRequire(`${process.cwd()}/`);
const { chromium } = (() => {
  try { return require('@playwright/test'); } catch { return require('playwright'); }
})();

const BASE = process.env.BOW_ORIGIN || 'http://localhost:3000';
const EMAIL = process.env.BOW_EMAIL || 'admin@example.com';
const PASSWORD = process.env.BOW_PASSWORD || 'Password123!';
const REPORT_ID = process.env.REPORT_ID;
const OUT = process.env.OUT || '/tmp/bow-agent/approval-card';
const DROP = (process.env.DROP_CONFIRMATION ?? '1') !== '0';
const CARD_WAIT_MS = Number(process.env.CARD_WAIT_MS || 30000);
if (!REPORT_ID) { console.error('REPORT_ID is required'); process.exit(2); }
mkdirSync(OUT, { recursive: true });

// A pinned @playwright/test may expect another browser build than the one
// pre-installed in cloud sandboxes: use that binary when it is there.
const execPath = process.env.PW_CHROMIUM || (existsSync('/opt/pw-browsers/chromium') ? '/opt/pw-browsers/chromium' : undefined);
const browser = await chromium.launch(execPath ? { executablePath: execPath } : {});
// Phone-sized, like the report that prompted this loop.
const context = await browser.newContext({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2 });
if (DROP) {
  await context.addInitScript(() => {
    const orig = window.fetch.bind(window);
    window.__droppedConfirmations = 0;
    window.fetch = async (...args) => {
      const res = await orig(...args);
      const ct = res.headers.get('content-type') || '';
      if (!ct.includes('text/event-stream') || !res.body) return res;
      const dec = new TextDecoder();
      const enc = new TextEncoder();
      let buf = '';
      const filter = new TransformStream({
        transform(chunk, ctl) {
          buf += dec.decode(chunk, { stream: true }).replace(/\r\n/g, '\n');
          let i;
          while ((i = buf.indexOf('\n\n')) >= 0) {
            const ev = buf.slice(0, i + 2);
            buf = buf.slice(i + 2);
            if (/^event:\s*tool\.confirmation\s*$/m.test(ev)) { window.__droppedConfirmations++; continue; }
            ctl.enqueue(enc.encode(ev));
          }
        },
        flush(ctl) { if (buf) ctl.enqueue(enc.encode(buf)); },
      });
      return new Response(res.body.pipeThrough(filter), { status: res.status, statusText: res.statusText, headers: res.headers });
    };
  });
}
const page = await context.newPage();
const log = (...a) => console.error('[approval-card]', ...a);
const shot = (name) => page.screenshot({ path: `${OUT}/${name}.png` });

await page.goto(`${BASE}/users/sign-in`);
await page.fill('#email', EMAIL);
await page.fill('#password', PASSWORD);
await page.click('button[type=submit]');
await page.waitForURL((u) => !u.pathname.includes('sign-in'), { timeout: 60000 });
if (page.url().includes('/onboarding')) {
  const skip = page.getByRole('button', { name: 'Skip onboarding' });
  if (await skip.isVisible({ timeout: 10000 }).catch(() => false)) await skip.click();
}

await page.goto(`${BASE}/sessions/${REPORT_ID}`);
const box = page.locator('.mention-input-field').first();
await box.waitFor({ state: 'visible', timeout: 120000 });
await page.waitForTimeout(1500);
await box.click();
await box.fill('Delete the feature-x branch');
const send = page.locator('button.w-7.h-7.rounded-full:not([disabled])').last();
await send.waitFor({ state: 'visible', timeout: 15000 });
await send.click();
log('sent');

const card = page.locator('[data-testid="mcp-approval-card"]');
const bodyText = () => page.evaluate(() => document.body.innerText);

// 1. The run reaches the approval wait (stub LLM calls delete_branch, which is on 'ask').
const t0 = Date.now();
let waitingSeenAt = null;
while (Date.now() - t0 < 90000) {
  const txt = await bodyText();
  if (txt.includes('Waiting for your approval') || await card.count()) { waitingSeenAt = Date.now(); break; }
  // Before the fix the header only says "Waiting…" once a keepalive lands;
  // after it, the header says "Calling …" until the card arrives. Either way
  // the tool row is up once delete_branch shows.
  if (txt.includes('delete_branch')) { waitingSeenAt = Date.now(); break; }
  await page.waitForTimeout(250);
}
await page.waitForTimeout(1000);
await shot('1-paused');
const early = { header: (await bodyText()).match(/(Waiting for your approval[^\n]*|Calling [^\n]*)/)?.[0] || null, card: await card.count() };
log('paused:', JSON.stringify(early));

// 2. Wait past one keepalive for the card.
let cardAt = null;
const t1 = Date.now();
while (Date.now() - t1 < CARD_WAIT_MS) {
  if (await card.count() && await card.first().isVisible()) { cardAt = Date.now(); break; }
  await page.waitForTimeout(250);
}
await page.waitForTimeout(500);
await shot('2-after-keepalive');
const header = (await bodyText()).match(/(Waiting for your approval[^\n]*|Calling [^\n]*)/)?.[0] || null;
const dropped = await page.evaluate(() => window.__droppedConfirmations ?? null);

// 3. Answer it and check the run finishes with the tool's result.
let finished = false;
if (cardAt) {
  await card.getByRole('button', { name: 'Allow once' }).click();
  const t2 = Date.now();
  while (Date.now() - t2 < 60000) {
    if ((await bodyText()).includes('MCP RESULT')) { finished = true; break; }
    await page.waitForTimeout(500);
  }
  await page.waitForTimeout(800);
  await shot('3-answered');
}

const verdict = {
  dropped_confirmation_events: dropped,
  header_while_waiting: header,
  card_visible: !!cardAt,
  card_after_ms: cardAt && waitingSeenAt ? cardAt - waitingSeenAt : null,
  run_finished_after_allow: finished,
};
console.log(JSON.stringify(verdict, null, 2));
await browser.close();
process.exit(verdict.card_visible && verdict.run_finished_after_allow ? 0 : 1);
