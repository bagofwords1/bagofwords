// Draw the demo brand used by the organization-branding feedback loop: a
// made-up company, "Goji Holdings". Nothing here is a real company's mark or
// photograph — the logo is lettering and the skyline is generated from a
// seeded random walk, so both can live in the repository.
//
//   node tools/agent/branding_fixtures.mjs <out-dir>
//
// Writes logo.png (transparent, for a dark page) and skyline.jpg. They are
// generated on demand and not committed: tools/agent/branding_ui.mjs runs
// this itself, into its own output directory.
import { createRequire } from 'node:module';
import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const requireFromFrontend = createRequire(new URL('../../frontend/package.json', import.meta.url));
const { chromium } = requireFromFrontend('@playwright/test');

const outDir = process.argv[2];
if (!outDir) {
  console.error('usage: node branding_fixtures.mjs <out-dir>');
  process.exit(2);
}
mkdirSync(outDir, { recursive: true });

// A small deterministic generator, so the picture is the same on every run.
let seed = 20261218;
const rand = () => {
  seed = (seed * 1664525 + 1013904223) >>> 0;
  return seed / 4294967296;
};

const W = 2400;
const H = 900;
const HORIZON = 600;

function tower(x, width, height, shade) {
  const top = H - height;
  let out = `<rect x="${x}" y="${top}" width="${width}" height="${height}" fill="rgb(${shade},${shade},${shade + 3})"/>`;
  // Lit windows: a grid with most cells dark.
  const cols = Math.max(2, Math.floor(width / 9));
  const rows = Math.floor(height / 11);
  for (let r = 1; r < rows; r++) {
    for (let c = 0; c < cols; c++) {
      if (rand() > 0.22) continue;
      const light = 120 + Math.floor(rand() * 110);
      const wx = x + 3 + c * ((width - 6) / cols);
      const wy = top + r * 11;
      out += `<rect x="${wx.toFixed(1)}" y="${wy}" width="${Math.max(2, (width - 6) / cols - 3).toFixed(1)}" height="5" fill="rgb(${light},${light},${light})" opacity="${(0.35 + rand() * 0.6).toFixed(2)}"/>`;
    }
  }
  return out;
}

function skylineSvg() {
  let far = '';
  for (let x = 0; x < W;) {
    const width = 26 + Math.floor(rand() * 60);
    far += tower(x, width, 250 + Math.floor(rand() * 130), 22 + Math.floor(rand() * 10));
    x += width + Math.floor(rand() * 14);
  }
  let near = '';
  // Two tall towers off-centre, as a skyline has, plus a low foreground.
  near += tower(210, 120, 640, 30);
  near += tower(360, 96, 560, 26);
  near += tower(1880, 150, 720, 32);
  for (let x = 0; x < W;) {
    const width = 40 + Math.floor(rand() * 90);
    near += tower(x, width, 90 + Math.floor(rand() * 150), 14 + Math.floor(rand() * 8));
    x += width + Math.floor(rand() * 30);
  }
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">
  <defs>
    <linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#0b0b0d"/><stop offset="0.55" stop-color="#1b1c20"/><stop offset="1" stop-color="#3a3b40"/>
    </linearGradient>
    <radialGradient id="glow" cx="0.62" cy="0.66" r="0.35">
      <stop offset="0" stop-color="#d8d8dc" stop-opacity="0.55"/><stop offset="1" stop-color="#d8d8dc" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="sea" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#4a4b50"/><stop offset="1" stop-color="#15161a"/>
    </linearGradient>
  </defs>
  <rect width="${W}" height="${H}" fill="url(#sky)"/>
  <rect width="${W}" height="${H}" fill="url(#glow)"/>
  <rect y="${HORIZON}" width="${W}" height="${H - HORIZON}" fill="url(#sea)"/>
  <rect x="1380" y="${HORIZON}" width="220" height="60" fill="#e8e8ec" opacity="0.18"/>
  ${far}
  ${near}
</svg>`;
}

const logoHtml = `<!doctype html><html><body style="margin:0;background:transparent">
<div id="logo" style="display:inline-flex;flex-direction:column;align-items:center;padding:10px 22px 12px;color:#f5f5f4;font-family:Georgia,'Times New Roman',serif">
  <div style="font-size:92px;font-style:italic;font-weight:400;letter-spacing:-2px;line-height:1">
    Goji<span style="display:inline-block;width:14px;height:14px;border-radius:50%;background:#c9a46b;margin-left:6px"></span>
  </div>
  <div style="font-family:Arial,Helvetica,sans-serif;font-size:20px;letter-spacing:9px;margin-top:6px;color:#d6d3d1">HOLDINGS</div>
</div></body></html>`;

const browser = await chromium.launch({ executablePath: process.env.PW_CHROMIUM || '/opt/pw-browsers/chromium' });
const page = await browser.newPage({ viewport: { width: W, height: H } });

await page.setContent(`<body style="margin:0">${skylineSvg()}</body>`);
writeFileSync(join(outDir, 'skyline.jpg'), await page.screenshot({ type: 'jpeg', quality: 82, clip: { x: 0, y: 0, width: W, height: H } }));

await page.setContent(logoHtml);
writeFileSync(join(outDir, 'logo.png'), await page.locator('#logo').screenshot({ omitBackground: true }));

await browser.close();
console.log(`wrote ${join(outDir, 'skyline.jpg')} and ${join(outDir, 'logo.png')}`);
