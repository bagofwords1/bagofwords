// Find colours that do not follow an organization's branding.
//
//   node tools/agent/branding_leaks.mjs <out.json> [--report <id>] [--locale he] [--only home,report]
//
// Run it against a workspace whose branding sets BOTH an accent and a dark
// page colour (tools/agent/branding_ui.mjs leaves one in place). It visits the
// main pages and reads the computed colour, background and border of every
// visible element. With the brand's ramps in effect, nothing in the app shell
// should still compute to one of Tailwind's stock blues or stock dark greys:
// an element that does is reading a literal instead of the variables — a
// place the theme does not reach.
//
// Exits 1 when it finds any outside the allowed list below.
import { createRequire } from 'node:module';
import { writeFileSync } from 'node:fs';

const requireFromFrontend = createRequire(new URL('../../frontend/package.json', import.meta.url));
const { chromium } = requireFromFrontend('@playwright/test');
const colors = requireFromFrontend('tailwindcss/colors');

const args = process.argv.slice(2);
const out = args[0];
if (!out) {
  console.error('usage: node branding_leaks.mjs <out.json> [--report id] [--locale he]');
  process.exit(2);
}
const opt = (name, fallback) => (args.indexOf(`--${name}`) >= 0 ? args[args.indexOf(`--${name}`) + 1] : fallback);
const origin = process.env.BOW_ORIGIN || 'http://localhost:3000';
const locale = opt('locale', 'en');
const reportId = opt('report', '');

const rgb = hex => `rgb(${parseInt(hex.slice(1, 3), 16)}, ${parseInt(hex.slice(3, 5), 16)}, ${parseInt(hex.slice(5, 7), 16)})`;
const stock = {};
for (const [step, hex] of Object.entries(colors.blue)) stock[rgb(hex)] = `blue-${step}`;
// Only the dark greys: the light ones are also what a brand's neutral ramp
// produces near white, and what any light-on-dark design uses.
for (const step of ['600', '700', '800', '900', '950']) stock[rgb(colors.gray[step])] = `gray-${step}`;
for (const name of ['slate', 'zinc', 'neutral']) {
  for (const step of ['700', '800', '900', '950']) stock[rgb(colors[name][step])] = `${name}-${step}`;
}

const PAGES = [
  ['home', '/', '[contenteditable="true"]'],
  ['reports', '/reports', 'aside#separator-sidebar'],
  ['dashboards', '/dashboards', 'aside#separator-sidebar'],
  ['agents', '/agents', 'aside#separator-sidebar'],
  ['prompts', '/prompts', 'aside#separator-sidebar'],
  ['automations', '/automations', 'aside#separator-sidebar'],
  ['monitoring', '/monitoring', 'aside#separator-sidebar'],
  ['settings-general', '/settings/general', '[data-testid="org-name-input"]'],
  ['settings-members', '/settings/members', 'aside#separator-sidebar'],
  ['settings-models', '/settings/models', 'aside#separator-sidebar'],
  ['settings-ai', '/settings/ai_settings', 'aside#separator-sidebar'],
  ['settings-branding', '/settings/branding', '[data-testid="branding-page"] form'],
];
if (reportId) PAGES.push(['report', `/sessions/${reportId}`, '[contenteditable="true"]']);
const only = opt('only', '').split(',').filter(Boolean);

const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' });
const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, reducedMotion: 'reduce' });
await context.addInitScript((code) => { try { localStorage.setItem('bow.locale', code) } catch {} }, locale);
context.setDefaultNavigationTimeout(120000);
const page = await context.newPage();
await page.goto(`${origin}/users/sign-in`, { waitUntil: 'domcontentloaded' });
await page.waitForSelector('#email', { timeout: 120000 });
await page.fill('#email', process.env.BOW_EMAIL || 'admin@example.com');
await page.fill('#password', process.env.BOW_PASSWORD || 'Password123!');
await page.click('button[type=submit]');
await page.waitForURL(url => !url.pathname.startsWith('/users/'), { timeout: 120000 });

const findings = {};
let total = 0;
for (const [name, path, ready] of PAGES) {
  if (only.length && !only.includes(name)) continue;
  try {
    await page.goto(`${origin}${path}`, { waitUntil: 'domcontentloaded' });
    await page.waitForSelector(ready, { timeout: 120000 });
    await page.waitForLoadState('networkidle', { timeout: 8000 }).catch(() => {});
    await page.waitForTimeout(1500);
  } catch (e) {
    findings[name] = { error: String(e.message).split('\n')[0] };
    continue;
  }
  const branded = await page.evaluate(() => document.documentElement.hasAttribute('data-bow-brand'));
  if (!branded) {
    console.error(`${name}: the workspace is not branded — run tools/agent/branding_ui.mjs first`);
    process.exit(2);
  }
  const hits = await page.evaluate((stock) => {
    const describe = (el) => {
      const id = el.id ? `#${el.id}` : '';
      const cls = typeof el.className === 'string' ? el.className.trim().split(/\s+/).slice(0, 6).join('.') : '';
      return `${el.tagName.toLowerCase()}${id}${cls ? '.' + cls : ''}`;
    };
    const seen = {};
    for (const el of document.querySelectorAll('body *')) {
      // Generated dashboards and third-party frames draw themselves, and
      // `data-bow-stock` marks the few places that show a fixed colour on
      // purpose (a starter theme's sketch of itself).
      if (el.closest('iframe, svg, canvas, [data-bow-stock]')) continue;
      const box = el.getBoundingClientRect();
      if (box.width === 0 || box.height === 0) continue;
      const style = getComputedStyle(el);
      if (style.visibility === 'hidden' || style.display === 'none' || Number(style.opacity) === 0) continue;
      const props = { color: style.color, background: style.backgroundColor };
      if (parseFloat(style.borderTopWidth) > 0) props.border = style.borderTopColor;
      for (const [prop, value] of Object.entries(props)) {
        const label = stock[value];
        if (!label) continue;
        // Text colour only counts on an element that shows text of its own.
        if (prop === 'color' && ![...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim())) continue;
        const key = `${label} as ${prop}`;
        seen[key] = seen[key] || { count: 0, samples: [] };
        seen[key].count++;
        if (seen[key].samples.length < 3) seen[key].samples.push(describe(el) + ' :: ' + (el.textContent || '').trim().slice(0, 40));
      }
    }
    return seen;
  }, stock);
  findings[name] = hits;
  const count = Object.values(hits).reduce((n, h) => n + h.count, 0);
  total += count;
  console.log(`${count ? 'LEAK' : 'ok  '}  ${name}${count ? ': ' + Object.entries(hits).map(([k, v]) => `${k} ×${v.count}`).join(', ') : ''}`);
}

writeFileSync(out, JSON.stringify(findings, null, 2));
await browser.close();
console.log(`\n${total} element(s) still on a stock colour; details in ${out}`);
process.exit(total ? 1 : 0);
