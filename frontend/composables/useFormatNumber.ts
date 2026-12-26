// /composables/useFormatNumber.ts
//
// Plain numbers in the active locale; the format itself is utils/formatNumber.
import type { Ref } from 'vue'
import { formatNumber as format } from '~/utils/formatNumber'

// `inLocale`: format in that locale instead of the app's (a tool block in a
// report speaks the response's language, see useResponseI18n).
export const useFormatNumber = (inLocale?: Ref<string>) => {
  // Some call sites render outside an i18n context (public share pages).
  let locale: { value: string } = inLocale || { value: 'en' }
  if (!inLocale) {
    try {
      locale = useI18n().locale as any
    } catch {
      // no i18n context; fall back to 'en'
    }
  }
  const formatNumber = (value: number | null | undefined) => format(value, locale.value || 'en')
  return { formatNumber }
}
