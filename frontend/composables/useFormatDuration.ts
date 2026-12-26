// /composables/useFormatDuration.ts
//
// Durations in the active locale. Companion to useFormatDate (absolute times)
// and useRelativeTime ("5m ago"); the format itself is utils/formatDuration.
import type { Ref } from 'vue'
import { formatDurationMs, formatDurationSeconds } from '~/utils/formatDuration'

// `inLocale`: format in that locale instead of the app's (a tool block in a
// report speaks the response's language, see useResponseI18n).
export const useFormatDuration = (inLocale?: Ref<string>) => {
  // Some call sites render outside an i18n context (public share pages).
  let locale: { value: string } = inLocale || { value: 'en' }
  if (!inLocale) {
    try {
      locale = useI18n().locale as any
    } catch {
      // no i18n context; fall back to 'en'
    }
  }
  const { toDate } = useFormatDate()

  /** A length in milliseconds: "350ms", "1.5s", "2m 5s". '' for nothing. */
  const durationMs = (ms: number | null | undefined) => formatDurationMs(ms, locale.value || 'en')

  /** A length in seconds. */
  const durationSeconds = (seconds: number | null | undefined) => formatDurationSeconds(seconds, locale.value || 'en')

  /**
   * From `start` to `end` (or to `now` while it is still running). '' when
   * there is no start or it cannot be read.
   */
  const elapsed = (
    start?: string | number | Date | null,
    end?: string | number | Date | null,
    now: number = Date.now(),
  ): string => {
    if (start === null || start === undefined || start === '') return ''
    const from = toDate(start).getTime()
    if (isNaN(from)) return ''
    const to = end === null || end === undefined || end === '' ? now : toDate(end).getTime()
    return durationMs((isNaN(to) ? now : to) - from)
  }

  return { durationMs, durationSeconds, elapsed }
}
