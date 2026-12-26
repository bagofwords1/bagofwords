// The organization's language must reach every member who has not picked their
// own, including browsers where an older build stored it as if they had.
//
// Run: cd frontend && node tests/unit/localePreference.mjs
import assert from 'node:assert/strict'

import {
  initialLocale, savePersonalLocale, clearPersonalLocale, rememberOrgLocale, resolvePersonalLocale,
} from '../../utils/localePreference.ts'

function store(seed = {}) {
  const m = new Map(Object.entries(seed))
  return { getItem: k => m.get(k) ?? null, setItem: (k, v) => m.set(k, v), removeItem: k => m.delete(k) }
}
const org = (effective_locale) => ({ effective_locale, default_locale: 'en' })

// Seeing the organization's language is not choosing it.
let s = store()
rememberOrgLocale('en', s)
assert.equal(resolvePersonalLocale(org('he'), s), null)
rememberOrgLocale('he', s)
assert.equal(initialLocale(s), 'he', 'the next load starts in the organization language')

// A real choice wins, even when it equals the system default.
savePersonalLocale('en', s)
assert.equal(initialLocale(s), 'en')
assert.equal(resolvePersonalLocale(org('he'), s), 'en')
clearPersonalLocale(s)
assert.equal(resolvePersonalLocale(org('he'), s), null)

// Older builds: the automatic copy is dropped...
s = store({ 'bow.locale': 'en' })
assert.equal(resolvePersonalLocale(org('he'), s), null)
assert.equal(initialLocale(s), null)
s = store({ 'bow.locale': 'he' })
assert.equal(resolvePersonalLocale(org('he'), s), null)
// ...and any other language is kept, from then on as a choice.
s = store({ 'bow.locale': 'fr' })
assert.equal(resolvePersonalLocale(org('he'), s), 'fr')
assert.equal(resolvePersonalLocale(org('fr'), s), 'fr')
assert.equal(resolvePersonalLocale(org('he'), s), 'fr')

console.log('localePreference: ok')
