// Real Chromium: an organization's branding inside a dashboard.
//
// With "Use this branding in dashboards" on, a new page starts with one line,
// `setBrand({...})`, written by the create tool (backend
// app/services/artifact_brand.py). This drives the sandbox runtime
// (public/libs/artifact-globals.js) through the same iframe the app builds and
// checks what a reader would see:
//
//   - a page WITHOUT the line is drawn exactly as its theme says;
//   - the brand decides accent, lead chart colour, appearance, dark page
//     colour, corners and faces, whichever of setBrand/setTheme runs first;
//   - anything the author passes to setTheme wins over the brand;
//   - setBrand(null) declines it, and a legacy page ignores it altogether;
//   - a fixed light appearance survives a host that says "dark";
//   - the six brand fonts load, in Hebrew as well as Latin;
//   - the logo is placed once in the header, gets a contrasting plate exactly
//     when it would vanish into the page, and an author-placed one replaces it.
//
//   cd frontend && node tests/unit/artifactBrand.mjs
//   BRAND_SHOTS_DIR=/tmp/shots node tests/unit/artifactBrand.mjs   # also write a screenshot per case
//
// Served from a local port, not a made-up hostname: scripts requested from
// inside the sandboxed frame are not always seen by page.route().
import assert from 'node:assert/strict';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import zlib from 'node:zlib';
import ts from 'typescript';
import {chromium} from 'playwright';
import {CHROME_PATH} from './support/chromium.mjs';

const root = new URL('../../', import.meta.url);
const libs = new URL('public/libs/', root);
if (!fs.existsSync(new URL('babel-standalone.min.js', libs))) {
  console.log('SKIP: vendored libs missing (scripts/download-vendor-libs.sh)');
  process.exit(0);
}
const hasBrandFonts = fs.existsSync(new URL('fonts/heebo-hebrew.woff2', libs));
const shotsDir = process.env.BRAND_SHOTS_DIR || '';
if (shotsDir) fs.mkdirSync(shotsDir, {recursive: true});

const compiled = ts.transpileModule(fs.readFileSync(new URL('utils/artifactIframe.ts', root), 'utf8'),
  {compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022}}).outputText;

// --- a one-colour PNG, for logos of a known tone ---------------------------
function png(r, g, b, a = 255, w = 96, h = 40) {
  const crcTable = [...Array(256)].map((_, n) => { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; return c >>> 0; });
  const crc = (buf) => { let c = 0xffffffff; for (const x of buf) c = crcTable[(c ^ x) & 0xff] ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0; };
  const chunk = (type, data) => {
    const len = Buffer.alloc(4); len.writeUInt32BE(data.length);
    const body = Buffer.concat([Buffer.from(type), data]);
    const sum = Buffer.alloc(4); sum.writeUInt32BE(crc(body));
    return Buffer.concat([len, body, sum]);
  };
  const ihdr = Buffer.alloc(13); ihdr.writeUInt32BE(w, 0); ihdr.writeUInt32BE(h, 4); ihdr[8] = 8; ihdr[9] = 6;
  const row = Buffer.concat([Buffer.from([0]), Buffer.from(Array(w).fill([r, g, b, a]).flat())]);
  const raw = Buffer.concat(Array(h).fill(row));
  const file = Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', ihdr), chunk('IDAT', zlib.deflateSync(raw)), chunk('IEND', Buffer.alloc(0))]);
  return 'data:image/png;base64,' + file.toString('base64');
}
const LOGO = {light: png(245, 245, 244), dark: png(20, 20, 24), mid: png(200, 60, 60), clear: png(0, 0, 0, 0)};

// --- the page under test ---------------------------------------------------
const ORG = 'c81c2b69-fdf7-4ed9-a945-4f23161a0b76';
const TREND = '11111111-1111-4111-8111-111111111111';
const RANK = '22222222-2222-4222-8222-222222222222';
const DATA = (extra = {}) => ({
  report: {id: 'r', title: 'Sales'},
  visualizations: [
    {id: TREND, title: 'Monthly revenue', rows: ['01', '02', '03', '04', '05', '06'].map((m, i) => ({month: `2026-${m}`, rock: 30 + i * 4, latin: 18 + i * 2, jazz: 9 + i})), columns: [{field: 'month'}, {field: 'rock'}, {field: 'latin'}, {field: 'jazz'}]},
    {id: RANK, title: 'Revenue by genre', rows: [{genre: 'Rock', revenue: 827}, {genre: 'Latin', revenue: 382}, {genre: 'Metal', revenue: 261}, {genre: 'Jazz', revenue: 79}], columns: [{field: 'genre'}, {field: 'revenue'}]},
  ],
  current_user: null,
  runtime: {version: 11, ui_version: 1},
  ...extra,
});
const APP = (title = 'Sales overview', extraHeader = '') => `
function App(){
  const data=useArtifactData(), t=vizById("${TREND}"), r=vizById("${RANK}")
  if(!data || !t || !r) return <LoadingSpinner/>
  return <UI.Dashboard title="${title}" ${extraHeader}>
    <UI.Grid cols="2:1">
      <UI.Panel title="Monthly revenue" viz={t}><TrendChart viz={t} x="month" y={["rock","latin","jazz"]}/></UI.Panel>
      <UI.Panel title="Revenue by genre" viz={r}><RankChart viz={r} label="genre" value="revenue"/></UI.Panel>
    </UI.Grid>
  </UI.Dashboard>
}
ReactDOM.createRoot(document.getElementById('root')).render(<App/>)`;
const page = (head, app = APP()) => `<script type="text/babel">\n${head}\n${app}\n</script>`;
const brand = (b) => `setBrand(${JSON.stringify(b)})`;
const GOLD = {accent: '#c9a46b', mode: 'dark', background: '#0b0b0d', radius: 'round', font: 'heebo', headingFont: 'frank-ruhl-libre'};

// --- harness ---------------------------------------------------------------
const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://x');
  if (url.pathname.startsWith('/libs/')) {
    const file = path.join(libs.pathname, decodeURIComponent(url.pathname.slice('/libs/'.length)));
    if (file.startsWith(libs.pathname) && fs.existsSync(file) && fs.statSync(file).isFile()) {
      const type = {'.js': 'text/javascript', '.css': 'text/css', '.woff2': 'font/woff2'}[path.extname(file)] || 'application/octet-stream';
      res.writeHead(200, {'Content-Type': type, 'Access-Control-Allow-Origin': '*'});
      return fs.createReadStream(file).pipe(res);
    }
  }
  res.writeHead(200, {'Content-Type': 'text/html'}); res.end('<html><body></body></html>');
});
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const origin = `http://127.0.0.1:${server.address().port}`;

const browser = await chromium.launch({headless: true, executablePath: CHROME_PATH});
let passed = 0;

async function render(name, code, {data = DATA(), colorMode = 'light', after} = {}) {
  const tab = await browser.newPage({viewport: {width: 1200, height: 760}});
  await tab.goto(origin + '/');
  await tab.addScriptTag({content: 'window.exports={};' + compiled});
  await tab.evaluate(({code, data, colorMode}) => {
    window.__msgs = [];
    window.addEventListener('message', (e) => { if (e.data && typeof e.data.type === 'string') window.__msgs.push(e.data.type + (e.data.payload && e.data.payload.message ? ': ' + e.data.payload.message : '')); });
    const f = document.createElement('iframe');
    f.sandbox = 'allow-scripts';
    f.style.cssText = 'width:1200px;height:760px;border:0';
    document.body.style.margin = '0';
    f.srcdoc = exports.buildArtifactIframeHtml({data, code, colorMode});
    document.body.appendChild(f);
  }, {code, data, colorMode});
  await tab.waitForFunction(() => window.__msgs.some(m => m.startsWith('ARTIFACT_READY') || m.startsWith('ARTIFACT_ERROR')), null, {timeout: 30000});
  const msgs = await tab.evaluate(() => window.__msgs.filter(m => m.startsWith('ARTIFACT_')));
  assert.deepEqual(msgs, ['ARTIFACT_READY'], `[${name}] rendered without errors: ${msgs}`);
  const frame = tab.frames().find(f => f.parentFrame());
  await frame.waitForSelector('h1', {timeout: 15000}).catch(async (e) => {
    // Say what the page shows instead, which is usually the runtime's own error.
    const shown = await frame.evaluate(() => document.body.innerText.slice(0, 400)).catch(() => '');
    throw new Error(`[${name}] no heading was drawn. The page shows: ${JSON.stringify(shown)}`, {cause: e});
  });
  // The script ran: React drew into #root. (A page whose code is not inside a
  // script tag is shown as text, headings and all.)
  assert.ok(await frame.evaluate(() => !/ReactDOM\.createRoot/.test(document.body.innerText)), `[${name}] the page's script ran`);
  if (after) await after(tab, frame);
  await frame.evaluate(() => document.fonts.ready);
  await tab.waitForTimeout(700);
  const facts = await frame.evaluate(() => {
    const cs = getComputedStyle(document.documentElement);
    const v = n => cs.getPropertyValue(n).trim();
    const logos = [...document.querySelectorAll('[data-bow-org-logo]')];
    const h1 = document.querySelector('h1');
    return {
      brand: window.__bowBrand || null,
      theme: document.documentElement.getAttribute('data-bow-theme'),
      dark: document.documentElement.classList.contains('dark'),
      bg: v('--bow-bg'), surface: v('--bow-surface'), line: v('--bow-line'), ink: v('--bow-ink'),
      accent: v('--bow-accent'), accentInk: v('--bow-accent-ink'),
      chart: [1, 2, 3, 4, 5, 6, 7, 8].map(i => v(`--bow-chart-${i}`)),
      radiusLg: v('--bow-radius-lg'),
      fontBody: v('--bow-font-body'), fontDisplay: v('--bow-font-display'),
      headingFont: h1 ? getComputedStyle(h1).fontFamily : '',
      bodyFont: getComputedStyle(document.body).fontFamily,
      loaded: [...document.fonts].filter(f => f.status === 'loaded').map(f => `${f.family.replace(/["']/g, '')}|${/U\+0?590/i.test(f.unicodeRange) ? 'hebrew' : 'latin'}`),
      logos: logos.map(l => ({placement: l.getAttribute('data-bow-org-logo'), tone: l.getAttribute('data-logo-tone'), plate: l.getAttribute('data-logo-plate'), shown: getComputedStyle(l).opacity === '1', background: getComputedStyle(l).backgroundColor, inHeader: !!l.closest('header')})),
      canvases: document.querySelectorAll('canvas').length,
    };
  });
  if (shotsDir) await tab.screenshot({path: path.join(shotsDir, name.replace(/[^a-z0-9]+/gi, '-').toLowerCase() + '.png')});
  await tab.close();
  return facts;
}
const rgb = hex => [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16));
const lum = hex => { const c = v => { v /= 255; return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }; const [r, g, b] = rgb(hex); return 0.2126 * c(r) + 0.7152 * c(g) + 0.0722 * c(b); };
const contrast = (a, b) => (Math.max(lum(a), lum(b)) + 0.05) / (Math.min(lum(a), lum(b)) + 0.05);
const distance = (a, b) => rgb(a).reduce((n, v, i) => n + Math.abs(v - rgb(b)[i]), 0);
const ok = (name) => { passed++; console.log(`PASS: ${name}`); };

try {
  // 1. No line, no change. This is every dashboard that exists today.
  const plain = await render('no brand slate', page('setTheme("slate")'));
  assert.equal(plain.brand, null);
  assert.equal(plain.accent, '#2f4f9e', 'slate keeps its own accent');
  assert.equal(plain.chart[0], '#2f4f9e');
  assert.equal(plain.dark, false);
  assert.deepEqual(plain.logos, [], 'no logo without a brand');
  assert.match(plain.fontDisplay, /Outfit/);
  ok('a page without setBrand is drawn as its theme says');

  // 2. The brand decides the look.
  const gold = await render('gold dark', page(brand(GOLD) + '\nsetTheme("slate")'));
  assert.equal(gold.dark, true, 'the brand fixes the dark appearance');
  assert.equal(gold.bg, '#0b0b0d', 'the page is the organization\'s colour');
  assert.equal(gold.accent, '#c9a46b');
  assert.equal(gold.chart[0], '#c9a46b', 'the lead series is the accent');
  assert.equal(gold.radiusLg, '24px', 'round corners');
  assert.match(gold.fontBody, /Heebo/);
  assert.match(gold.fontDisplay, /Frank Ruhl Libre/);
  assert.match(gold.headingFont, /Frank Ruhl Libre/);
  assert.match(gold.bodyFont, /Heebo/);
  assert.ok(lum(gold.surface) > lum(gold.bg), 'cards sit above the page');
  assert.ok(lum(gold.line) > lum(gold.surface), 'and borders above cards');
  assert.ok(contrast(gold.ink, gold.bg) >= 12, `text on the page: ${contrast(gold.ink, gold.bg).toFixed(1)}`);
  assert.ok(gold.canvases >= 2, 'both charts drew');
  ok('the brand decides accent, page, corners and faces');

  // 3. Whichever call comes first.
  const reversed = await render('gold reversed', page('setTheme("slate")\n' + brand(GOLD)));
  for (const k of ['dark', 'bg', 'accent', 'radiusLg', 'fontBody', 'fontDisplay']) assert.deepEqual(reversed[k], gold[k], `same ${k} in either order`);
  assert.deepEqual(reversed.chart, gold.chart);
  // And with no setTheme at all, over the default theme.
  const bare = await render('gold no settheme', page(brand(GOLD)));
  assert.equal(bare.accent, '#c9a46b'); assert.equal(bare.bg, '#0b0b0d'); assert.equal(bare.dark, true);
  ok('setBrand and setTheme can come in either order, or setTheme not at all');

  // 4. The chart palette: accent first, and no second colour that reads as it.
  // Eight series get eight colours, as they did before the brand: a palette
  // that came up short would hand two series the same one.
  const tealLight = await render('teal light eight series', page(brand({ accent: '#0f766e', mode: 'light' }) + '\nsetTheme("ledger")'));
  for (const [label, facts] of [['gold on slate', gold], ['teal on ledger', tealLight]]) {
    const series = facts.chart.filter(Boolean);
    assert.equal(series.length, 8, `${label}: the palette keeps its eight colours`);
    assert.equal(new Set(series).size, 8, `${label}: no two series share a colour (${series.join(' ')})`);
    for (let i = 1; i < series.length; i++) {
      assert.ok(distance(series[i], series[0]) > 90, `${label}: series ${i + 1} (${series[i]}) is too close to the accent`);
    }
  }
  ok('charts lead with the accent and keep distinguishable series');

  // 5. The author wins.
  const author = await render('author override', page(brand(GOLD) + '\nsetTheme("slate",{accent:"#ff0055",radius:"sharp",fontDisplay:BOW_FONTS.playfair})'));
  assert.equal(author.accent, '#ff0055'); assert.equal(author.chart[0], '#ff0055');
  assert.equal(author.radiusLg, '8px');
  assert.match(author.fontDisplay, /Playfair/);
  assert.equal(author.bg, '#0b0b0d', 'what the author did not override stays the brand\'s');
  const light = await render('author light', page(brand(GOLD) + '\nsetTheme("slate",{mode:"light"})'));
  assert.equal(light.dark, false, 'an author can ask for the light appearance');
  ok('overrides passed to setTheme win over the brand');

  // 6. Declining it.
  const declined = await render('declined', page('setBrand(null)\nsetTheme("slate")'));
  assert.equal(declined.brand, null); assert.equal(declined.accent, plain.accent); assert.deepEqual(declined.chart, plain.chart);
  assert.equal(declined.dark, false); assert.deepEqual(declined.logos, []);
  ok('setBrand(null) leaves the theme as it is');

  // 7. A legacy page ignores the line: stored dashboards never change.
  const legacyCode = page(brand({...GOLD, org: ORG}), `function App(){ return <div><h1 id="ran">Legacy</h1><KPICard title="Revenue" value="42"/></div> }\nReactDOM.createRoot(document.getElementById('root')).render(<App/>)`);
  const legacy = await render('legacy', legacyCode, {data: DATA({runtime: {version: 0}, org: {logo: LOGO.light}})});
  assert.equal(legacy.brand, null); assert.equal(legacy.dark, false);
  assert.equal(legacy.accent, '#3b82f6', 'the legacy accent');
  assert.equal(legacy.theme, 'legacy'); assert.deepEqual(legacy.logos, []);
  ok('a legacy page ignores the brand entirely');

  // 8. A fixed light appearance, whatever the host says.
  const TEAL = {accent: '#0f766e', mode: 'light', radius: 'sharp', font: 'rubik'};
  const fixedLight = await render('light on dark host', page(brand(TEAL) + '\nsetTheme("nocturne")'), {
    colorMode: 'dark',
    after: async (tab, frame) => {
      await tab.evaluate(() => document.querySelector('iframe').contentWindow.postMessage({type: 'ARTIFACT_SET_COLOR_MODE', mode: 'dark'}, '*'));
      await tab.waitForTimeout(400);
    },
  });
  assert.equal(fixedLight.dark, false, 'stays light under a dark host and a dark-native theme');
  assert.equal(fixedLight.radiusLg, '8px');
  assert.match(fixedLight.fontBody, /Rubik/); assert.match(fixedLight.fontDisplay, /Rubik/);
  assert.ok(contrast(fixedLight.accent, fixedLight.bg) >= 3);
  // "Member's choice": no mode in the brand, so the host decides.
  const follows = await render('follows host', page(brand({accent: '#0f766e'}) + '\nsetTheme("slate")'), {colorMode: 'dark'});
  assert.equal(follows.dark, true);
  ok('a fixed light appearance holds; no fixed appearance follows the host');

  // 9. Any accent stays visible on the ground it is drawn on.
  for (const accent of ['#ffffff', '#fef3c7', '#000000', '#111827', '#ffff00', '#7c3aed']) {
    for (const mode of ['light', 'dark']) {
      const f = await render(`accent ${accent} ${mode}`, page(brand({accent, mode}) + '\nsetTheme("slate")'));
      assert.ok(contrast(f.accent, f.bg) >= 3, `${accent} on the ${mode} page: ${contrast(f.accent, f.bg).toFixed(2)}`);
      assert.ok(contrast(f.accent, f.surface) >= 3, `${accent} on a ${mode} card: ${contrast(f.accent, f.surface).toFixed(2)}`);
      assert.ok(contrast(f.accentInk, f.accent) >= 4.5, `text on a ${accent} button (${mode}): ${contrast(f.accentInk, f.accent).toFixed(2)}`);
    }
  }
  ok('an accent that would vanish into the page is moved until it shows');

  // 10. The six faces, in both scripts.
  if (hasBrandFonts) {
    const faces = {'heebo': 'Heebo', 'assistant': 'Assistant', 'rubik': 'Rubik', 'noto-sans-hebrew': 'Noto Sans Hebrew', 'open-sans': 'Open Sans', 'frank-ruhl-libre': 'Frank Ruhl Libre'};
    for (const [key, family] of Object.entries(faces)) {
      const f = await render(`font ${key}`, page(brand({font: key, accent: '#c9a46b'}) + '\nsetTheme("slate")', APP('הכנסות לפי ז׳אנר · Revenue')));
      assert.match(f.fontBody, new RegExp(family)); assert.match(f.fontDisplay, new RegExp(family));
      assert.ok(f.loaded.includes(`${family}|hebrew`), `${family} loaded its Hebrew subset: ${f.loaded}`);
      assert.ok(f.loaded.includes(`${family}|latin`), `${family} loaded its Latin subset: ${f.loaded}`);
    }
    ok('every brand font loads its Hebrew and Latin subsets');
  } else {
    console.log('SKIP: brand fonts not vendored (scripts/download-vendor-libs.sh)');
  }
  // A font key the runtime does not know changes nothing.
  const unknown = await render('unknown font', page(brand({font: 'comic-sans', headingFont: '"; } body { display:none'}) + '\nsetTheme("slate")'));
  assert.equal(unknown.fontBody, plain.fontBody); assert.equal(unknown.fontDisplay, plain.fontDisplay);
  ok('an unknown font key is ignored');

  // 11. The logo: once, in the header, on a plate only when it needs one.
  const logoCase = async (name, logo, mode) => render(name, page(brand({accent: '#c9a46b', mode, org: ORG}) + '\nsetTheme("slate")'), {data: DATA({org: {logo}})});
  const cases = [
    ['light logo on dark page', LOGO.light, 'dark', 'light', 'false'],
    ['light logo on light page', LOGO.light, 'light', 'light', 'true'],
    ['dark logo on dark page', LOGO.dark, 'dark', 'dark', 'true'],
    ['dark logo on light page', LOGO.dark, 'light', 'dark', 'false'],
    ['coloured logo on light page', LOGO.mid, 'light', 'mixed', 'false'],
    ['coloured logo on dark page', LOGO.mid, 'dark', 'mixed', 'false'],
  ];
  for (const [name, logo, mode, tone, plate] of cases) {
    const f = await logoCase(name, logo, mode);
    assert.equal(f.logos.length, 1, `${name}: exactly one logo`);
    const l = f.logos[0];
    assert.equal(l.placement, 'auto'); assert.ok(l.inHeader, `${name}: in the page header`); assert.ok(l.shown, `${name}: visible`);
    assert.equal(l.tone, tone, `${name}: tone`);
    assert.equal(l.plate, plate, `${name}: plate`);
    // A plate is the opposite of the logo, or it hides it as well as the page did.
    if (plate === 'true') assert.equal(l.background, tone === 'light' ? 'rgb(22, 22, 26)' : 'rgb(255, 255, 255)', `${name}: the plate contrasts with the logo`);
    else assert.equal(l.background, 'rgba(0, 0, 0, 0)', `${name}: no plate`);
  }
  ok('the logo gets a contrasting plate exactly when it would vanish');

  const placed = await render('placed logo', page(brand({org: ORG}) + '\nsetTheme("slate")', APP('Sales overview', 'actions={<OrgLogo height={36}/>}')), {data: DATA({org: {logo: LOGO.mid}})});
  assert.equal(placed.logos.length, 1, 'an author-placed logo replaces the automatic one');
  assert.equal(placed.logos[0].placement, 'placed');
  const opted = await render('logo off', page(brand({org: ORG, logo: false}) + '\nsetTheme("slate")'), {data: DATA({org: {logo: LOGO.mid}})});
  assert.deepEqual(opted.logos, [], 'logo: false shows none');
  const none = await render('no logo data', page(brand({accent: '#c9a46b'}) + '\nsetTheme("slate")'), {data: DATA({org: {logo: LOGO.mid}})});
  assert.equal(none.logos.length, 1, 'a host that hands over a logo is shown it (offline renders carry no org id lookup)');
  const broken = await render('broken logo', page(brand({org: ORG}) + '\nsetTheme("slate")'), {data: DATA({org: {logo: 'data:image/png;base64,AAAA'}})});
  assert.ok(broken.logos.every(l => !l.shown), 'an image that cannot be decoded is not shown');
  ok('one logo: an author-placed one replaces it, logo:false removes it, a broken image shows nothing');

  // 12. Pages built with the older header component get it too.
  const legacyHeader = page(brand({accent: '#c9a46b', mode: 'dark', org: ORG}) + '\nsetTheme("ledger")', `function App(){ return <div className="p-8"><PageHeader title="Quarterly review" subtitle="FY26"/><KPICard title="Revenue" value="42"/></div> }\nReactDOM.createRoot(document.getElementById('root')).render(<App/>)`);
  const ph = await render('pageheader', legacyHeader, {data: DATA({runtime: {version: 11}, org: {logo: LOGO.light}})});
  assert.equal(ph.logos.length, 1); assert.ok(ph.logos[0].inHeader);
  assert.equal(ph.accent, '#c9a46b');
  ok('PageHeader places the logo as UI.Dashboard does');

  console.log(`artifactBrand: OK (${passed} groups)`);
} finally {
  await browser.close();
  server.close();
}
