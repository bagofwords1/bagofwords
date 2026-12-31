// How a watch reads: its rule, value, schedule and state, in the reader's
// language. Shared by the Watches tab, the chat cards and the inbox.
// Server-side counterpart for email and chat: backend app/services/watch_text.py.
export type WatchColumnType = 'number' | 'text' | 'date' | 'bool'
export interface WatchCondition { column: string; type: WatchColumnType; op: string; value?: any; unit?: 'hours' | 'days' | null }
export interface WatchRule { has_rows?: boolean; match?: 'all' | 'any'; rows?: 'latest' | 'any' | 'sum' | 'avg'; conditions: WatchCondition[] }
export interface WatchValue { items?: { column: string; value: any }[]; matched_rows?: number; total_rows?: number; rows?: any[] }

type T = (key: string, params?: Record<string, any>) => string

export const WATCH_OPERATORS: Record<WatchColumnType, string[]> = {
  number: ['lt', 'gt', 'eq', 'ne'],
  text: ['eq', 'ne', 'contains', 'not_contains'],
  date: ['older_than', 'before', 'after'],
  bool: ['is_true', 'is_false'],
}

// Column names and values come from the data: isolated, so a Hebrew sentence
// around a Latin name keeps its order. Render these texts without <bdi>.
const isolated = (v: string) => `\u2068${v}\u2069`

export function watchNumber(v: any): string {
  return typeof v === 'number' && Number.isFinite(v) ? v.toLocaleString(undefined, { maximumFractionDigits: 4 }) : String(v)
}

// A stored moment ("2026-12-30T06:10:00") reads as a date and time, not as ISO.
export function watchCell(v: any, t: T): string {
  if (v === null || v === undefined || v === '') return t('watches.emptyValue')
  if (typeof v === 'string') {
    const m = v.match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/)
    if (m) return m[2] === '00:00' ? m[1] : `${m[1]} ${m[2]}`
  }
  return watchNumber(v)
}

export function ruleText(rule: WatchRule | null | undefined, t: T): string {
  if (!rule) return ''
  if (rule.has_rows) return t('watches.rule.has_rows')
  return (rule.conditions || []).map((c) =>
    t(`watches.rule.${c.op === 'older_than' ? `older_than_${c.unit || 'days'}` : c.op}`, { c: isolated(c.column), v: isolated(watchNumber(c.value)) }),
  ).join(` ${t(rule.match === 'any' ? 'watches.rule.or' : 'watches.rule.and')} `)
}

export function valueText(value: WatchValue | null | undefined, t: T): string {
  const parts = (value?.items || []).map((i) => t('watches.valueIs', { column: isolated(i.column), value: isolated(watchCell(i.value, t)) }))
  const n = value?.matched_rows || 0
  if (n && (n > 1 || !parts.length)) parts.push(n === 1 ? t('watches.oneRow') : t('watches.manyRows', { count: watchNumber(n) }))
  return parts.join(', ')
}

/** The one figure a list row shows; empty when there is none to show. */
export function headlineValue(rule: WatchRule, value: WatchValue | null | undefined, t: T): string {
  if (!value) return ''
  if (rule?.has_rows) return watchNumber(value.matched_rows || 0)
  const first = value.items?.[0]
  return first ? watchCell(first.value, t) : ''
}

/** A daily cron as the form's controls show it; null when they can't
 *  ("the 1st of the month", "MON-FRI"), so that saving never rewrites it. */
export function dailySchedule(cron: string): { time: string; dayMode: '*' | '1-5' | 'set'; days: number[] } | null {
  const m = cron.trim().match(/^(\d{1,2}) (\d{1,2}) \* \* (\*|1-5|[0-6](?:,[0-6])*)$/)
  if (!m) return null
  const dayMode = m[3] === '*' || m[3] === '1-5' ? m[3] : 'set'
  return {
    time: `${m[2].padStart(2, '0')}:${m[1].padStart(2, '0')}`, dayMode,
    days: dayMode === 'set' ? m[3].split(',').map(Number) : [1],
  }
}

export const WATCH_STATUS_CLASS: Record<string, string> = {
  tripped: 'bg-amber-50 text-amber-800 dark:bg-amber-950/40 dark:text-amber-200',
  normal: 'bg-green-50 text-green-700 dark:bg-green-950/40 dark:text-green-300',
  error: 'bg-red-50 text-red-700 dark:bg-red-950/40 dark:text-red-300',
  other: 'bg-surface-muted text-ink-muted',
}
export const watchStatusClass = (status: string) => WATCH_STATUS_CLASS[status] || WATCH_STATUS_CLASS.other
