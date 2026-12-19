/*
 * Starter themes for Settings → Branding.
 *
 * A preset is a starting point, not a mode: picking one fills the look of the
 * draft (appearance, colours, fonts, corners) and the admin edits from there.
 * It is ordinary theme data — nothing about a saved theme remembers which
 * preset it came from — and it leaves the organization's own things alone:
 * the tagline, the home page picture and text, and the logo option.
 *
 * Every preset is held to the same rules as a hand-made theme
 * (tests/unit/brandTheme.mjs): its colours are valid, a page colour comes
 * with the dark appearance and passes the readability rule, and its fonts
 * are ones the app bundles.
 */
import type { BrandMode, BrandRadius, BrandTheme } from './brandTheme'

export interface BrandLook {
  mode: BrandMode
  accent: string | null
  background: string | null
  font: string | null
  heading_font: string | null
  radius: BrandRadius
}

export interface BrandPreset {
  key: string
  // i18n key for the name shown on its card.
  label: string
  look: BrandLook
}

export const BRAND_PRESETS: readonly BrandPreset[] = [
  {
    key: 'default',
    label: 'branding.presets.default',
    look: { mode: 'system', accent: null, background: null, font: null, heading_font: null, radius: 'default' },
  },
  {
    key: 'midnight',
    label: 'branding.presets.midnight',
    look: { mode: 'dark', accent: '#c9a46b', background: '#0b0b0d', font: 'heebo', heading_font: 'frank-ruhl-libre', radius: 'round' },
  },
  {
    key: 'graphite',
    label: 'branding.presets.graphite',
    look: { mode: 'dark', accent: '#38bdf8', background: '#111315', font: 'rubik', heading_font: null, radius: 'default' },
  },
  {
    key: 'forest',
    label: 'branding.presets.forest',
    look: { mode: 'dark', accent: '#34d399', background: '#0c1512', font: 'assistant', heading_font: null, radius: 'round' },
  },
  {
    key: 'ocean',
    label: 'branding.presets.ocean',
    look: { mode: 'light', accent: '#0e7490', background: null, font: 'open-sans', heading_font: null, radius: 'default' },
  },
  {
    key: 'ember',
    label: 'branding.presets.ember',
    look: { mode: 'light', accent: '#c2410c', background: null, font: 'rubik', heading_font: 'frank-ruhl-libre', radius: 'sharp' },
  },
  {
    key: 'plum',
    label: 'branding.presets.plum',
    look: { mode: 'system', accent: '#7c3aed', background: null, font: 'noto-sans-hebrew', heading_font: null, radius: 'round' },
  },
]

const LOOK_FIELDS = ['mode', 'accent', 'background', 'font', 'heading_font', 'radius'] as const

/* Give `theme` a preset's look, in place. Everything else is untouched. */
export function applyBrandPreset(theme: BrandTheme, preset: BrandPreset): void {
  for (const field of LOOK_FIELDS) (theme as any)[field] = preset.look[field]
}

/* The preset whose look `theme` currently has, if any. */
export function matchingBrandPreset(theme: BrandTheme): BrandPreset | null {
  const same = (a: unknown, b: unknown) => (a || null) === (b || null)
  return BRAND_PRESETS.find(preset => LOOK_FIELDS.every((field) => {
    // A page colour kept in the form under another appearance is not in effect.
    if (field === 'background' && theme.mode !== 'dark') return same(null, preset.look.background)
    return same(theme[field], preset.look[field])
  })) || null
}
