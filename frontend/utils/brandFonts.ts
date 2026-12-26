/*
 * The fonts an organization can pick for its workspace.
 *
 * Bundled with the build, never fetched from a font CDN: that would send
 * every reader's address to a third party and fail outright on air-gapped
 * installs. Each one covers Hebrew and Latin in a single family, so a Hebrew
 * workspace does not switch face halfway through a sentence; scripts a font
 * lacks (Arabic, CJK) fall through to the system stack as before.
 *
 * Each stylesheet is its own lazy chunk, so an organization that picks no
 * font ships none of them, and one that picks Heebo downloads only Heebo —
 * and of that, only the `unicode-range` subsets the page actually uses.
 *
 * Keep the keys identical to THEME_FONTS in
 * backend/app/schemas/org_theme_schema.py.
 */
import type { BrandFontFace } from './brandTheme'

export interface BrandFont extends BrandFontFace {
  load: () => Promise<unknown>
}

export const BRAND_FONTS: readonly BrandFont[] = [
  { key: 'heebo', label: 'Heebo', family: 'Heebo Variable', load: () => import('@fontsource-variable/heebo/wght.css') },
  { key: 'assistant', label: 'Assistant', family: 'Assistant Variable', load: () => import('@fontsource-variable/assistant/wght.css') },
  { key: 'rubik', label: 'Rubik', family: 'Rubik Variable', load: () => import('@fontsource-variable/rubik/wght.css') },
  { key: 'noto-sans-hebrew', label: 'Noto Sans Hebrew', family: 'Noto Sans Hebrew Variable', load: () => import('@fontsource-variable/noto-sans-hebrew/wght.css') },
  { key: 'open-sans', label: 'Open Sans', family: 'Open Sans Variable', load: () => import('@fontsource-variable/open-sans/wght.css') },
  { key: 'frank-ruhl-libre', label: 'Frank Ruhl Libre', family: 'Frank Ruhl Libre Variable', serif: true, load: () => import('@fontsource-variable/frank-ruhl-libre/wght.css') },
]

const requested = new Map<string, Promise<unknown>>()

/* Register the @font-face rules for these fonts. Safe to call repeatedly. */
export function loadBrandFonts(keys: readonly string[]): Promise<unknown> {
  return Promise.allSettled(keys.map((key) => {
    const font = BRAND_FONTS.find(f => f.key === key)
    if (!font) return Promise.resolve()
    if (!requested.has(key)) {
      requested.set(key, font.load().catch((e) => {
        // A failed chunk leaves the system font in place; try again next time.
        requested.delete(key)
        console.warn(`Could not load the "${key}" font:`, e)
      }))
    }
    return requested.get(key)!
  }))
}
