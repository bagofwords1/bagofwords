// Which language this browser shows, and why.
//
// `bow.locale`        a language the person picked for themselves
// `bow.locale.chosen` set with it: proof that it was picked. Older builds also
//                     wrote the organization's language to `bow.locale` on the
//                     first visit, which pinned everyone to whatever the
//                     organization used that day.
// `bow.locale.org`    the organization's language as last seen. Never a choice:
//                     it only lets the next load start in the right language
//                     (and direction) before the API answers.
const PERSONAL_KEY = 'bow.locale'
const CHOSEN_KEY = 'bow.locale.chosen'
const ORG_KEY = 'bow.locale.org'

type LocaleStorage = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>

function browserStorage(): LocaleStorage | null {
  try { return typeof localStorage === 'undefined' ? null : localStorage } catch { return null }
}

/** The language to start in, before the organization's is known. */
export function initialLocale(storage = browserStorage()): string | null {
  try { return storage?.getItem(PERSONAL_KEY) || storage?.getItem(ORG_KEY) || null } catch { return null }
}

export function savePersonalLocale(code: string, storage = browserStorage()) {
  try {
    storage?.setItem(PERSONAL_KEY, code)
    storage?.setItem(CHOSEN_KEY, '1')
  } catch {}
}

export function clearPersonalLocale(storage = browserStorage()) {
  try {
    storage?.removeItem(PERSONAL_KEY)
    storage?.removeItem(CHOSEN_KEY)
  } catch {}
}

export function rememberOrgLocale(code: string, storage = browserStorage()) {
  try { storage?.setItem(ORG_KEY, code) } catch {}
}

/**
 * The person's own language, or null when they follow the organization.
 *
 * A value without the chosen mark comes from an older build and is ambiguous.
 * One equal to the system default or to the organization's language is taken as
 * the automatic copy and dropped; any other is kept as a real choice.
 */
export function resolvePersonalLocale(
  org: { effective_locale: string; default_locale?: string },
  storage = browserStorage(),
): string | null {
  try {
    const stored = storage?.getItem(PERSONAL_KEY)
    if (!stored) return null
    if (storage?.getItem(CHOSEN_KEY)) return stored
    if (stored === org.default_locale || stored === org.effective_locale) {
      clearPersonalLocale(storage)
      return null
    }
    savePersonalLocale(stored, storage)
    return stored
  } catch { return null }
}
