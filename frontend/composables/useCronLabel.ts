/**
 * Shared human-readable cron label.
 *
 * Single source of truth for turning a 5-field cron expression into a short
 * label (e.g. "0 9 * * 1" -> "Mon at 9:00 AM"). Used by the right-panel
 * scheduled-tasks list, the scheduled-tasks management page, and the
 * create_scheduled_task chat tool result, so the wording stays consistent.
 *
 * i18n-aware: relies on the existing `scheduled.*` message keys.
 */
export function useCronLabel(translate?: (key: string, values?: any) => string) {
  // A caller inside a chat response passes its response-scoped `t`, so the
  // label is in the reply's language, not the app's.
  const t = translate || useI18n().t
  // The time in the active locale: "6:00 AM" in English (as before), "6:00"
  // in Hebrew, where a hard-coded AM/PM read backwards in right-to-left text.
  let lang = 'en'
  try { lang = String((useI18n().locale as any)?.value || 'en') } catch { /* no i18n context */ }
  const { formatDateTime } = useFormatDate()

  // A one-time task stores its instant in `run_once_at` and the "@once"
  // placeholder as its cron; callers that have the instant pass it along.
  function getCronLabel(cron?: string, runOnceAt?: string | null): string {
    if (runOnceAt) return t('scheduled.onceAt', { date: formatDateTime(runOnceAt) })
    if (cron === '@once') return t('scheduledPrompt.typeOnce')
    if (!cron) return ''
    const parts = cron.split(' ')
    if (parts.length < 5) return cron
    const [min, hour, dom, , dow] = parts

    const isStep = (v: string) => v.startsWith('*/')
    const stepVal = (v: string) => parseInt(v.slice(2))

    if (isStep(min) && hour === '*') return t('scheduled.everyMinutes', { n: stepVal(min) })
    if (min !== '*' && isStep(hour)) return t('scheduled.everyHours', { n: stepVal(hour) })

    if (min !== '*' && hour !== '*' && !isStep(hour)) {
      const h = parseInt(hour)
      const m = parseInt(min) || 0
      let time: string
      try {
        time = new Intl.DateTimeFormat(lang, { hour: 'numeric', minute: '2-digit', timeZone: 'UTC' }).format(Date.UTC(2000, 0, 1, h, m))
      } catch {
        const h12 = h === 0 ? 12 : h > 12 ? h - 12 : h
        time = `${h12}:${min.padStart(2, '0')} ${h >= 12 ? 'PM' : 'AM'}`
      }

      if (dow === '*' && dom === '*') return t('scheduled.dailyAt', { time })
      if (dow !== '*') {
        const dayKeys: Record<string, string> = {
          '0': 'scheduled.daySun', '1': 'scheduled.dayMon', '2': 'scheduled.dayTue',
          '3': 'scheduled.dayWed', '4': 'scheduled.dayThu', '5': 'scheduled.dayFri',
          '6': 'scheduled.daySat',
        }
        const day = (d: string) => (dayKeys[d] ? t(dayKeys[d]) : d)
        // A range ("1-5", what the Weekdays option saves) reads as "Mon–Fri".
        const days = dow.split(',').map((d: string) => d.split('-').map(day).join('–')).join(', ')
        return t('scheduled.daysAt', { days, time })
      }
      // Several dates ("1,15") read as "1, 15".
      if (dom.includes(',')) return t('scheduled.monthlyOnDays', { days: dom.split(',').join(', '), time })
      return t('scheduled.monthlyOn', { day: dom, time })
    }

    return cron
  }

  return { getCronLabel }
}
