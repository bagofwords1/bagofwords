// Run after test_artifact_legacy_parity.py. Only use synthetic test output.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { gunzipSync } from 'node:zlib';
import ts from 'typescript';
import { chromium } from 'playwright';
import { CHROME_PATH } from '../unit/support/chromium.mjs';

const [dir, start = '0', end = '45'] = process.argv.slice(2);
assert.ok(
  dir && Number.isInteger(+start) && Number.isInteger(+end) && +start >= 0 && +end > +start && +end <= 45,
  'Expected fixture directory and optionally a nonempty [start, end) within 0..45',
);
const root = new URL('../../', import.meta.url);
const file = (name) => path.join(dir, name);
const fresh = process.env.BOW_FRESH_EDITS === '1';
const widths = [1440, 768, 390];
const browser = await chromium.launch({ executablePath: CHROME_PATH, args: ['--disable-gpu-rasterization'] });
const context = await browser.newContext({ reducedMotion: 'reduce', serviceWorkers: 'block' });
const read = (ref, name) =>
  ref === 'working'
    ? fs.readFileSync(new URL(name, root))
    : execFileSync('git', ['show', ref + ':frontend/' + name], { cwd: root });
const refs = [process.env.PARITY_MAIN || 'main', process.env.PARITY_BASE || 'HEAD', 'working'];
if (process.env.PARITY_MERGED_GLOBALS) refs.push('integrated');
const hosts = [];

async function host(ref) {
  const page = await context.newPage();
  const errors = [];
  page.setDefaultTimeout(8000);
  page.on('pageerror', (err) => errors.push(err.message));
  page.on('console', (msg) => {
    if (msg.type() === 'error') errors.push(msg.text());
  });
  const globals =
    ref === 'integrated'
      ? fs.readFileSync(process.env.PARITY_MERGED_GLOBALS)
      : read(ref, 'public/libs/artifact-globals.js');
  const compiled = ts.transpileModule(
    String(read(ref === 'integrated' ? 'working' : ref, 'utils/artifactIframe.ts')),
    {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
    },
  ).outputText;
  await page.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.origin === 'http://parity.test') {
      if (url.pathname === '/')
        return route.fulfill({ contentType: 'text/html', body: '<!doctype html><body style="margin:0">' });
      if (url.pathname.startsWith('/libs/')) {
        const headers = { 'Access-Control-Allow-Origin': '*' };
        if (url.pathname === '/libs/artifact-globals.js')
          return route.fulfill({ headers, body: globals, contentType: 'text/javascript' });
        return route.fulfill({ headers, path: new URL('public' + url.pathname, root).pathname });
      }
    }
    errors.push('Unexpected network request');
    return route.abort();
  });
  await page.goto('http://parity.test/');
  await page.addScriptTag({ content: 'window.exports={};' + compiled });
  return { page, errors, ref };
}

async function settle(frame, view) {
  await frame.locator('#count').waitFor();
  if (view < 6) await frame.locator('section canvas').first().waitFor();
  if (view === 7) await frame.getByText('P0001', { exact: true }).first().waitFor();
  await frame.evaluate(async () => {
    await document.fonts.ready;
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
}

async function mount(h, t, edited) {
  const { page } = h;
  await page.setViewportSize({ width: widths[0], height: 900 });
  await page.evaluate(
    ({ code, data }) => {
      const iframe = document.createElement('iframe');
      iframe.sandbox = 'allow-scripts';
      iframe.style.cssText = 'display:block;border:0;width:100vw;height:900px';
      // ECharts caches the first text measurement even across resizes.
      // Start the synthetic App only after the body font has loaded.
      const mountLine = 'ReactDOM.createRoot(document.getElementById("root")).render(<App/>);';
      if (!code.includes(mountLine)) throw Error('Missing synthetic mount');
      const ready =
        'document.fonts.load("12px "+getComputedStyle(document.body).fontFamily).then(()=>{' +
        mountLine +
        '});';
      iframe.srcdoc = exports.buildArtifactIframeHtml({
        code: code.replace(mountLine, ready),
        data,
        fixtureMode: true,
      });
      document.body.replaceChildren(iframe);
    },
    { code: edited ? t.after : t.before, data: t.data },
  );
  const frame = page.frames()[1];
  await settle(frame, t.view);
  // The table toolbar and sort icons transition on hover. Reset the pointer
  // left by the preceding interaction before measuring the next dashboard.
  await page.mouse.move(0, 0);
  await frame.addStyleTag({ content: '* { transition: none !important; animation: none !important; }' });
  assert.equal(await frame.evaluate(() => typeof window.UI), 'undefined');
  return frame;
}

async function verify(frame, t, edited) {
  const [primary, secondary] = t.data.visualizations;
  const goal = secondary.rows[0].goal;
  const change = edited ? t.edit : -1;
  const check = async (rows) => {
    const values = rows.filter((r) => r.amount !== null);
    const sum = values.reduce((n, r) => n + r.amount, 0);
    const result = change === 4 ? sum / values.length : sum;
    await frame.waitForFunction(
      (n) => document.querySelector('#count').textContent === n + ' periods',
      rows.length,
    );
    assert.equal(Number(await frame.locator('#result').textContent()), result);
    assert.equal(Number(await frame.locator('#goal').textContent()), goal);
    if (change === 1) assert.equal(Number(await frame.locator('#gap').textContent()), sum - goal);
    if (t.view < 6) {
      const expected = rows.slice(0, 12).map((r) => r.amount);
      await frame.waitForFunction((want) => {
        const el = document.querySelector('section [_echarts_instance_]');
        const chart = el && window.echarts.getInstanceByDom(el);
        const actual = chart
          ?.getOption()
          .series[0].data.map((x) => (x && typeof x === 'object' ? x.value : x));
        return JSON.stringify(actual) === JSON.stringify(want);
      }, expected);
    } else if (t.view === 6) {
      const heights = await frame
        .locator('section svg rect')
        .evaluateAll((bars) => bars.map((b) => Number(b.getAttribute('height'))));
      assert.deepEqual(
        heights,
        rows.slice(0, 12).map((r) => r.amount ?? 0),
      );
    } else {
      const labels = await frame.locator('section tbody tr td:first-child').allTextContents();
      assert.ok(labels.length > 0);
      assert.deepEqual(
        labels.map((s) => s.trim()),
        rows.slice(0, labels.length).map((r) => r.period),
      );
    }
  };
  assert.equal(
    await frame.locator('main').evaluate((el) => getComputedStyle(el).color),
    change === 0 ? 'rgb(148, 78, 52)' : 'rgb(35, 100, 116)',
  );
  const gap = await frame.locator('#layout').evaluate((el, reverse) => {
    const header = el.querySelector('header').getBoundingClientRect();
    const section = el.querySelector('section').getBoundingClientRect();
    return reverse ? header.top - section.bottom : section.top - header.bottom;
  }, change === 2);
  assert.ok(Math.abs(gap - 12) < 1, 'Unexpected section order or spacing: ' + gap);
  if (change === 1) {
    await frame.locator('aside#gap, aside #gap').waitFor();
    if (!/gap/i.test(await frame.locator('aside').innerText())) console.log('ADVISORY missing Gap label');
  }
  await check(primary.rows);
  await frame.locator('#period').click();
  const short = primary.rows.slice(0, 6);
  await check(short);
  if (change === 3) {
    const button = frame.locator('button#positive');
    if (!/positive only/i.test(await button.innerText())) console.log('ADVISORY toggle wording');
    if (!(await frame.locator('nav #positive').count())) console.log('ADVISORY toggle outside navigation');
    await button.click();
    const positive = short.filter((r) => r.amount > 0);
    await check(positive);
    await frame.locator('#details').click();
    assert.equal(await frame.locator('#detail').textContent(), positive[0].period);
    await frame.locator('#details').click();
    await frame.locator('#period').click();
    await check(primary.rows.filter((r) => r.amount > 0));
    await frame.locator('#period').click();
    await check(positive);
    await frame.locator('#positive').click();
    await check(short);
  }
  await frame.locator('#details').click();
  assert.equal(await frame.locator('#detail').textContent(), short[0].period);
  await frame.locator('#details').click();
  await frame.locator('#detail').waitFor({ state: 'detached' });
  await frame.locator('#period').click();
  await check(primary.rows);
}

async function capture(host, frame, t, i, phase) {
  const shots = [];
  for (const width of widths) {
    await host.page.setViewportSize({ width, height: 900 });
    await frame.waitForFunction((w) => innerWidth === w, width);
    await settle(frame, t.view);
    assert.ok(
      await frame.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),
      'horizontal overflow at ' + width,
    );
    const capture = () => host.page.screenshot({ animations: 'disabled' });
    let shot = await capture();
    if (t.view === 7) {
      // Require stable paint in the virtualized table before comparing refs.
      let stable = false;
      for (let n = 0; n < 4 && !stable; n++) {
        const next = await capture();
        stable = next.equals(shot);
        shot = next;
      }
      assert.ok(stable, 'table did not settle');
    }
    fs.writeFileSync(file([i, phase, width].join('-') + '.png'), shot);
    shots.push(shot);
  }
  return shots;
}

// Chromium can round antialiased table corners a single RGB level
// differently between otherwise identical captures. Keep the raw PNGs and
// report every exception. A shifted glyph or a changed fill must still fail.
async function compareTable(page, a, b, label) {
  const delta = await page.evaluate(
    async (sources) => {
      const [left, right] = await Promise.all(
        sources.map(async (src) => {
          const img = new Image();
          img.src = 'data:image/png;base64,' + src;
          await img.decode();
          const canvas = document.createElement('canvas');
          canvas.width = img.width;
          canvas.height = img.height;
          const ctx = canvas.getContext('2d');
          ctx.drawImage(img, 0, 0);
          return ctx.getImageData(0, 0, img.width, img.height);
        }),
      );
      if (left.width !== right.width || left.height !== right.height) throw Error('size mismatch');
      let max = 0,
        changed = 0;
      for (let i = 0; i < left.data.length; i += 4) {
        let pixel = 0;
        for (let c = 0; c < 4; c++) pixel = Math.max(pixel, Math.abs(left.data[i + c] - right.data[i + c]));
        if (pixel) changed++;
        max = Math.max(max, pixel);
      }
      return { max, changed };
    },
    [a.toString('base64'), b.toString('base64')],
  );
  console.log('Pixel difference', label, delta);
  assert.ok(delta.max <= 1 && delta.changed <= 20, label);
}

async function replay(i) {
  const t = JSON.parse(fs.readFileSync(file(i + '.json')));
  if (!fresh) {
    const frames = await Promise.all(hosts.map((h) => mount(h, t, false)));
    const shots = await Promise.all(
      hosts.map((h, j) => capture(h, frames[j], t, i, h.ref.replaceAll('/', '-'))),
    );
    for (let j = 0; j < hosts.length; j++)
      for (let k = 0; k < widths.length; k++) {
        if (j === 2) continue;
        if (shots[j][k].equals(shots[2][k])) continue;
        const label = i + ' vs ' + hosts[j].ref + ' at ' + widths[k];
        if (t.view !== 7) assert.fail('pixel mismatch ' + label);
        await compareTable(hosts[j].page, shots[j][k], shots[2][k], label);
      }
    await Promise.all(frames.map((f) => verify(f, t, false)));
  }
  const current = hosts.at(fresh ? 0 : 2);
  const edited = await mount(current, t, true);
  await capture(current, edited, t, i, 'edited');
  await verify(edited, t, true);
  const offline = await context.newPage();
  const errors = [];
  offline.on('pageerror', (err) => errors.push(err.message));
  offline.on('console', (msg) => {
    if (msg.type() === 'error') errors.push(msg.text());
  });
  await offline.route('**/*', (r) => {
    errors.push('Network request in offline export');
    return r.abort();
  });
  await offline.setContent(gunzipSync(fs.readFileSync(file(i + '.html.gz'))).toString());
  await settle(offline, t.view);
  await verify(offline, t, true);
  await offline.close();
  assert.deepEqual(errors, []);
  for (const h of hosts) assert.deepEqual(h.errors, []);
  console.log('PASS', i);
}
try {
  context.setDefaultTimeout(8000);
  for (const ref of fresh ? ['working'] : refs) hosts.push(await host(ref));
  for (let i = Number(start); i < Number(end); i++) {
    if (fresh && !fs.existsSync(file(i + '.json'))) {
      console.error('MISSING', i);
      process.exitCode = 1;
      continue;
    }
    try {
      await replay(i);
    } catch (e) {
      console.error(
        'FAIL',
        i,
        e.message,
        hosts.map((h) => h.errors.slice(0, 2)),
      );
      if (!fresh) throw e;
      process.exitCode = 1;
      for (const page of context.pages()) await page.close();
      hosts[0] = await host('working');
    }
  }
} finally {
  await browser.close();
}
