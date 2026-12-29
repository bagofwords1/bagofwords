// Deterministic screenshots of the app shell, for the organization-branding
// feedback loop (docs/feedback-loops/2026-12-18-org-branding.md).
//
//   node tools/agent/branding_shots.mjs <out-dir> [--only home,report] [--locales en,he]
//        [--schemes light,dark] [--report <report id>] [--user member]
//
// Every capture pins the clock, disables animation and emulates one colour
// scheme, so two runs against the same data produce the same pixels. That is
// what makes the backward-compatibility check mechanical: capture an
// unbranded workspace before a change and after it, then compare the two
// directories with tools/agent/branding_diff.py.
//
// Env: BOW_ORIGIN (default http://localhost:3000), BOW_EMAIL / BOW_PASSWORD
// (default admin@example.com / Password123!), PW_CHROMIUM.
import { createRequire } from 'node:module';
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const requireFromFrontend = createRequire(new URL('../../frontend/package.json', import.meta.url));
const { chromium } = requireFromFrontend('@playwright/test');

const args = process.argv.slice(2);
const outDir = args[0];
if (!outDir) {
  console.error('usage: node branding_shots.mjs <out-dir> [--only a,b] [--locales en,he] [--schemes light,dark] [--report id] [--user member]');
  process.exit(2);
}
const opt = (name, fallback) => {
  const i = args.indexOf(`--${name}`);
  return i >= 0 ? args[i + 1] : fallback;
};
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
const asMember = opt('user', 'admin') === 'member';
const email = asMember ? (process.env.BOW_MEMBER_EMAIL || 'member@example.com') : (process.env.BOW_EMAIL || 'admin@example.com');
const password = process.env.BOW_PASSWORD || 'Password123!';
const locales = opt('locales', 'en,he').split(',');
const schemes = opt('schemes', 'light,dark').split(',');
const only = opt('only', '').split(',').filter(Boolean);
const reportId = opt('report', '');
// A fixed instant, so greetings ("Good morning") and relative times do not
// differ between two runs.
const FIXED_NOW = new Date(opt('now', '2026-12-18T08:30:00Z'));

const PAGES = [
  { name: 'home', path: '/', ready: '[contenteditable="true"]' },
  { name: 'reports', path: '/reports', ready: 'aside#separator-sidebar' },
  { name: 'dashboards', path: '/dashboards', ready: 'aside#separator-sidebar' },
  { name: 'agents', path: '/agents', ready: 'aside#separator-sidebar' },
  { name: 'settings-general', path: '/settings/general', ready: '[data-testid="org-name-input"]', adminOnly: true },
  { name: 'settings-members', path: '/settings/members', ready: 'aside#separator-sidebar', adminOnly: true },
  { name: 'settings-branding', path: '/settings/branding', ready: '[data-testid="branding-page"]', adminOnly: true, optional: true },
];
if (reportId) PAGES.push({ name: 'report', path: `/sessions/${reportId}`, ready: '[contenteditable="true"]' });

mkdirSync(outDir, { recursive: true });
const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' });

// One UI login, reused by every context through its storage state.
const loginContext = await browser.newContext({ viewport: { width: 1440, height: 900 } });
loginContext.setDefaultNavigationTimeout(120000);
const loginPage = await loginContext.newPage();
await loginPage.goto(`${origin}/users/sign-in`, { waitUntil: 'domcontentloaded' });
await loginPage.waitForSelector('#email', { timeout: 120000 });
await loginPage.fill('#email', email);
await loginPage.fill('#password', password);
await loginPage.click('button[type=submit]');
await loginPage.waitForURL(url => !url.pathname.startsWith('/users/'), { timeout: 120000 });
const state = await loginContext.storageState();
await loginContext.close();

const consoleErrors = [];
for (const locale of locales) {
  for (const scheme of schemes) {
    const context = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      colorScheme: scheme,
      reducedMotion: 'reduce',
      storageState: state,
      locale: locale === 'he' ? 'he-IL' : 'en-US',
      timezoneId: 'UTC',
    });
    // The personal locale choice wins over the organization's, so setting it
    // here selects the language without changing any stored setting.
    await context.addInitScript((code) => {
      try { localStorage.setItem('bow.locale', code) } catch {}
    }, locale);
    context.setDefaultNavigationTimeout(120000);
    const page = await context.newPage();
    await page.clock.setFixedTime(FIXED_NOW);
    page.on('console', (msg) => {
      if (msg.type() === 'error') consoleErrors.push({ locale, scheme, url: page.url(), text: msg.text().slice(0, 300) });
    });
    for (const target of PAGES) {
      if (only.length && !only.includes(target.name)) continue;
      if (target.adminOnly && asMember) continue;
      const file = join(outDir, `${target.name}.${locale}.${scheme}.png`);
      try {
        await page.goto(`${origin}${target.path}`, { waitUntil: 'domcontentloaded' });
        await page.waitForSelector(target.ready, { timeout: target.optional ? 15000 : 120000 });
        // Let late requests (sidebar lists, starters, fonts) land.
        await page.waitForLoadState('networkidle', { timeout: 8000 }).catch(() => {});
        await page.evaluate(() => document.fonts.ready);
        await page.waitForTimeout(1200);
        await page.screenshot({ path: file, animations: 'disabled', caret: 'hide' });
        console.log(`captured ${file}`);
      } catch (e) {
        if (!target.optional) console.error(`FAILED ${file}: ${String(e.message).split('\n')[0]}`);
      }
    }
    await context.close();
  }
}

// The sign-in page, signed out: it must keep the stock look whatever the
// organization's branding is.
if (!only.length || only.includes('sign-in')) {
  for (const scheme of schemes) {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: scheme, reducedMotion: 'reduce' });
    context.setDefaultNavigationTimeout(120000);
    const page = await context.newPage();
    await page.goto(`${origin}/users/sign-in`, { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('#email', { timeout: 120000 });
    await page.waitForTimeout(800);
    const file = join(outDir, `sign-in.en.${scheme}.png`);
    await page.screenshot({ path: file, animations: 'disabled', caret: 'hide' });
    console.log(`captured ${file}`);
    await context.close();
  }
}

writeFileSync(join(outDir, 'console-errors.json'), JSON.stringify(consoleErrors, null, 2));
await browser.close();
