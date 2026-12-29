// Organization branding, end to end through the real UI.
//
//   node tools/agent/branding_ui.mjs <out-dir> [--reset]
//
// As an admin it opens Settings → Branding from the sidebar, fills the form
// for the demo brand "Goji Holdings" (tools/agent/branding_fixtures.mjs draws
// its logo and picture into <out-dir>/fixtures), starts from a starter theme,
// checks that the draft is previewed but not stored,
// that an unreadable background is refused in the form, saves, and then reads
// the result back four ways: the API, the home page in English and Hebrew, a
// member's session, and the signed-out sign-in page (which must stay stock).
// With --reset it finishes by resetting the branding through the UI.
//
// Every check is recorded in <out-dir>/report.json, every /api call in
// <out-dir>/api.jsonl, and the script exits 1 if any check failed.
//
// Env: BOW_ORIGIN (default http://localhost:3000), BOW_EMAIL / BOW_PASSWORD
// (default admin@example.com / Password123!), BOW_MEMBER_EMAIL, PW_CHROMIUM.
import { createRequire } from 'node:module';
import { execFileSync } from 'node:child_process';
import { appendFileSync, mkdirSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const requireFromFrontend = createRequire(new URL('../../frontend/package.json', import.meta.url));
const { chromium } = requireFromFrontend('@playwright/test');

const here = dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const outDir = args[0];
if (!outDir) {
  console.error('usage: node branding_ui.mjs <out-dir> [--reset]');
  process.exit(2);
}
const doReset = args.includes('--reset');
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
const adminEmail = process.env.BOW_EMAIL || 'admin@example.com';
const memberEmail = process.env.BOW_MEMBER_EMAIL || 'member@example.com';
const password = process.env.BOW_PASSWORD || 'Password123!';
const fixtures = join(outDir, 'fixtures');

const BRAND = {
  org: 'Goji Holdings',
  accent: '#C9A46B',
  background: '#0B0B0D',
  font: 'heebo',
  headingFont: 'frank-ruhl-libre',
  tagline: 'Goji · AI Technology',
  en: { greeting: 'Good morning, {name}', subtitle: 'How can we help today?', footer: 'Secure internal knowledge portal · Goji Holdings' },
  he: { greeting: 'בוקר טוב, {name}', subtitle: 'במה אפשר לעזור היום?', footer: 'פורטל ידע פנים־ארגוני מאובטח · גוג׳י אחזקות' },
};

mkdirSync(outDir, { recursive: true });
execFileSync(process.execPath, [join(here, 'branding_fixtures.mjs'), fixtures], { stdio: 'inherit' });
const apiLog = join(outDir, 'api.jsonl');
writeFileSync(apiLog, '');
const checks = [];
const check = (name, ok, detail = '') => {
  checks.push({ name, ok: !!ok, detail: String(detail).slice(0, 400) });
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail && !ok ? `  — ${detail}` : ''}`);
};
const eq = (name, actual, expected) => check(name, actual === expected, `expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);

const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' });

async function session(email, { locale = 'en', colorScheme = 'light', storageState } = {}) {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    colorScheme,
    reducedMotion: 'reduce',
    storageState,
    timezoneId: 'UTC',
  });
  await context.addInitScript((code) => {
    try { localStorage.setItem('bow.locale', code) } catch {}
  }, locale);
  // A dev server compiles a page on its first request; give it time.
  context.setDefaultNavigationTimeout(120000);
  const page = await context.newPage();
  await page.clock.setFixedTime(new Date('2026-12-18T08:30:00Z'));
  const errors = [];
  page.on('console', (msg) => { if (msg.type() === 'error') errors.push(msg.text().slice(0, 300)); });
  page.on('response', (res) => {
    const url = res.url();
    // Name the request behind any "Failed to load resource" console line.
    if (res.status() >= 400) errors.push(`${res.status()} ${res.request().method()} ${url.replace(origin, '')}`);
    if (!url.includes('/api/')) return;
    appendFileSync(apiLog, JSON.stringify({ who: email, method: res.request().method(), url: url.replace(origin, ''), status: res.status() }) + '\n');
  });
  if (!storageState) {
    await page.goto(`${origin}/users/sign-in`, { waitUntil: 'domcontentloaded' });
    await page.waitForSelector('#email', { timeout: 120000 });
    await page.fill('#email', email);
    await page.fill('#password', password);
    await page.click('button[type=submit]');
    await page.waitForURL(url => !url.pathname.startsWith('/users/'), { timeout: 120000 });
    // The sign-in page's own session probe answers 401 by design.
    errors.length = 0;
  }
  return { context, page, errors };
}

const settle = async (page) => {
  await page.waitForLoadState('networkidle', { timeout: 8000 }).catch(() => {});
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(1000);
};
const shot = async (page, name) => {
  await settle(page);
  await page.screenshot({ path: join(outDir, `${name}.png`), animations: 'disabled', caret: 'hide' });
};

// What the document says about the theme in effect.
const painted = page => page.evaluate(() => {
  const html = document.documentElement;
  const style = getComputedStyle(html);
  const v = name => style.getPropertyValue(name).trim();
  return {
    branded: html.hasAttribute('data-bow-brand'),
    dark: html.classList.contains('dark'),
    page: v('--color-gray-900'),
    accent400: v('--bow-accent-400'),
    accent600: v('--bow-accent-600'),
    primary500: v('--color-primary-500'),
    fontVar: v('--bow-font-sans'),
    radiusMd: v('--bow-radius-md'),
    bodyFont: getComputedStyle(document.body).fontFamily,
    // The page surface: the home page's own root, else the app shell.
    surface: getComputedStyle(document.querySelector('[data-testid="home-greeting"]')?.closest('.min-h-screen') || document.body).backgroundColor,
  };
});
// The workspace header at the top of the sidebar: is the name printed, and
// how wide is the logo.
const header = page => page.evaluate(() => {
  const img = document.querySelector('aside#separator-sidebar ul img');
  const row = img?.closest('button');
  return {
    name: (row?.querySelector('span.font-semibold')?.textContent || '').trim(),
    alt: img?.getAttribute('alt') || '',
    logoWidth: Math.round(img?.getBoundingClientRect().width || 0),
    logoHeight: Math.round(img?.getBoundingClientRect().height || 0),
  };
});
const api = (page, path, init) => page.evaluate(async ({ path, init }) => {
  const token = decodeURIComponent((document.cookie.split('; ').find(c => c.startsWith('auth.token=')) || '').split('=')[1] || '');
  const org = localStorage.getItem('bow.selectedOrganizationId');
  const orgs = org ? null : await (await fetch('/api/organizations', { headers: { Authorization: `Bearer ${token}` } })).json();
  const res = await fetch(path, { ...init, headers: { Authorization: `Bearer ${token}`, 'X-Organization-Id': org || orgs[0].id, ...(init?.headers || {}) } });
  let body = null;
  try { body = await res.json(); } catch {}
  return { status: res.status, body };
}, { path, init });

// ---------------------------------------------------------------- admin ----
const admin = await session(adminEmail);
const page = admin.page;

// The demo organization's name and logo, through Settings → General.
await page.goto(`${origin}/settings/general`, { waitUntil: 'domcontentloaded' });
await page.waitForSelector('[data-testid="org-name-input"]', { timeout: 120000 });
await settle(page);
const nameInput = page.locator('[data-testid="org-name-input"]');
if ((await nameInput.inputValue()) !== BRAND.org) {
  await nameInput.fill(BRAND.org);
  await Promise.all([
    page.waitForResponse(r => r.url().endsWith('/api/organization') && r.request().method() === 'PUT'),
    nameInput.blur(),
  ]);
}
await Promise.all([
  page.waitForResponse(r => r.url().includes('/api/organization/general/icon') && r.request().method() === 'POST'),
  page.locator('input[type="file"]').first().setInputFiles(join(fixtures, 'logo.png')),
]);

// Start from a clean slate so the run is repeatable.
await api(page, '/api/organization/theme', { method: 'DELETE' });

// Reach the page the way an admin does: from the admin sidebar.
const navLink = page.locator('aside#separator-sidebar a[href="/settings/branding"]');
check('the admin sidebar lists Branding', await navLink.count() === 1);
await navLink.first().click();
await page.waitForSelector('[data-testid="branding-page"] form', { timeout: 120000 });
await settle(page);

const before = await painted(page);
check('an organization with no branding is not painted', !before.branded && !before.dark, JSON.stringify(before));
eq('the stock accent is Tailwind blue-600', before.accent600, '37 99 235');
check('Save is disabled with nothing to save', await page.locator('[data-testid="branding-save"]').isDisabled());
check('Reset is not offered with nothing to reset', await page.locator('[data-testid="branding-reset"]').count() === 0);
await shot(page, '01-branding-empty');

// --- fill the form
check('the background colour is unavailable outside the dark appearance', await page.locator('[data-testid="branding-background"]').isDisabled());
await page.click('[data-testid="branding-mode-dark"]');
check('choosing Dark previews the dark appearance at once', (await painted(page)).dark);

await page.fill('[data-testid="branding-accent"]', 'not-a-colour');
check('text that is not a colour is flagged', await page.locator('[data-testid="branding-accent-error"]').isVisible());
check('and blocks saving', await page.locator('[data-testid="branding-save"]').isDisabled());
await page.fill('[data-testid="branding-accent"]', BRAND.accent);

await page.fill('[data-testid="branding-background"]', '#FFFFFF');
check('a background too light for text is flagged in the form', await page.locator('[data-testid="branding-background-error"]').isVisible());
check('and blocks saving', await page.locator('[data-testid="branding-save"]').isDisabled());
check('and is not previewed', (await painted(page)).page !== '255 255 255');
await page.fill('[data-testid="branding-background"]', BRAND.background);

// --- starter themes: one click fills the look, and it stays editable
const pressed = () => page.locator('[data-testid^="branding-preset-"][aria-pressed="true"]').evaluateAll(els => els.map(e => e.dataset.testid.replace('branding-preset-', '')));
check('seven starter themes are offered', await page.locator('[data-testid^="branding-preset-"]').count() === 7);
await page.click('[data-testid="branding-preset-ocean"]');
const ocean = await painted(page);
check('a light starter theme previews at once', !ocean.dark && ocean.accent600 !== '37 99 235', JSON.stringify(ocean));
eq('and is marked as the one in use', (await pressed()).join(','), 'ocean');
await page.click('[data-testid="branding-preset-default"]');
const stockAgain = await painted(page);
check('the Default starter theme is the stock look', !stockAgain.branded && stockAgain.accent600 === '37 99 235', JSON.stringify(stockAgain));
await page.click('[data-testid="branding-preset-midnight"]');
eq('Midnight fills the accent', await page.locator('[data-testid="branding-accent"]').inputValue(), BRAND.accent);
eq('Midnight fills the background', await page.locator('[data-testid="branding-background"]').inputValue(), BRAND.background);
eq('Midnight fills the font', await page.locator('[data-testid="branding-font"]').inputValue(), BRAND.font);
eq('Midnight fills the heading font', await page.locator('[data-testid="branding-heading-font"]').inputValue(), BRAND.headingFont);
eq('Midnight picks round corners', await page.locator('[data-testid="branding-radius-round"]').getAttribute('aria-checked'), 'true');
eq('Midnight picks the dark appearance', await page.locator('[data-testid="branding-mode-dark"]').getAttribute('aria-checked'), 'true');
await page.fill('[data-testid="branding-accent"]', '#B08D57');
eq('editing a colour leaves the starter theme behind', (await pressed()).join(','), '');
await page.fill('[data-testid="branding-accent"]', BRAND.accent);
eq('and restoring it matches again', (await pressed()).join(','), 'midnight');

await page.fill('[data-testid="branding-tagline"]', BRAND.tagline);

// --- the name beside the logo: this logo spells it already
const withName = await header(page);
eq('the organization name is printed beside the logo by default', withName.name, BRAND.org);
check('the name toggle is available once there is a logo', await page.locator('[data-testid="branding-show-org-name"]').isEnabled());
await page.click('[data-testid="branding-show-org-name"]');
await page.waitForFunction(() => !document.querySelector('aside#separator-sidebar ul img')?.closest('button')?.querySelector('span.font-semibold'));
// The size change lands a frame later: under reduced motion (how this script
// runs) the app gives every element a near-zero transition, not none.
await page.waitForFunction(h => (document.querySelector('aside#separator-sidebar ul img')?.getBoundingClientRect().height || 0) > h, withName.logoHeight, { timeout: 5000 }).catch(() => {});
const withoutName = await header(page);
eq('turning it off removes the name from the sidebar', withoutName.name, '');
// Larger in whichever dimension its shape allows, within the header's box.
check('the logo takes the room the name gave up',
  withoutName.logoWidth > withName.logoWidth && withoutName.logoHeight > withName.logoHeight && withoutName.logoWidth <= 156 && withoutName.logoHeight <= 48,
  `${withName.logoWidth}×${withName.logoHeight} → ${withoutName.logoWidth}×${withoutName.logoHeight}`);
eq('and carries the name for screen readers', withoutName.alt, BRAND.org);

await Promise.all([
  page.waitForResponse(r => r.url().includes('/api/organization/theme/background') && r.request().method() === 'POST'),
  page.locator('[data-testid="branding-picture-input"]').setInputFiles(join(fixtures, 'skyline.jpg')),
]);
await page.waitForSelector('[data-testid="branding-focus-center"]');
check('the form kept its unsaved edits across the picture upload', (await page.locator('[data-testid="branding-tagline"]').inputValue()) === BRAND.tagline);
// The picture's tall tower is on its right: keep that side, and flip the
// picture in right-to-left languages so the tower stays clear of the sidebar.
await page.click('[data-testid="branding-focus-right"]');
await page.click('[data-testid="branding-mirror"]');

for (const code of ['en', 'he']) {
  await page.selectOption('[data-testid="branding-text-locale"]', code);
  await page.fill('[data-testid="branding-greeting"]', BRAND[code].greeting);
  await page.fill('[data-testid="branding-subtitle"]', BRAND[code].subtitle);
  await page.fill('[data-testid="branding-footer"]', BRAND[code].footer);
}
eq('a Hebrew greeting reads right to left in its field', await page.locator('[data-testid="branding-greeting"]').getAttribute('dir'), 'rtl');
await page.selectOption('[data-testid="branding-text-locale"]', 'en');
eq('switching the text language shows that language\'s text', await page.locator('[data-testid="branding-greeting"]').inputValue(), BRAND.en.greeting);

// --- the draft is previewed, not stored
const preview = await painted(page);
check('the draft is painted for the admin', preview.branded && preview.dark, JSON.stringify(preview));
eq('the page colour is the one typed', preview.page, '11 11 13');
eq('Nuxt UI\'s primary follows the accent', preview.primary500, preview.accent400 ? (await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--bow-accent-500').trim())) : '');
check('the accent is no longer blue', preview.accent600 !== '37 99 235', preview.accent600);
check('the brand font heads the font stack', preview.bodyFont.includes('Heebo Variable'), preview.bodyFont);
eq('corners are rounder', preview.radiusMd, '10px');
check('the preview note is shown', await page.locator('[data-testid="branding-preview-note"]').isVisible());
const stored = await api(page, '/api/organization/theme');
check('nothing but the picture is stored before Save', stored.body.theme.mode === 'system' && stored.body.theme.accent === null && !!stored.body.theme.home.background_url, JSON.stringify(stored.body.theme));
await shot(page, '02-branding-draft');

// --- dashboards: off until an admin turns it on
const dashboards = page.locator('[data-testid="branding-apply-to-artifacts"]');
eq('branding is not applied to dashboards by default', await dashboards.getAttribute('aria-checked'), 'false');
await dashboards.click();
eq('the dashboards switch turns on', await dashboards.getAttribute('aria-checked'), 'true');

// --- save
const [saveResponse] = await Promise.all([
  page.waitForResponse(r => r.url().endsWith('/api/organization/theme') && r.request().method() === 'PUT'),
  page.click('[data-testid="branding-save"]'),
]);
eq('Save answers 200', saveResponse.status(), 200);
await page.waitForFunction(() => document.querySelector('[data-testid="branding-save"]')?.hasAttribute('disabled'));
check('the preview note is gone once saved', await page.locator('[data-testid="branding-preview-note"]').count() === 0);
check('Reset is offered once there is branding', await page.locator('[data-testid="branding-reset"]').isVisible());

const saved = (await api(page, '/api/organization/theme')).body;
eq('API: mode', saved.theme.mode, 'dark');
eq('API: accent', saved.theme.accent, BRAND.accent.toLowerCase());
eq('API: background', saved.theme.background, BRAND.background.toLowerCase());
eq('API: font', saved.theme.font, BRAND.font);
eq('API: heading font', saved.theme.heading_font, BRAND.headingFont);
eq('API: radius', saved.theme.radius, 'round');
eq('API: tagline', saved.theme.tagline, BRAND.tagline);
eq('API: name beside the logo', saved.theme.show_org_name, false);
eq('API: applied to new dashboards', saved.theme.apply_to_artifacts, true);
eq('API: picture focus', saved.theme.home.background_focus, 'right');
eq('API: mirror in right-to-left languages', saved.theme.home.background_mirror_rtl, true);
eq('API: Hebrew greeting', saved.theme.home.greeting.he, BRAND.he.greeting);
eq('API: English footer', saved.theme.home.footer.en, BRAND.en.footer);
check('API: the picture is served by this app', /^\/api\/general\/background\/[\w.-]+\.jpg$/.test(saved.theme.home.background_url || ''), saved.theme.home.background_url);
writeFileSync(join(outDir, 'saved-theme.json'), JSON.stringify(saved, null, 2));
await shot(page, '03-branding-saved');

// --- a reload starts branded: painted from this browser's copy while the
// request that confirms it is still in flight (held back here to prove it).
check('this browser keeps a copy of the theme for the next load', await page.evaluate(() => !!localStorage.getItem('bow.brand.v1')));
let releaseTheme;
const themeHeld = new Promise((resolve) => { releaseTheme = resolve; });
let themeRequested = false;
await page.route('**/api/organization/theme', async (route) => {
  themeRequested = true;
  await themeHeld;
  // More than one request can be held; a route released after `unroute`
  // has already been continued by the browser.
  await route.continue().catch(() => {});
});
await page.goto(`${origin}/sessions`, { waitUntil: 'domcontentloaded' });
await page.waitForSelector('aside#separator-sidebar', { timeout: 120000 });
await page.waitForTimeout(1500);
const early = await painted(page);
check('the theme request was still pending', themeRequested);
check('first paint after a reload is already branded', early.branded && early.dark && early.page === '11 11 13', JSON.stringify(early));
releaseTheme();
await page.waitForTimeout(500);
await page.unroute('**/api/organization/theme', { behavior: 'ignoreErrors' }).catch(() => {});
await page.goto(`${origin}/settings/branding`, { waitUntil: 'domcontentloaded' });
await page.waitForSelector('[data-testid="branding-page"] form', { timeout: 120000 });
const reloaded = await painted(page);
check('a reload is painted the same', reloaded.branded && reloaded.dark && reloaded.page === '11 11 13', JSON.stringify(reloaded));
check('the form shows what was saved', (await page.locator('[data-testid="branding-accent"]').inputValue()) === BRAND.accent);

// --- the profile's appearance picker says the choice is the organization's
await page.locator('aside#separator-sidebar').getByText(await page.evaluate(async () => {
  const token = decodeURIComponent((document.cookie.split('; ').find(c => c.startsWith('auth.token=')) || '').split('=')[1] || '');
  return (await (await fetch('/api/users/whoami', { headers: { Authorization: `Bearer ${token}` } })).json()).name;
}), { exact: true }).click();
await page.getByText('Account Settings', { exact: true }).first().click();
// Scoped to the dialog: the settings page behind it has its own "Appearance" heading.
await page.locator('#headlessui-portal-root').getByText('Appearance', { exact: true }).first().click();
await page.waitForSelector('[data-testid="appearance-fixed-note"]', { timeout: 15000 });
const picker = await page.locator('[data-testid="appearance-fixed-note"]').locator('xpath=..').locator('button').evaluateAll(
  buttons => buttons.map(b => ({ label: b.textContent.trim(), disabled: b.disabled, pressed: b.getAttribute('aria-pressed') })));
check('profile: the appearance picker is locked', picker.length === 3 && picker.every(b => b.disabled), JSON.stringify(picker));
eq('profile: and shows the appearance in effect', picker.find(b => b.pressed === 'true')?.label, 'Dark');
await shot(page, '03b-profile-appearance-fixed');
await page.keyboard.press('Escape');
const adminState = await admin.context.storageState();

// ----------------------------------------------------- home, en and he ----
async function home(email, locale, name, state) {
  const s = await session(email, { locale, storageState: state });
  await s.page.goto(`${origin}/`, { waitUntil: 'domcontentloaded' });
  await s.page.waitForSelector('[data-testid="home-greeting"]', { timeout: 120000 });
  await settle(s.page);
  const facts = await s.page.evaluate(() => {
    const text = sel => document.querySelector(sel)?.textContent?.trim() || null;
    const picture = document.querySelector('[data-testid="home-brand-picture"]');
    const h1 = document.querySelector('[data-testid="home-greeting"]');
    return {
      dir: document.documentElement.getAttribute('dir'),
      greeting: text('[data-testid="home-greeting"]'),
      subtitle: text('[data-testid="home-subtitle"]'),
      footer: text('[data-testid="home-footer"]'),
      tagline: text('[data-testid="sidebar-tagline"]'),
      picture: picture ? getComputedStyle(picture).backgroundImage : null,
      pictureTransform: picture ? getComputedStyle(picture).transform : null,
      picturePosition: picture ? getComputedStyle(picture).backgroundPositionX : null,
      greetingAlign: h1 ? getComputedStyle(h1).textAlign : null,
      headingFont: h1 ? getComputedStyle(h1).fontFamily : null,
      headingLoaded: document.fonts.check('30px "Frank Ruhl Libre Variable"'),
      bodyLoaded: document.fonts.check('14px "Heebo Variable"'),
      sidebarSide: document.querySelector('aside#separator-sidebar')?.getBoundingClientRect().left,
    };
  });
  const top = await header(s.page);
  const look = await painted(s.page);
  const tag = `${name} / ${locale}`;
  check(`${tag}: painted in the organization's colours`, look.branded && look.dark && look.page === '11 11 13', JSON.stringify(look));
  eq(`${tag}: page background is the brand colour`, look.surface, 'rgb(11, 11, 13)');
  eq(`${tag}: direction`, facts.dir, locale === 'he' ? 'rtl' : 'ltr');
  check(`${tag}: sidebar on the ${locale === 'he' ? 'right' : 'left'}`, locale === 'he' ? facts.sidebarSide > 600 : facts.sidebarSide === 0, facts.sidebarSide);
  const first = name.split(' ')[0];
  eq(`${tag}: greeting`, facts.greeting, BRAND[locale].greeting.replace('{name}', first));
  eq(`${tag}: subtitle`, facts.subtitle, BRAND[locale].subtitle);
  eq(`${tag}: footer`, facts.footer, BRAND[locale].footer);
  eq(`${tag}: tagline`, facts.tagline, BRAND.tagline);
  check(`${tag}: the logo stands alone, without the name beside it`, top.name === '' && top.alt === BRAND.org && top.logoHeight > 24 && top.logoHeight <= 48, JSON.stringify(top));
  check(`${tag}: the picture is drawn`, (facts.picture || '').includes('/api/general/background/'), facts.picture);
  eq(`${tag}: the picture is ${locale === 'he' ? 'mirrored' : 'not mirrored'}`, facts.pictureTransform, locale === 'he' ? 'matrix(-1, 0, 0, 1, 0, 0)' : 'none');
  eq(`${tag}: the picture keeps its right side in view`, facts.picturePosition, '100%');
  eq(`${tag}: the greeting is centred, like the stock one`, facts.greetingAlign, 'center');
  check(`${tag}: heading font`, (facts.headingFont || '').includes('Frank Ruhl Libre Variable') && facts.headingLoaded, facts.headingFont);
  check(`${tag}: body font loaded`, facts.bodyLoaded && look.bodyFont.includes('Heebo Variable'), look.bodyFont);
  check(`${tag}: no console errors`, s.errors.length === 0, s.errors.join(' | '));
  await shot(s.page, `04-home-${name.split(' ')[0].toLowerCase()}-${locale}`);
  return s;
}

const adminName = await page.evaluate(async () => {
  const token = decodeURIComponent((document.cookie.split('; ').find(c => c.startsWith('auth.token=')) || '').split('=')[1] || '');
  return (await (await fetch('/api/users/whoami', { headers: { Authorization: `Bearer ${token}` } })).json()).name;
});
const homeEn = await home(adminEmail, 'en', adminName, adminState);
// The profile's appearance picker: fixed by the organization.
await homeEn.page.evaluate(() => localStorage.setItem('nuxt-color-mode', 'light'));
await homeEn.context.close();
const homeHe = await home(adminEmail, 'he', adminName, adminState);
// The settings page itself, in Hebrew.
await homeHe.page.goto(`${origin}/settings/branding`, { waitUntil: 'domcontentloaded' });
await homeHe.page.waitForSelector('[data-testid="branding-page"] form', { timeout: 120000 });
eq('Hebrew settings page: colour codes stay left to right', await homeHe.page.locator('[data-testid="branding-accent"]').getAttribute('dir'), 'ltr');
eq('Hebrew settings page: the text language defaults to the reader\'s', await homeHe.page.locator('[data-testid="branding-text-locale"]').inputValue(), 'he');
eq('Hebrew settings page: and shows the Hebrew greeting', await homeHe.page.locator('[data-testid="branding-greeting"]').inputValue(), BRAND.he.greeting);
await shot(homeHe.page, '04b-branding-he');
await homeHe.context.close();

// --------------------------------------------------------------- member ----
const member = await session(memberEmail, { locale: 'en', colorScheme: 'light' });
const memberName = await member.page.evaluate(async () => {
  const token = decodeURIComponent((document.cookie.split('; ').find(c => c.startsWith('auth.token=')) || '').split('=')[1] || '');
  return (await (await fetch('/api/users/whoami', { headers: { Authorization: `Bearer ${token}` } })).json()).name;
});
const memberState = await member.context.storageState();
await member.context.close();
const memberHome = await home(memberEmail, 'en', memberName, memberState);
const memberWrite = await api(memberHome.page, '/api/organization/theme', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ accent: '#000000' }) });
eq('a member cannot change the branding (API)', memberWrite.status, 403);
await memberHome.page.goto(`${origin}/settings/branding`, { waitUntil: 'domcontentloaded' });
await memberHome.page.waitForTimeout(4000);
check('a member cannot open the branding page', await memberHome.page.locator('[data-testid="branding-page"] form').count() === 0, memberHome.page.url());
check('the member\'s system preference (light) does not override the organization\'s dark', (await painted(memberHome.page)).dark);
await memberHome.context.close();
const memberHe = await home(memberEmail, 'he', memberName, memberState);
await memberHe.context.close();

// ------------------------------------------------------------ signed out ---
{
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: 'light', reducedMotion: 'reduce' });
  context.setDefaultNavigationTimeout(120000);
  const p = await context.newPage();
  await p.goto(`${origin}/users/sign-in`, { waitUntil: 'domcontentloaded' });
  await p.waitForSelector('#email', { timeout: 120000 });
  const look = await painted(p);
  check('the sign-in page keeps the stock look', !look.branded && !look.dark && look.accent600 === '37 99 235', JSON.stringify(look));
  await shot(p, '05-sign-in-signed-out');
  await context.close();
}

// Signing out drops the theme and this browser's copy of it.
{
  const s = await session(adminEmail, { storageState: adminState });
  await s.page.goto(`${origin}/`, { waitUntil: 'domcontentloaded' });
  await s.page.waitForSelector('[data-testid="home-greeting"]', { timeout: 120000 });
  await s.context.clearCookies();
  await s.page.goto(`${origin}/users/sign-in`, { waitUntil: 'domcontentloaded' });
  await s.page.waitForSelector('#email', { timeout: 120000 });
  await s.page.waitForTimeout(1500);
  const look = await painted(s.page);
  check('a signed-out browser is not painted, even with a cached theme', !look.branded, JSON.stringify(look));
  await s.context.close();
}

// ----------------------------------------------------------------- reset ---
if (doReset) {
  await page.goto(`${origin}/settings/branding`, { waitUntil: 'domcontentloaded' });
  await page.waitForSelector('[data-testid="branding-reset"]', { timeout: 120000 });
  await page.click('[data-testid="branding-reset"]');
  await page.waitForSelector('[data-testid="branding-reset-dialog"]');
  await shot(page, '06-reset-dialog');
  const [resetResponse] = await Promise.all([
    page.waitForResponse(r => r.url().endsWith('/api/organization/theme') && r.request().method() === 'DELETE'),
    page.click('[data-testid="branding-reset-confirm"]'),
  ]);
  eq('Reset answers 200', resetResponse.status(), 200);
  await page.waitForFunction(() => !document.documentElement.hasAttribute('data-bow-brand'));
  const after = await painted(page);
  check('after a reset the document is stock again', !after.branded && !after.dark && after.accent600 === '37 99 235' && after.page === '17 24 39', JSON.stringify(after));
  check('and this browser\'s copy is gone', await page.evaluate(() => !localStorage.getItem('bow.brand.v1')));
  const cleared = (await api(page, '/api/organization/theme')).body;
  check('API: nothing is customized', cleared.customized === false && cleared.theme.home.background_url === null, JSON.stringify(cleared.theme));
  // Asked last: this request is meant to fail, and would otherwise be
  // counted among the session's errors below.
  check('admin session: no console errors', admin.errors.length === 0, admin.errors.join(' | '));
  const gone = await page.evaluate(async url => (await fetch(url)).status, saved.theme.home.background_url);
  eq('the picture is deleted', gone, 404);
} else {
  check('admin session: no console errors', admin.errors.length === 0, admin.errors.join(' | '));
}

await admin.context.close();
await browser.close();

const failed = checks.filter(c => !c.ok);
writeFileSync(join(outDir, 'report.json'), JSON.stringify({ passed: checks.length - failed.length, failed: failed.length, checks }, null, 2));
console.log(`\n${checks.length - failed.length}/${checks.length} checks passed`);
process.exit(failed.length ? 1 : 0);
