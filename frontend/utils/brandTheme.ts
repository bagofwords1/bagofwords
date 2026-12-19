/*
 * Organization branding: from a few seed values to the CSS variables the app
 * shell already reads.
 *
 * An organization stores data, not CSS (backend/app/schemas/org_theme_schema.py):
 * an appearance, an accent colour, optionally a dark page colour, a font, a
 * corner style. Everything here is pure — a theme in, a stylesheet string out
 * — so the same function serves the live app, the settings page's preview and
 * the unit tests (scripts/check-brand-theme.mjs).
 *
 * Two palettes are derived:
 *
 *   accent   replaces Tailwind's `blue`, which the app uses as its accent in
 *            ~1,200 places. `--bow-accent-50..950` (tokens.css).
 *   neutral  replaces `gray` in the dark appearance when a page colour is
 *            set. `--color-gray-50..950` (Nuxt UI's variables, which every
 *            `gray-*` utility already resolves through).
 *
 * Both are built so that the pairings the app relies on stay readable
 * whatever colour is chosen; see `accentRamp` and `neutralRamp`.
 */

export type BrandMode = 'system' | 'light' | 'dark'
export type BrandRadius = 'sharp' | 'default' | 'round'
export type BrandFocus = 'left' | 'center' | 'right'

export interface BrandThemeHome {
  background_key?: string | null
  background_url?: string | null
  background_focus: BrandFocus
  background_mirror_rtl: boolean
  greeting: Record<string, string>
  subtitle: Record<string, string>
  footer: Record<string, string>
}

export interface BrandTheme {
  mode: BrandMode
  accent: string | null
  background: string | null
  font: string | null
  heading_font: string | null
  radius: BrandRadius
  tagline: string | null
  // The organization's name beside its logo in the sidebar.
  show_org_name: boolean
  // Start new dashboards in this look (backend: app/services/artifact_brand.py).
  apply_to_artifacts: boolean
  home: BrandThemeHome
}

export const DEFAULT_BRAND_THEME: BrandTheme = Object.freeze({
  mode: 'system',
  accent: null,
  background: null,
  font: null,
  heading_font: null,
  radius: 'default',
  tagline: null,
  show_org_name: true,
  apply_to_artifacts: false,
  home: Object.freeze({
    background_key: null,
    background_url: null,
    background_focus: 'center',
    background_mirror_rtl: false,
    greeting: {},
    subtitle: {},
    footer: {},
  }),
}) as BrandTheme

/* Limits mirrored from the backend schema, for the form's own checks. */
export const BRAND_LIMITS = Object.freeze({
  tagline: 48,
  greeting: 120,
  subtitle: 160,
  footer: 120,
  imageBytes: 5 * 1024 * 1024,
})

/* The server's rule for a custom page colour (org_theme_service.py). */
export const BACKGROUND_MIN_CONTRAST = 12

export type RGB = readonly [number, number, number]
export const STEPS = ['50', '100', '200', '300', '400', '500', '600', '700', '800', '900', '950'] as const
export type Step = (typeof STEPS)[number]
export type Ramp = Record<Step, RGB>

const HEX = /^#[0-9a-f]{6}$/i

export function isHexColor(value: unknown): value is string {
  return typeof value === 'string' && HEX.test(value)
}

export function hexToRgb(hex: string): RGB {
  return [parseInt(hex.slice(1, 3), 16), parseInt(hex.slice(3, 5), 16), parseInt(hex.slice(5, 7), 16)]
}

export function rgbToHex(rgb: RGB): string {
  return '#' + rgb.map(v => Math.round(v).toString(16).padStart(2, '0')).join('')
}

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v))
const toLinear = (v: number) => {
  const c = v / 255
  return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
}
const fromLinear = (c: number) => (c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055) * 255

/* WCAG 2 relative luminance and contrast ratio. */
export function luminance(rgb: RGB): number {
  return 0.2126 * toLinear(rgb[0]) + 0.7152 * toLinear(rgb[1]) + 0.0722 * toLinear(rgb[2])
}

export function contrast(a: RGB, b: RGB): number {
  const la = luminance(a)
  const lb = luminance(b)
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05)
}

/*
 * OKLCH, because a ramp has to step evenly in *perceived* lightness and keep
 * its hue while doing so. Interpolating in sRGB or HSL does neither: a yellow
 * and a blue at the same HSL lightness differ several-fold in luminance, so a
 * ramp built that way cannot promise a contrast ratio for an arbitrary brand
 * colour.
 */
type LCH = readonly [number, number, number]

function rgbToOklch(rgb: RGB): LCH {
  const r = toLinear(rgb[0])
  const g = toLinear(rgb[1])
  const b = toLinear(rgb[2])
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
  const L = 0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s
  const A = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s
  const B = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s
  return [L, Math.hypot(A, B), Math.atan2(B, A)]
}

/* Linear-light sRGB for an OKLCH colour; may fall outside 0..1. */
function oklchToLinear([L, C, h]: LCH): [number, number, number] {
  const A = C * Math.cos(h)
  const B = C * Math.sin(h)
  const l = (L + 0.3963377774 * A + 0.2158037573 * B) ** 3
  const m = (L - 0.1055613458 * A - 0.0638541728 * B) ** 3
  const s = (L - 0.0894841775 * A - 1.291485548 * B) ** 3
  return [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ]
}

const inGamut = (lin: readonly number[]) => lin.every(v => v >= -1e-4 && v <= 1 + 1e-4)

/* Nearest displayable colour: keep lightness and hue, give up chroma. */
function oklchToRgb(lch: LCH): RGB {
  let lin = oklchToLinear(lch)
  if (!inGamut(lin)) {
    let lo = 0
    let hi = lch[1]
    for (let i = 0; i < 24; i++) {
      const mid = (lo + hi) / 2
      if (inGamut(oklchToLinear([lch[0], mid, lch[2]]))) lo = mid
      else hi = mid
    }
    lin = oklchToLinear([lch[0], lo, lch[2]])
  }
  return [0, 1, 2].map(i => Math.round(clamp(fromLinear(clamp(lin[i], 0, 1)), 0, 255))) as unknown as RGB
}

/*
 * Lightness and chroma of Tailwind's `blue` at each step. The accent ramp
 * reuses the lightness curve as is, so a brand shade sits where the blue
 * shade it replaces sat.
 *
 * Chroma is not copied: how much chroma a hue can carry depends on the hue
 * and the lightness (yellow peaks near white, blue in the mid-tones), so
 * blue's absolute chroma at a step would be garish for one brand colour and
 * unreachable for another. What carries over is *relative* saturation: each
 * step takes the same share of the most its own hue can show at that
 * lightness as the seed takes of its own, shaped by how blue tapers toward
 * its pale and dark ends. A muted gold therefore gives a muted ramp, and a
 * vivid red a vivid one.
 */
const ACCENT_L: Record<Step, number> = { 50: 0.97, 100: 0.932, 200: 0.882, 300: 0.809, 400: 0.707, 500: 0.623, 600: 0.546, 700: 0.488, 800: 0.424, 900: 0.379, 950: 0.282 }
const ACCENT_C: Record<Step, number> = { 50: 0.014, 100: 0.032, 200: 0.059, 300: 0.105, 400: 0.165, 500: 0.214, 600: 0.245, 700: 0.243, 800: 0.199, 900: 0.146, 950: 0.091 }
const BLUE_HUE = 4.5347 // Tailwind blue-500 in OKLCH, radians

/* The most chroma sRGB can show at a lightness and hue. */
function maxChroma(L: number, h: number): number {
  let lo = 0
  let hi = 0.4
  for (let i = 0; i < 20; i++) {
    const mid = (lo + hi) / 2
    if (inGamut(oklchToLinear([L, mid, h]))) lo = mid
    else hi = mid
  }
  return lo
}

/* Blue's share of its own gamut at each step, scaled so the fullest is 1. */
const ACCENT_TAPER: Record<Step, number> = (() => {
  const share = {} as Record<Step, number>
  let peak = 0
  for (const step of STEPS) {
    share[step] = ACCENT_C[step] / Math.max(maxChroma(ACCENT_L[step], BLUE_HUE), 1e-6)
    peak = Math.max(peak, share[step])
  }
  for (const step of STEPS) share[step] /= peak
  return share
})()

const WHITE: RGB = [255, 255, 255]
/* The stock dark page, gray-900. */
export const STOCK_DARK_PAGE: RGB = [17, 24, 39]

/*
 * The accent ramp for a brand colour.
 *
 * The pairings the app relies on, and that this guarantees for any seed:
 *
 *   600 under white text    >= 4.5:1   solid buttons in the light appearance
 *   600 as text on white    >= 4.5:1   links, `text-blue-600`
 *   500 as text on white    >= 3.6:1   no worse than stock blue-500 (3.68:1)
 *   400 on the dark page    >= 4.5:1   links and solid buttons in the dark
 *                                      appearance (`dark:bg-…-400` under
 *                                      `dark:text-gray-900`)
 *
 * A step that misses its ratio at the reference lightness is moved darker
 * (or lighter) in small steps until it passes, so a yellow or a lime — much
 * brighter than blue at equal lightness — still produces readable buttons.
 * `darkPage` is the page the dark appearance draws on: the organization's own
 * colour when it set one.
 */
export function accentRamp(seedHex: string, darkPage: RGB = STOCK_DARK_PAGE): Ramp {
  const [seedL, seedC, hue] = rgbToOklch(hexToRgb(seedHex))
  // A grey seed has no meaningful hue; keep its ramp neutral.
  const saturation = seedC < 0.008 ? 0 : clamp(seedC / Math.max(maxChroma(clamp(seedL, 0.2, 0.97), hue), 1e-6), 0, 1)
  // Capped near blue's own chroma at the step: toward white a yellow or a
  // teal can carry several times what blue can, and the pale steps are
  // backgrounds (`bg-blue-50`), which must stay a tint.
  const at = (step: Step, L: number): RGB =>
    oklchToRgb([L, Math.min(saturation * ACCENT_TAPER[step] * maxChroma(L, hue), ACCENT_C[step] * 1.15), hue])

  const ramp = {} as Record<Step, RGB>
  for (const step of STEPS) ramp[step] = at(step, ACCENT_L[step])

  const darken = (step: Step, ok: (c: RGB) => boolean, ceiling: number) => {
    let L = Math.min(ACCENT_L[step], ceiling)
    let c = at(step, L)
    while (!ok(c) && L > 0.05) {
      L -= 0.004
      c = at(step, L)
    }
    ramp[step] = c
    return L
  }
  const l500 = darken('500', c => contrast(c, WHITE) >= 3.6, 1)
  const l600 = darken('600', c => contrast(c, WHITE) >= 4.5, l500 - 0.04)
  // Keep the dark end ordered below 600 after any adjustment.
  let ceiling = l600
  for (const step of ['700', '800', '900', '950'] as Step[]) {
    ceiling = darken(step, () => true, ceiling - 0.03)
  }

  let L = ACCENT_L['400']
  while (contrast(ramp['400'], darkPage) < 4.5 && L < 0.95) {
    L += 0.004
    ramp['400'] = at('400', L)
  }
  // And the light end ordered above 400.
  let floor = L
  for (const step of ['300', '200', '100', '50'] as Step[]) {
    floor = Math.max(ACCENT_L[step], floor + 0.02)
    ramp[step] = at(step, Math.min(floor, 0.985))
  }
  return ramp
}

/*
 * Where each stock grey sits between the dark page (900) and near-white (50),
 * measured on the stock ramp's own sRGB values. 950 is darker than the page
 * and is handled separately.
 */
const STOCK_GRAY: Record<Step, RGB> = {
  50: [249, 250, 251], 100: [243, 244, 246], 200: [229, 231, 235], 300: [209, 213, 219], 400: [156, 163, 175],
  500: [107, 114, 128], 600: [75, 85, 99], 700: [55, 65, 81], 800: [31, 41, 55], 900: [17, 24, 39], 950: [3, 7, 18],
}
const mean = (c: RGB) => (c[0] + c[1] + c[2]) / 3
const NEAR_WHITE: RGB = [250, 250, 250]

/*
 * The neutral ramp for a dark page colour.
 *
 * `900` is the page exactly as chosen. Each lighter step sits the same
 * fraction of the way to near-white as its stock counterpart does, in
 * gamma-encoded sRGB so that the dark steps stay visibly apart: cards and
 * hover fills (`800`) on a near-black page are a few percent lighter in
 * encoded value, which a perceptual space would compress to nothing.
 * Because every step is a mix of the page colour and white, the page's tint
 * carries through borders and fills without being chosen separately.
 *
 * With the server's rule that the page must be at least 12:1 against white,
 * muted text (`400`) clears 4.5:1 and placeholders (`500`) clear 3:1 on any
 * accepted page; scripts/check-brand-theme.mjs asserts both.
 */
export function neutralRamp(pageHex: string): Ramp {
  const page = hexToRgb(pageHex)
  const span = mean(STOCK_GRAY['50']) - mean(STOCK_GRAY['900'])
  const ramp = {} as Record<Step, RGB>
  for (const step of STEPS) {
    if (step === '950') continue
    const t = (mean(STOCK_GRAY[step]) - mean(STOCK_GRAY['900'])) / span
    ramp[step] = [0, 1, 2].map(i => Math.round(page[i] + (NEAR_WHITE[i] - page[i]) * t)) as unknown as RGB
  }
  // The sidebar and wells sit below the page.
  const below = mean(STOCK_GRAY['950']) / mean(STOCK_GRAY['900'])
  ramp['950'] = [0, 1, 2].map(i => Math.round(page[i] * below)) as unknown as RGB
  ramp['900'] = page
  return ramp
}

const mix = (a: RGB, b: RGB, t: number): RGB => [0, 1, 2].map(i => Math.round(a[i] + (b[i] - a[i]) * t)) as unknown as RGB
const triplet = (c: RGB) => `${c[0]} ${c[1]} ${c[2]}`

const RADII: Record<Exclude<BrandRadius, 'default'>, Record<string, string>> = {
  sharp: { sm: '1px', md: '2px', lg: '3px', xl: '4px', composer: '6px' },
  round: { sm: '6px', md: '10px', lg: '14px', xl: '18px', composer: '26px' },
}

export interface BrandFontFace {
  key: string
  label: string
  // The family as its stylesheet declares it.
  family: string
  serif?: boolean
}

export interface BuiltBrandTheme {
  /* The stylesheet to inject; empty when the theme changes nothing visual. */
  css: string
  /* The appearance every reader gets, or null to follow their own choice. */
  forcedMode: 'light' | 'dark' | null
  /* Keys of the bundled fonts the stylesheet refers to. */
  fonts: string[]
  /* True when a heading font is set (tokens.css keys a rule off it). */
  headingFont: boolean
}

/* True when the theme is the default one in every field. */
export function isDefaultBrandTheme(theme: BrandTheme | null | undefined): boolean {
  if (!theme) return true
  const home = theme.home || DEFAULT_BRAND_THEME.home
  const empty = (o: Record<string, unknown> | undefined) => !o || Object.keys(o).length === 0
  return theme.mode === 'system' && !theme.accent && !theme.background && !theme.font && !theme.heading_font
    && theme.radius === 'default' && !theme.tagline && theme.show_org_name !== false && !theme.apply_to_artifacts && !home.background_url
    && home.background_focus === 'center' && !home.background_mirror_rtl
    && empty(home.greeting) && empty(home.subtitle) && empty(home.footer)
}

/*
 * Build the stylesheet for a theme.
 *
 * Every value written into it is either a number computed here or a name
 * looked up in a fixed table — never a string taken from the theme as is — so
 * the result cannot carry a selector, a `url()` or anything else the theme's
 * author typed. Invalid or unusable fields are skipped, which makes the
 * function safe to call on a half-edited draft.
 */
export function buildBrandTheme(theme: BrandTheme | null | undefined, fonts: readonly BrandFontFace[]): BuiltBrandTheme {
  const result: BuiltBrandTheme = { css: '', forcedMode: null, fonts: [], headingFont: false }
  if (!theme) return result
  if (theme.mode === 'light' || theme.mode === 'dark') result.forcedMode = theme.mode

  const root: string[] = []
  const dark: string[] = []

  const page = theme.mode === 'dark' && isHexColor(theme.background) && contrast(hexToRgb(theme.background), WHITE) >= BACKGROUND_MIN_CONTRAST
    ? theme.background
    : null

  if (isHexColor(theme.accent)) {
    const ramp = accentRamp(theme.accent, page ? hexToRgb(page) : STOCK_DARK_PAGE)
    for (const step of STEPS) root.push(`--bow-accent-${step}:${triplet(ramp[step])}`)
    // The semantic accent tokens (tokens.css) follow the ramp in each appearance.
    root.push(
      `--bow-accent-rgb:${triplet(ramp['600'])}`,
      `--bow-accent-hover-rgb:${triplet(ramp['700'])}`,
      `--bow-accent-subtle-rgb:${triplet(ramp['50'])}`,
      `--bow-accent-line-rgb:${triplet(ramp['200'])}`,
    )
    dark.push(
      `--bow-accent-rgb:${triplet(ramp['400'])}`,
      `--bow-accent-hover-rgb:${triplet(ramp['300'])}`,
      `--bow-accent-subtle-rgb:${triplet(ramp['900'])}`,
      `--bow-accent-line-rgb:${triplet(ramp['800'])}`,
    )
  }

  if (page) {
    const ramp = neutralRamp(page)
    for (const step of STEPS) dark.push(`--color-gray-${step}:${triplet(ramp[step])}`)
    // The semantic surface, text and line tokens are literals in tokens.css
    // (its contrast checker reads them), so they are restated here against
    // the new ramp rather than left pointing at the stock greys.
    dark.push(
      `--bow-bg-rgb:${triplet(ramp['900'])}`,
      `--bow-bg-subtle-rgb:${triplet(mix(ramp['900'], ramp['950'], 0.5))}`,
      `--bow-bg-muted-rgb:${triplet(ramp['800'])}`,
      `--bow-bg-elevated-rgb:${triplet(ramp['800'])}`,
      `--bow-bg-inverted-rgb:${triplet(ramp['50'])}`,
      `--bow-ink-rgb:${triplet(ramp['50'])}`,
      `--bow-ink-2-rgb:${triplet(ramp['200'])}`,
      `--bow-ink-muted-rgb:${triplet(ramp['400'])}`,
      `--bow-ink-subtle-rgb:${triplet(ramp['500'])}`,
      `--bow-ink-inverted-rgb:${triplet(ramp['900'])}`,
      `--bow-chat-ink-rgb:${triplet(ramp['200'])}`,
      `--bow-line-rgb:${triplet(ramp['700'])}`,
      `--bow-line-strong-rgb:${triplet(ramp['600'])}`,
      `--bow-line-subtle-rgb:${triplet(ramp['800'])}`,
    )
  }

  if (theme.radius === 'sharp' || theme.radius === 'round') {
    for (const [name, value] of Object.entries(RADII[theme.radius])) root.push(`--bow-radius-${name}:${value}`)
  }

  const body = fonts.find(f => f.key === theme.font)
  if (body) {
    // `-apple-system` is restated because this variable replaces the head of
    // the stack (tailwind.config.ts): scripts the brand font lacks fall
    // through to the same system fonts as before.
    root.push(`--bow-font-sans:"${body.family}",-apple-system`)
    result.fonts.push(body.key)
  }
  const heading = fonts.find(f => f.key === theme.heading_font)
  if (heading) {
    root.push(`--bow-font-heading:"${heading.family}",${heading.serif ? 'ui-serif,Georgia,serif' : 'ui-sans-serif,system-ui,sans-serif'}`)
    if (!result.fonts.includes(heading.key)) result.fonts.push(heading.key)
    result.headingFont = true
  }

  // `:root[data-bow-brand]` outranks the plain `:root` / `.dark` rules these
  // variables are first declared in, wherever this sheet lands in <head>.
  const parts: string[] = []
  if (root.length) parts.push(`:root[data-bow-brand]{${root.join(';')}}`)
  if (dark.length) parts.push(`:root[data-bow-brand].dark{${dark.join(';')}}`)
  result.css = parts.join('\n')
  return result
}

const BACKGROUND_URL = /^\/api\/general\/background\/[A-Za-z0-9_][A-Za-z0-9_.-]{0,200}\.jpg$/

/* The picture's URL when it is one this app served, else null. */
export function safeBackgroundUrl(url: unknown): string | null {
  return typeof url === 'string' && BACKGROUND_URL.test(url) ? url : null
}

/*
 * The text for `locale` from a per-locale map: the reader's language, then
 * English, then whatever exists. A greeting written
 * only in Hebrew is better shown to an English reader than replaced by the
 * stock one — the organization chose to greet people.
 */
export function localized(values: Record<string, string> | undefined, locale: string): string | null {
  if (!values) return null
  const has = (v: unknown): v is string => typeof v === 'string' && v.trim().length > 0
  for (const code of [locale, 'en']) {
    if (has(values[code])) return values[code]
  }
  for (const code of Object.keys(values).sort()) {
    if (has(values[code])) return values[code]
  }
  return null
}
