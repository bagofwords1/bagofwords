// The agent's rule for tables that appear on a connection after setup, as
// GET /data_sources/{id}/new-tables returns it per connection.
export interface FoundTables {
  at: string
  activated: string[]
  inactive: string[]
  activated_count: number
  inactive_count: number
}
export interface NewTablesRule {
  connection_id: string
  connection_name: string
  connection_type: string
  personal_sign_in: boolean
  auto_activate: boolean
  include: string[]
  exclude: string[]
  last_found: FoundTables | null
}

type T = (key: string, params?: Record<string, any>) => string

// Names and patterns keep their own direction inside an RTL sentence.
const isolate = (s: string) => `\u2068${s}\u2069`
const MAX_SHOWN = 3
function listed(patterns: string[]): string {
  const more = patterns.length - MAX_SHOWN
  return isolate(patterns.slice(0, MAX_SHOWN).join(', ') + (more > 0 ? `, +${more}` : ''))
}

/** One sentence saying what happens to new tables; null when nothing does. */
export function describeRules(rules: NewTablesRule[], t: T): string | null {
  const on = rules.filter(r => r.auto_activate)
  if (!on.length) return null
  if (on.length > 1) return t('newTables.summaryMany', { n: on.length })
  const [rule] = on
  const variant = rule.include.length ? (rule.exclude.length ? 'Both' : 'Include') : (rule.exclude.length ? 'Exclude' : 'All')
  return t(`newTables.summary${variant}`, {
    connection: isolate(rule.connection_name), include: listed(rule.include), exclude: listed(rule.exclude),
  })
}

// What a refresh found stays on the page until it is dismissed, or is old news.
export const FOUND_MAX_AGE_DAYS = 14

export function freshFinds(rules: NewTablesRule[], dismissed: Record<string, string>, now = Date.now()): NewTablesRule[] {
  return rules.filter((r) => {
    if (!r.last_found || dismissed[r.connection_id] === r.last_found.at) return false
    const age = now - new Date(r.last_found.at).getTime()
    return age < FOUND_MAX_AGE_DAYS * 86_400_000
  })
}
