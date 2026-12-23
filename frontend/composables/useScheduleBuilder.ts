/**
 * Shared recurring-schedule builder.
 *
 * Single source of truth for converting between the structured schedule inputs
 * used by the schedule UIs (interval + every-N + hour + weekdays + day-of-month)
 * and a 5-field cron string. Both the dashboard settings modal (refresh) and the
 * ScheduledPromptModal use these helpers so the two schedulers stay identical
 * and can't drift.
 *
 * Cron conventions produced/parsed here:
 *   minutes   -> `*​/N * * * *`
 *   hours     -> `0 *​/N * * *`
 *   weekdays  -> `M H * * 1-5`
 *   week      -> `M H * * d1,d2,...`   (0=Sun .. 6=Sat)
 *   month     -> `M H DOM * *` or `M H d1,d2,... * *` (several dates)
 *   day       -> `M H * * *`
 *
 * `M` is the minute of the fixed time; it is optional and defaults to 0, so a
 * UI that only offers whole hours keeps producing `0 H ...`.
 */

export type RecurInterval = 'minutes' | 'hours' | 'day' | 'weekdays' | 'week' | 'month'

export interface RecurringSchedule {
  interval: RecurInterval
  everyN: number
  hour: number
  minute?: number
  days: number[]
  dayOfMonth: number
  /** Several dates in the month (1..28); wins over dayOfMonth when non-empty. */
  daysOfMonth?: number[]
}

/** Build a 5-field cron string from structured recurring inputs. */
export function buildRecurringCron(s: RecurringSchedule): string {
  if (s.interval === 'minutes') return `*/${s.everyN} * * * *`
  if (s.interval === 'hours') return `0 */${s.everyN} * * *`
  const m = s.minute ?? 0
  if (s.interval === 'weekdays') return `${m} ${s.hour} * * 1-5`
  if (s.interval === 'week') {
    const days = [...s.days].sort((a, b) => a - b)
    return `${m} ${s.hour} * * ${(days.length > 0 ? days : [1]).join(',')}`
  }
  if (s.interval === 'month') {
    const dates = [...new Set(s.daysOfMonth ?? [])].sort((a, b) => a - b)
    return `${m} ${s.hour} ${dates.length > 0 ? dates.join(',') : s.dayOfMonth} * *`
  }
  return `${m} ${s.hour} * * *`
}

/**
 * Parse a 5-field cron string into structured recurring inputs. Returns a
 * partial patch (only the fields the cron determines); callers merge it over
 * their current state. Returns null for crons we can't map to the builder.
 */
export function parseRecurringCron(cron?: string): Partial<RecurringSchedule> | null {
  if (!cron) return null
  const parts = cron.trim().split(/\s+/)
  if (parts.length < 5) return null
  const [min, hour, dom, , dow] = parts

  if (min.startsWith('*/')) {
    return { interval: 'minutes', everyN: parseInt(min.slice(2)) || 15 }
  }
  if (hour.startsWith('*/')) {
    return { interval: 'hours', everyN: parseInt(hour.slice(2)) || 1 }
  }
  const minute = parseInt(min) || 0
  if (dow === '1-5') {
    return { interval: 'weekdays', hour: parseInt(hour) || 0, minute }
  }
  if (dom !== '*' && dow === '*') {
    // One date ("15") or a list ("1,15"). dayOfMonth keeps the first, for
    // the screens that offer a single date.
    const dates = [...new Set(dom.split(',').map((d) => parseInt(d, 10)).filter((d) => d >= 1 && d <= 31))]
      .sort((a, b) => a - b)
    return {
      interval: 'month', hour: parseInt(hour) || 0, minute,
      dayOfMonth: dates[0] ?? 1, daysOfMonth: dates.length > 0 ? dates : [1],
    }
  }
  if (dow !== '*') {
    // Comma list of days ("1,3,5" -> [1,3,5]). Keep 0 (Sunday); fall back to Mon.
    const parsedDays = dow.split(',')
      .map((d) => parseInt(d, 10))
      .filter((d) => !Number.isNaN(d) && d >= 0 && d <= 6)
    return {
      interval: 'week',
      hour: parseInt(hour) || 0,
      minute,
      days: parsedDays.length > 0 ? [...new Set(parsedDays)].sort((a, b) => a - b) : [1],
    }
  }
  return { interval: 'day', hour: parseInt(hour) || 0, minute }
}
