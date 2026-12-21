// Dates, durations and sizes as the Sandboxes list and its dialogs show them,
// in the active locale.
import type { Ref } from 'vue'
import { parseSandboxDate } from '~/composables/useSandboxApi'
import { formatDurationMs } from '~/utils/formatDuration'

// `inLocale`: format in that locale instead of the app's (a tool block in a
// report speaks the response's language, see useResponseI18n).
export function useSandboxFormat(inLocale?: Ref<string>) {
  const locale = inLocale || useI18n().locale

  // Date and time in the app's one format and the organization's timezone (useFormatDate).
  const orgDates = useFormatDate()
  const formatDate = (value?: string | null) => orgDates.formatDateTime(value, {}, locale.value)

  // "3 minutes ago" / "in 29 days", relative to `now` (ms).
  function relative(value: string, now: number = Date.now()) {
    const seconds = Math.round((parseSandboxDate(value).getTime() - now) / 1000)
    const format = new Intl.RelativeTimeFormat(locale.value, { numeric: 'auto' })
    const abs = Math.abs(seconds)
    // Within a few seconds either way is "now" (the server's clock and this one differ a little).
    if (abs < 3) return format.format(0, 'second')
    if (abs < 60) return format.format(seconds, 'second')
    if (abs < 3600) return format.format(Math.round(seconds / 60), 'minute')
    if (abs < 86400) return format.format(Math.round(seconds / 3600), 'hour')
    return format.format(Math.round(seconds / 86400), 'day')
  }

  // A length of time in the app's one duration format (utils/formatDuration).
  const duration = (ms: number) => formatDurationMs(ms, locale.value)

  function between(start?: string | null, end?: string | null, now: number = Date.now()) {
    if (!start) return ''
    const from = parseSandboxDate(start).getTime()
    return duration((end ? parseSandboxDate(end).getTime() : now) - from)
  }

  // Binary sizes, as memory and disk limits are set in MB/GB of 1024.
  function bytes(value: number) {
    const units = ['B', 'KB', 'MB', 'GB', 'TB']
    let size = Math.max(0, value)
    let index = 0
    while (size >= 1024 && index < units.length - 1) { size /= 1024; index += 1 }
    const digits = size >= 100 || index === 0 ? 0 : 1
    return `${new Intl.NumberFormat(locale.value, { maximumFractionDigits: digits }).format(size)} ${units[index]}`
  }

  function percent(value: number) {
    return new Intl.NumberFormat(locale.value, { style: 'percent', maximumFractionDigits: value < 10 ? 1 : 0 }).format(value / 100)
  }

  // Limits are set in MB of 1024.
  const megabytes = (value: number) => bytes(value * 1024 * 1024)

  const number = (value: number, digits = 2) =>
    new Intl.NumberFormat(locale.value, { maximumFractionDigits: digits }).format(value)

  // A whole length of time in its natural unit: "30 seconds", "2 hours", "7 days".
  function span(seconds: number) {
    const [value, unit] = seconds >= 86400 ? [seconds / 86400, 'day']
      : seconds >= 3600 ? [seconds / 3600, 'hour']
      : seconds >= 60 ? [seconds / 60, 'minute'] : [seconds, 'second']
    return new Intl.NumberFormat(locale.value, { style: 'unit', unit, unitDisplay: 'long', maximumFractionDigits: 1 }).format(value)
  }

  return { formatDate, relative, duration, between, bytes, megabytes, number, span, percent }
}

export const SANDBOX_STATES = ['provisioning', 'ready', 'busy', 'idle', 'stopped', 'failed']

export function sandboxStateColor(state: string) {
  switch (state) {
    case 'ready': return 'green'
    case 'busy': return 'blue'
    case 'failed': return 'red'
    case 'provisioning': return 'amber'
    default: return 'gray'
  }
}
