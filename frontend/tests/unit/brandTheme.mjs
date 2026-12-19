// Organization branding: the colour maths and the stylesheet it produces
// (utils/brandTheme.ts). What is promised here is what makes it safe to let
// an organization pick *any* colour: the pairings the app relies on stay
// readable, and nothing the organization typed reaches the stylesheet as
// text.
//
// Run: cd frontend && node --test tests/unit/brandTheme.mjs
import assert from 'node:assert/strict'
import { test } from 'node:test'

import {
  BACKGROUND_MIN_CONTRAST,
  DEFAULT_BRAND_THEME,
  STEPS,
  STOCK_DARK_PAGE,
  accentRamp,
  buildBrandTheme,
  contrast,
  hexToRgb,
  isDefaultBrandTheme,
  isHexColor,
  localized,
  luminance,
  neutralRamp,
  rgbToHex,
  safeBackgroundUrl,
} from '../../utils/brandTheme.ts'
import { BRAND_PRESETS, applyBrandPreset, matchingBrandPreset } from '../../utils/brandPresets.ts'
import { BRAND_FONTS } from '../../utils/brandFonts.ts'

const WHITE = [255, 255, 255]
const FONTS = [
  { key: 'heebo', label: 'Heebo', family: 'Heebo Variable' },
  { key: 'frank-ruhl-libre', label: 'Frank Ruhl Libre', family: 'Frank Ruhl Libre Variable', serif: true },
]
const theme = (over = {}) => ({ ...DEFAULT_BRAND_THEME, ...over, home: { ...DEFAULT_BRAND_THEME.home, ...(over.home || {}) } })

// A spread of hues, saturations and lightnesses, including the ones that
// break naive ramps: yellow and lime (very bright), navy (very dark), greys.
const SEEDS = [
  '#c9a46b', '#2563eb', '#ffff00', '#00ff88', '#ff0066', '#7c3aed', '#0f766e', '#f97316',
  '#e11d48', '#84cc16', '#06b6d4', '#000080', '#808080', '#000000', '#ffffff', '#fef3c7',
]
const PAGES = [STOCK_DARK_PAGE, [11, 11, 13], [0, 0, 0], [54, 54, 54]]

test('WCAG contrast matches the reference values', () => {
  assert.equal(contrast(WHITE, [0, 0, 0]), 21)
  assert.ok(Math.abs(contrast(hexToRgb('#767676'), WHITE) - 4.54) < 0.01)
  assert.equal(luminance(WHITE), 1)
})

test('hex parsing accepts exactly #rrggbb', () => {
  for (const ok of ['#000000', '#FFFFFF', '#c9a46b']) assert.ok(isHexColor(ok), ok)
  for (const bad of ['c9a46b', '#fff', '#c9a46', '#c9a46bb', '#gggggg', 'red', '', null, 7, '#c9a46b;}body{display:none']) {
    assert.ok(!isHexColor(bad), String(bad))
  }
  assert.equal(rgbToHex(hexToRgb('#c9a46b')), '#c9a46b')
})

test('every accent ramp keeps the pairings the app relies on', () => {
  for (const seed of SEEDS) {
    for (const page of PAGES) {
      const ramp = accentRamp(seed, page)
      const label = `${seed} on ${rgbToHex(page)}`
      // Solid buttons and links in the light appearance.
      assert.ok(contrast(ramp['600'], WHITE) >= 4.5, `${label}: 600 vs white ${contrast(ramp['600'], WHITE).toFixed(2)}`)
      // No worse than stock blue-500 (3.68:1) where 500 is used as text.
      assert.ok(contrast(ramp['500'], WHITE) >= 3.6, `${label}: 500 vs white`)
      // Links and solid buttons in the dark appearance.
      assert.ok(contrast(ramp['400'], page) >= 4.5, `${label}: 400 vs page ${contrast(ramp['400'], page).toFixed(2)}`)
      // A ramp: each step no lighter than the one before it.
      const lums = STEPS.map(step => luminance(ramp[step]))
      for (let i = 1; i < lums.length; i++) assert.ok(lums[i] <= lums[i - 1] + 1e-9, `${label}: ${STEPS[i]} is lighter than ${STEPS[i - 1]}`)
      for (const step of STEPS) for (const v of ramp[step]) assert.ok(Number.isInteger(v) && v >= 0 && v <= 255, `${label}: ${step}`)
    }
  }
})

test('an accent ramp keeps the hue of its seed and a grey seed stays grey', () => {
  const gold = accentRamp('#c9a46b')
  // Warm: red above green above blue, at every saturated step.
  for (const step of ['300', '400', '500', '600', '700']) {
    const [r, g, b] = gold[step]
    assert.ok(r > g && g > b, `gold ${step}: ${gold[step]}`)
  }
  for (const seed of ['#808080', '#000000', '#ffffff']) {
    for (const step of STEPS) {
      const [r, g, b] = accentRamp(seed)[step]
      assert.ok(Math.max(r, g, b) - Math.min(r, g, b) <= 2, `${seed} ${step} is tinted`)
    }
  }
})

test('the pale accent steps stay tints, whatever the hue', () => {
  // `bg-blue-50` is a background; a vivid yellow or teal must not turn it loud.
  for (const seed of SEEDS) {
    const [r, g, b] = accentRamp(seed)['50']
    assert.ok(Math.min(r, g, b) >= 225, `${seed}: 50 is ${rgbToHex([r, g, b])}`)
  }
})

test('a neutral ramp is the page colour at 900 and stays readable', () => {
  // Every dark grey the server accepts, plus tinted pages.
  const pages = ['#000000', '#0b0b0d', '#111827', '#1a0f14', '#10201a', '#2a1a05']
  for (let v = 0; v < 256; v++) {
    const hex = rgbToHex([v, v, v])
    if (contrast(hexToRgb(hex), WHITE) >= BACKGROUND_MIN_CONTRAST) pages.push(hex)
  }
  for (const hex of pages) {
    assert.ok(contrast(hexToRgb(hex), WHITE) >= BACKGROUND_MIN_CONTRAST, `${hex} is not an accepted page`)
    const ramp = neutralRamp(hex)
    const page = ramp['900']
    assert.equal(rgbToHex(page), hex)
    assert.ok(contrast(ramp['50'], page) >= 11, `${hex}: headings`)
    assert.ok(contrast(ramp['200'], page) >= 9, `${hex}: body`)
    assert.ok(contrast(ramp['400'], page) >= 4.5, `${hex}: muted text ${contrast(ramp['400'], page).toFixed(2)}`)
    assert.ok(contrast(ramp['500'], page) >= 3, `${hex}: placeholders ${contrast(ramp['500'], page).toFixed(2)}`)
    // Cards and hover fills are visibly above the page; wells are not above it.
    assert.ok(luminance(ramp['800']) > luminance(page), `${hex}: 800`)
    assert.ok(luminance(ramp['950']) <= luminance(page), `${hex}: 950`)
    const lums = STEPS.map(step => luminance(ramp[step]))
    for (let i = 1; i < lums.length; i++) assert.ok(lums[i] <= lums[i - 1] + 1e-9, `${hex}: ${STEPS[i]}`)
  }
})

test('the default theme produces no stylesheet at all', () => {
  const built = buildBrandTheme(DEFAULT_BRAND_THEME, FONTS)
  assert.deepEqual(built, { css: '', forcedMode: null, fonts: [], headingFont: false })
  assert.deepEqual(buildBrandTheme(null, FONTS), { css: '', forcedMode: null, fonts: [], headingFont: false })
  assert.ok(isDefaultBrandTheme(DEFAULT_BRAND_THEME))
  assert.ok(isDefaultBrandTheme(null))
  for (const over of [{ mode: 'dark' }, { accent: '#c9a46b' }, { radius: 'round' }, { tagline: 'x' }, { font: 'heebo' }, { show_org_name: false }, { apply_to_artifacts: true },
    { home: { greeting: { en: 'hi' } } }, { home: { background_url: '/api/general/background/a.jpg' } }, { home: { background_mirror_rtl: true } }]) {
    assert.ok(!isDefaultBrandTheme(theme(over)), JSON.stringify(over))
  }
})

test('a fixed appearance is reported even when it changes no colour', () => {
  assert.equal(buildBrandTheme(theme({ mode: 'light' }), FONTS).forcedMode, 'light')
  assert.equal(buildBrandTheme(theme({ mode: 'dark' }), FONTS).forcedMode, 'dark')
  assert.equal(buildBrandTheme(theme({ mode: 'dark' }), FONTS).css, '')
  assert.equal(buildBrandTheme(theme({ mode: 'system', accent: '#c9a46b' }), FONTS).forcedMode, null)
})

test('an accent alone restyles both appearances and leaves the greys alone', () => {
  const { css } = buildBrandTheme(theme({ accent: '#c9a46b' }), FONTS)
  for (const step of STEPS) assert.match(css, new RegExp(`--bow-accent-${step}:\\d+ \\d+ \\d+`))
  assert.match(css, /:root\[data-bow-brand\]\{/)
  assert.match(css, /:root\[data-bow-brand\]\.dark\{--bow-accent-rgb:/)
  assert.ok(!css.includes('--color-gray-'), 'greys must not change without a page colour')
  assert.ok(!css.includes('--bow-bg-rgb'))
})

test('a page colour applies only to the dark appearance, and only when readable', () => {
  const dark = buildBrandTheme(theme({ mode: 'dark', background: '#0b0b0d' }), FONTS).css
  assert.match(dark, /:root\[data-bow-brand\]\.dark\{[^}]*--color-gray-900:11 11 13/)
  assert.match(dark, /--bow-bg-rgb:11 11 13/)
  // Outside the `.dark` block there is nothing: the light appearance is stock.
  assert.ok(!dark.split(':root[data-bow-brand].dark')[0].includes('--color-gray-'))

  for (const refused of [
    theme({ mode: 'light', background: '#0b0b0d' }),
    theme({ mode: 'system', background: '#0b0b0d' }),
    theme({ mode: 'dark', background: '#ffffff' }),
    theme({ mode: 'dark', background: '#808080' }),
    theme({ mode: 'dark', background: 'black' }),
  ]) {
    assert.ok(!buildBrandTheme(refused, FONTS).css.includes('--color-gray-'), JSON.stringify(refused.background))
  }
})

test('fonts and corners come from fixed tables', () => {
  const built = buildBrandTheme(theme({ font: 'heebo', heading_font: 'frank-ruhl-libre', radius: 'round' }), FONTS)
  assert.match(built.css, /--bow-font-sans:"Heebo Variable",-apple-system/)
  assert.match(built.css, /--bow-font-heading:"Frank Ruhl Libre Variable",ui-serif/)
  assert.match(built.css, /--bow-radius-md:10px/)
  assert.deepEqual(built.fonts, ['heebo', 'frank-ruhl-libre'])
  assert.equal(built.headingFont, true)

  const sharp = buildBrandTheme(theme({ radius: 'sharp' }), FONTS).css
  assert.match(sharp, /--bow-radius-md:2px/)
  // The same font for both loads once.
  assert.deepEqual(buildBrandTheme(theme({ font: 'heebo', heading_font: 'heebo' }), FONTS).fonts, ['heebo'])
})

test('nothing the organization typed reaches the stylesheet', () => {
  const hostile = '#000;}*{display:none}/*'
  const built = buildBrandTheme(theme({
    mode: 'dark',
    accent: hostile,
    background: 'url(https://evil.example/x)',
    font: '"; } body { background: url(https://evil.example/f) } /*',
    heading_font: 'not-a-font',
    radius: 'calc(1px);}*{color:red',
    tagline: '</style><script>alert(1)</script>',
    home: { greeting: { en: '</style><img src=x onerror=alert(1)>' }, background_url: 'https://evil.example/x.jpg' },
  }), FONTS)
  // Invalid fields are skipped, so only the appearance survives.
  assert.equal(built.css, '')
  assert.equal(built.forcedMode, 'dark')

  // And a valid theme's sheet is made of variable declarations and nothing else.
  const css = buildBrandTheme(theme({ mode: 'dark', accent: '#c9a46b', background: '#0b0b0d', font: 'heebo', heading_font: 'frank-ruhl-libre', radius: 'round', tagline: '</style>' }), FONTS).css
  assert.ok(!/[<>]|url\(|@import|expression|javascript:/i.test(css), css)
  for (const rule of css.split('\n')) {
    assert.match(rule, /^:root\[data-bow-brand\](\.dark)?\{(--[a-z0-9-]+:[^;{}]+;?)+\}$/)
  }
})

test('only a picture this app served is drawn', () => {
  assert.equal(safeBackgroundUrl('/api/general/background/org-bg-0123abcd.jpg'), '/api/general/background/org-bg-0123abcd.jpg')
  for (const bad of [
    'https://evil.example/x.jpg', '//evil.example/x.jpg', '/api/general/background/../../x.jpg',
    '/api/general/background/x.png', '/api/general/background/x.jpg?y=1', '/api/general/background/a b.jpg',
    '/api/general/background/x.jpg");background:url("//evil', 'javascript:alert(1)', '', null, undefined, 5,
  ]) {
    assert.equal(safeBackgroundUrl(bad), null, String(bad))
  }
})

test('home page text falls back from the reader\'s language to English, then to whatever exists', () => {
  const values = { en: 'Hello', he: 'שלום' }
  assert.equal(localized(values, 'he'), 'שלום')
  assert.equal(localized(values, 'en'), 'Hello')
  assert.equal(localized(values, 'fr'), 'Hello')
  assert.equal(localized({ he: 'שלום' }, 'fr'), 'שלום')
  assert.equal(localized({ he: '   ', es: 'Hola' }, 'he'), 'Hola')
  assert.equal(localized({}, 'en'), null)
  assert.equal(localized(undefined, 'en'), null)
  assert.equal(localized({ en: '  ' }, 'en'), null)
})

// --- starter themes ----------------------------------------------------------

test('every starter theme is a theme the server would accept', () => {
  const fontKeys = BRAND_FONTS.map(f => f.key)
  const keys = new Set()
  for (const preset of BRAND_PRESETS) {
    const { look } = preset
    assert.ok(!keys.has(preset.key), `duplicate preset ${preset.key}`)
    keys.add(preset.key)
    assert.ok(['system', 'light', 'dark'].includes(look.mode), preset.key)
    assert.ok(['sharp', 'default', 'round'].includes(look.radius), preset.key)
    if (look.accent) assert.ok(isHexColor(look.accent) && look.accent === look.accent.toLowerCase(), `${preset.key}: accent`)
    if (look.background) {
      assert.ok(isHexColor(look.background), `${preset.key}: background`)
      assert.equal(look.mode, 'dark', `${preset.key}: a page colour needs the dark appearance`)
      assert.ok(contrast(hexToRgb(look.background), WHITE) >= BACKGROUND_MIN_CONTRAST, `${preset.key}: page too light`)
    }
    for (const font of [look.font, look.heading_font]) if (font) assert.ok(fontKeys.includes(font), `${preset.key}: font ${font}`)
  }
  assert.ok(BRAND_PRESETS.length >= 4)
})

test('the Default starter theme is the stock look', () => {
  const draft = theme({ mode: 'dark', accent: '#c9a46b', background: '#0b0b0d', font: 'heebo', heading_font: 'frank-ruhl-libre', radius: 'round' })
  applyBrandPreset(draft, BRAND_PRESETS.find(p => p.key === 'default'))
  assert.ok(isDefaultBrandTheme(draft))
  assert.deepEqual(buildBrandTheme(draft, BRAND_FONTS), { css: '', forcedMode: null, fonts: [], headingFont: false })
})

test('a starter theme changes the look and nothing else', () => {
  for (const preset of BRAND_PRESETS) {
    const draft = theme({
      tagline: 'Acme', show_org_name: false,
      home: { greeting: { en: 'Hello, {name}' }, background_url: '/api/general/background/a.jpg', background_focus: 'right', background_mirror_rtl: true },
    })
    applyBrandPreset(draft, preset)
    for (const field of ['mode', 'accent', 'background', 'font', 'heading_font', 'radius']) assert.equal(draft[field], preset.look[field], `${preset.key}.${field}`)
    assert.equal(draft.tagline, 'Acme')
    assert.equal(draft.show_org_name, false)
    assert.deepEqual(draft.home.greeting, { en: 'Hello, {name}' })
    assert.equal(draft.home.background_url, '/api/general/background/a.jpg')
    assert.equal(draft.home.background_focus, 'right')
    assert.equal(draft.home.background_mirror_rtl, true)
    // And the page can tell which one is in effect.
    assert.equal(matchingBrandPreset(draft)?.key, preset.key)
    // Each one paints without a readability failure of its own.
    const built = buildBrandTheme(draft, BRAND_FONTS)
    assert.equal(built.forcedMode, preset.look.mode === 'system' ? null : preset.look.mode)
  }
})

test('an edited starter theme is no longer that starter theme', () => {
  const draft = theme()
  applyBrandPreset(draft, BRAND_PRESETS.find(p => p.key === 'midnight'))
  draft.accent = '#123456'
  assert.equal(matchingBrandPreset(draft), null)
  // A page colour left in the form under another appearance is not in effect,
  // so it does not stop the stock look from reading as Default.
  assert.equal(matchingBrandPreset(theme({ mode: 'system', background: '#0b0b0d' }))?.key, 'default')
})
