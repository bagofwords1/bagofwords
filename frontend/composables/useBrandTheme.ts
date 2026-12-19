/*
 * The organization's branding, as the running app sees it.
 *
 * One theme is in effect at a time: the one the organization saved, or — on
 * the branding settings page — the draft being edited, so the whole app is
 * the preview. `plugins/brand-theme.client.ts` paints whichever it is onto
 * <html> as CSS variables; components read it only for the things variables
 * cannot carry (the tagline, the home page's picture and text).
 *
 * The colour maths and the stylesheet live in `utils/brandTheme.ts`. See
 * docs/design/org-branding.md.
 */
import {
  DEFAULT_BRAND_THEME,
  buildBrandTheme,
  isDefaultBrandTheme,
  localized,
  safeBackgroundUrl,
  type BrandTheme,
} from '~/utils/brandTheme'
import { BRAND_FONTS, loadBrandFonts } from '~/utils/brandFonts'

const STYLE_ID = 'bow-brand-theme'
// The last theme this browser painted, so a reload starts in the
// organization's colours instead of flashing the stock ones while the
// request is in flight. Holds the theme, never a stylesheet: what is painted
// is always rebuilt from data by code we ship.
const CACHE_KEY = 'bow.brand.v1'

interface ThemeResponse {
  theme: BrandTheme
  customized: boolean
  fonts: string[]
}

export function cloneBrandTheme(theme: BrandTheme | null | undefined): BrandTheme {
  const source = theme || DEFAULT_BRAND_THEME
  const home = source.home || DEFAULT_BRAND_THEME.home
  return {
    mode: source.mode || 'system',
    accent: source.accent || null,
    background: source.background || null,
    font: source.font || null,
    heading_font: source.heading_font || null,
    radius: source.radius || 'default',
    tagline: source.tagline || null,
    show_org_name: source.show_org_name !== false,
    apply_to_artifacts: !!source.apply_to_artifacts,
    home: {
      background_key: home.background_key || null,
      background_url: home.background_url || null,
      background_focus: home.background_focus || 'center',
      background_mirror_rtl: !!home.background_mirror_rtl,
      greeting: { ...(home.greeting || {}) },
      subtitle: { ...(home.subtitle || {}) },
      footer: { ...(home.footer || {}) },
    },
  }
}

function readCache(): { org: string, theme: BrandTheme } | null {
  if (typeof localStorage === 'undefined') return null
  try {
    const raw = localStorage.getItem(CACHE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (!parsed || typeof parsed.org !== 'string' || typeof parsed.theme !== 'object') return null
    return { org: parsed.org, theme: cloneBrandTheme(parsed.theme) }
  } catch {
    return null
  }
}

function writeCache(org: string | null, theme: BrandTheme | null) {
  if (typeof localStorage === 'undefined') return
  try {
    if (org && theme && !isDefaultBrandTheme(theme)) localStorage.setItem(CACHE_KEY, JSON.stringify({ org, theme }))
    else localStorage.removeItem(CACHE_KEY)
  } catch {}
}

export const useBrandTheme = () => {
  // What the organization has saved.
  const saved = useState<BrandTheme>('brand-theme', () => cloneBrandTheme(null))
  // A draft from the branding page; wins over `saved` while set.
  const preview = useState<BrandTheme | null>('brand-theme-preview', () => null)
  // Off while signed out: the sign-in pages keep the stock look.
  const active = useState<boolean>('brand-theme-active', () => false)
  const loadedFor = useState<string | null>('brand-theme-org', () => null)
  const fontKeys = useState<string[]>('brand-theme-fonts', () => BRAND_FONTS.map(f => f.key))

  const theme = computed<BrandTheme>(() => {
    if (!active.value) return DEFAULT_BRAND_THEME
    return preview.value || saved.value
  })

  const built = computed(() => buildBrandTheme(theme.value, BRAND_FONTS))
  // The appearance the organization fixed for everyone, if it did.
  const forcedMode = computed(() => built.value.forcedMode)
  const fonts = computed(() => BRAND_FONTS.filter(f => fontKeys.value.includes(f.key)))
  const customized = computed(() => !isDefaultBrandTheme(theme.value))

  const tagline = computed(() => theme.value.tagline || '')
  // False only when an admin turned the name off; the layout still shows it
  // for an organization with no logo of its own.
  const showOrgName = computed(() => theme.value.show_org_name !== false)
  const backgroundUrl = computed(() => safeBackgroundUrl(theme.value.home?.background_url))

  const accept = (response: ThemeResponse | null | undefined, org: string | null) => {
    if (!response?.theme) return
    saved.value = cloneBrandTheme(response.theme)
    if (Array.isArray(response.fonts) && response.fonts.length) fontKeys.value = response.fonts
    loadedFor.value = org
    writeCache(org, saved.value)
  }

  /* Paint the cached theme before the first request returns. */
  const hydrate = (org: string | null) => {
    const cached = readCache()
    if (!cached || (org && cached.org !== org)) return
    saved.value = cached.theme
    active.value = true
  }

  const refresh = async () => {
    const { organization } = useOrganization()
    const org = organization.value?.id || null
    if (!org) return
    try {
      const response = await useMyFetch('/api/organization/theme')
      if (response.status.value !== 'success') return
      // The organization may have changed while the request was in flight.
      if ((organization.value?.id || null) !== org) return
      accept(response.data.value as ThemeResponse, org)
      active.value = true
    } catch {
      // Not fatal: the app renders with what it has (cache or stock).
    }
  }

  /*
   * No session: back to the stock look. `forget` also drops this browser's
   * copy — right after a real sign-out, wrong for a page that merely has no
   * session of its own (an embedded dashboard, a public share link), which
   * would otherwise wipe the copy the signed-in app in the next tab relies on.
   */
  const deactivate = (forget: boolean) => {
    active.value = false
    preview.value = null
    saved.value = cloneBrandTheme(null)
    loadedFor.value = null
    if (forget) writeCache(null, null)
  }

  const greeting = (locale: string, name: string): string | null => {
    const text = localized(theme.value.home?.greeting, locale)
    if (!text) return null
    // `{name}` is the one placeholder; with no name its surrounding comma
    // and spaces go too ("Good morning, {name}" -> "Good morning").
    if (name) return text.split('{name}').join(name)
    return text.replace(/[\s,،]*\{name\}/g, '').replace(/\{name\}[\s,،]*/g, '').trim()
  }
  const subtitle = (locale: string) => localized(theme.value.home?.subtitle, locale)
  const footer = (locale: string) => localized(theme.value.home?.footer, locale)

  return {
    theme, saved, preview, active, built, forcedMode, fonts, customized,
    tagline, showOrgName, backgroundUrl, loadedFor,
    accept, hydrate, refresh, deactivate,
    greeting, subtitle, footer,
  }
}

/*
 * Write a built theme onto the document. Called by the plugin whenever the
 * effective theme changes; kept here so the two halves stay together.
 */
export function paintBrandTheme(built: ReturnType<typeof buildBrandTheme>) {
  if (typeof document === 'undefined') return
  const html = document.documentElement
  let style = document.getElementById(STYLE_ID) as HTMLStyleElement | null
  if (!built.css) {
    style?.remove()
    html.removeAttribute('data-bow-brand')
  } else {
    if (!style) {
      style = document.createElement('style')
      style.id = STYLE_ID
      document.head.appendChild(style)
    }
    // textContent, not innerHTML: the sheet is text and is never parsed as markup.
    if (style.textContent !== built.css) style.textContent = built.css
    html.setAttribute('data-bow-brand', '')
  }
  if (built.headingFont) html.setAttribute('data-bow-heading-font', '')
  else html.removeAttribute('data-bow-heading-font')
  if (built.fonts.length) loadBrandFonts(built.fonts)
}
