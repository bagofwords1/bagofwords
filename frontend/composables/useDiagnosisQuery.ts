// Owns the diagnosis explorer's state: the query string (the only page state,
// mirrored to the URL), the time range, sort, and everything fetched for the
// committed query. Parsing happens on every keystroke with no network; fetches
// happen only on commit (Enter, chip, builder, histogram click, time change,
// URL load). A stale response never overwrites a newer one.
import { tryParse, type ParseResult, type QueryError } from '~/utils/diagnosisQuery'
import { formatDurationMs } from '~/utils/formatDuration'
import type { JudgeStatus } from '~/utils/judge'

export interface Agent {
  id: string
  name: string
  type: string | null
  connector_key: string | null
  icon: string | null
}

export interface RunItem {
  id: string
  created_at: string
  // success | error | in_progress | stale | sigkill
  status: string
  // False until the finish hook or the startup sweep has written the rollup
  // columns: cost, tokens, model, tools, judge and feedback are unknown, not zero.
  indexed: boolean
  prompt: string
  error: string | null
  platform: string
  // The outside app the run came through (host application or OAuth app).
  origin_app?: { type: 'host_app' | 'oauth_app'; id: string; name: string | null } | null
  user: { id: string | null; name: string | null; email: string | null }
  agents: Agent[]
  /** Agents its calls worked on that the run is not credited with (failed, or a shared connection). */
  tried_agents?: (Agent & { calls: number; failed: number })[]
  /** The agent folder the run started in. */
  folder?: { id: string; name: string } | null
  report: { id: string | null; title: string | null; turn: number | null; turns: number | null }
  completion_id: string | null
  model: string | null
  provider: string | null
  tools: { total: number; failed: number }
  duration_ms: number | null
  tokens: number | null
  cost_usd: number | null
  cost_is_partial: boolean
  judge: {
    confidence: number | null
    /** Scores of the earlier judge; empty for runs the current one checked. */
    instructions: number | null
    context: number | null
    status: JudgeStatus | null
    version: number | null
    /** Problems the judge found and did not take back. */
    issues: string[]
  }
  user_reaction: string | null
  feedback: 'positive' | 'negative' | 'none'
  feedback_message: string | null
  eval: boolean
  matched_tool_call_ids: string[]
  // The run used a private connection and belongs to someone else: prompt and
  // report title are withheld; the row's metadata is not.
  content_withheld?: boolean
}

export interface ToolCall {
  id: string
  tool: string
  action: string | null
  status: string
  attempt: number
  max_retries: number
  duration_ms: number | null
  started_at: string | null
  error: string | null
  result_summary: string | null
  args_preview: string | null
  output_preview: string | null
  tables: string[]
  step_id: string | null
  content_withheld?: boolean
}

export interface Bucket { bucket: string; total: number; matched: number; matched_errors: number }
export interface ToolStat { tool: string; calls: number; errors: number; avg_ms: number | null }
export interface Problem { issue: string; runs: number; confirmed: number }
export interface Summary { matched: number; errors: number; users: number; cost_usd: number; p50_ms: number | null; unindexed: number }
export interface Facet { value: string; label: string; count: number }
export type Granularity = 'minute' | 'hour' | 'day' | 'week' | 'month'

// 'all' is the organization's whole history: the request carries no start/end
// and the server bounds it by the org's creation day (see console routes).
export type RangePreset = 'all' | '15m' | '1h' | '4h' | '24h' | '7d' | '30d' | '90d' | 'custom'
export interface TimeRange { preset: RangePreset; start: Date; end: Date }

const PRESET_MS: Record<Exclude<RangePreset, 'custom' | 'all'>, number> = {
  '15m': 15 * 60e3, '1h': 3600e3, '4h': 4 * 3600e3,
  '24h': 24 * 3600e3, '7d': 7 * 86400e3, '30d': 30 * 86400e3, '90d': 90 * 86400e3,
}

export function rangeForPreset(preset: RangePreset, custom?: { start: Date; end: Date }): TimeRange {
  if (preset === 'custom' && custom) return { preset, start: custom.start, end: custom.end }
  const end = new Date()
  if (preset === 'all') return { preset, start: new Date(0), end }
  const key = preset === 'custom' ? '30d' : preset
  return { preset: key, start: new Date(end.getTime() - PRESET_MS[key]), end }
}

// Custom bounds in local time: "YYYY-MM-DD" when the range is whole days,
// "YYYY-MM-DDTHH:MM" otherwise. (Not toISOString: that is the UTC day, a day
// early east of UTC.)
const pad = (n: number) => String(n).padStart(2, '0')
export const localDay = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
export const localMinute = (d: Date) => `${localDay(d)}T${pad(d.getHours())}:${pad(d.getMinutes())}`
const isDayStart = (d: Date) => d.getHours() === 0 && d.getMinutes() === 0 && d.getSeconds() === 0
const isDayEnd = (d: Date) => d.getHours() === 23 && d.getMinutes() === 59 && d.getSeconds() === 59

function encodeRange(r: TimeRange): string {
  if (r.preset !== 'custom') return r.preset
  if (isDayStart(r.start) && isDayEnd(r.end)) return `${localDay(r.start)}..${localDay(r.end)}`
  return `${localMinute(r.start)}..${localMinute(r.end)}`
}

function decodeRange(s: string | undefined): TimeRange {
  if (!s) return rangeForPreset('30d')
  if (s === 'all' || s in PRESET_MS) return rangeForPreset(s as RangePreset)
  const m = /^(\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2})?)\.\.(\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2})?)$/.exec(s)
  if (m) {
    const start = new Date(m[1].length > 10 ? m[1] + ':00' : m[1] + 'T00:00:00')
    const end = new Date(m[2].length > 10 ? m[2] + ':59.999' : m[2] + 'T23:59:59.999')
    if (!isNaN(start.getTime()) && !isNaN(end.getTime()) && end > start) return { preset: 'custom', start, end }
  }
  return rangeForPreset('30d')
}

export const useDiagnosisQuery = () => {
  const route = useRoute()
  const router = useRouter()

  // --- state ---------------------------------------------------------------
  const text = ref<string>(String(route.query.q ?? ''))          // what is in the bar
  const committed = ref<string>(text.value)                        // what the panels show
  const range = ref<TimeRange>(decodeRange(route.query.range as string | undefined))
  const sort = ref<string>(String(route.query.sort ?? 'created'))
  const dir = ref<'asc' | 'desc'>((route.query.dir as 'asc' | 'desc') ?? 'desc')

  const items = ref<RunItem[]>([])
  const nextCursor = ref<string | null>(null)
  const total = ref(0)
  const totalInRange = ref(0)
  const summary = ref<Summary | null>(null)
  const buckets = ref<Bucket[]>([])
  const granularity = ref<Granularity>('day')
  const stepMinutes = ref<number | null>(null)
  const tools = ref<ToolStat[]>([])
  const problems = ref<Problem[]>([])
  const canonical = ref('')
  const loading = ref(false)
  const loadingMore = ref(false)
  const serverError = ref<string | null>(null)
  const lastMs = ref<number | null>(null)

  // --- parse on every keystroke (zero network) ----------------------------
  const parsed = computed<{ result?: ParseResult; error?: QueryError }>(() => tryParse(text.value))
  const parseError = computed(() => parsed.value.error ?? null)
  const tokens = computed(() => parsed.value.result?.tokens ?? [])

  // --- fetch plumbing ------------------------------------------------------
  let seq = 0
  const tz = -new Date().getTimezoneOffset()

  const baseParams = (q: string): Record<string, string> => {
    const r = range.value
    // All time sends no bounds; the server fills in the org's lifetime.
    if (r.preset === 'all') return { q, tz: String(tz) }
    return { q, start: r.start.toISOString(), end: r.end.toISOString(), tz: String(tz) }
  }

  const encode = (params: Record<string, string>) => new URLSearchParams(params).toString()

  const syncUrl = () => {
    const query: Record<string, string> = {}
    if (committed.value) query.q = committed.value
    const r = encodeRange(range.value)
    if (r !== '30d') query.range = r
    if (sort.value !== 'created') query.sort = sort.value
    if (dir.value !== 'desc') query.dir = dir.value
    router.replace({ query })
  }

  // Runs what is in the bar, or `q` (refresh re-runs the committed query and
  // leaves unsubmitted typing alone).
  const run = async (q: string = text.value) => {
    if (tryParse(q).error) return
    committed.value = q
    // A relative range ("last hour") ends now on every run, so a new query or
    // a refresh sees the runs that arrived since the range was picked.
    if (range.value.preset !== 'custom') {
      range.value = rangeForPreset(range.value.preset)
      facetCache.clear()
    }
    syncUrl()
    const mine = ++seq
    loading.value = true
    serverError.value = null
    const started = performance.now()
    try {
      const url = `/api/console/diagnosis/runs?${encode({ ...baseParams(q), sort: sort.value, dir: dir.value, limit: '25' })}`
      const res = await useMyFetch<any>(url)
      if (mine !== seq) return
      if (res.error.value) {
        const detail = (res.error.value as any)?.data?.detail
        serverError.value = detail?.message || 'Request failed'
        return
      }
      const body = res.data.value
      items.value = body.items
      nextCursor.value = body.next_cursor
      total.value = body.total
      totalInRange.value = body.total_in_range
      summary.value = body.summary
      buckets.value = body.histogram.buckets
      granularity.value = body.histogram.granularity
      stepMinutes.value = body.histogram.step_minutes ?? null
      tools.value = body.tools
      problems.value = body.problems ?? []
      canonical.value = body.query.canonical
      lastMs.value = Math.round(performance.now() - started)
    } finally {
      if (mine === seq) loading.value = false
    }
  }

  const loadMore = async () => {
    if (!nextCursor.value || loadingMore.value) return
    loadingMore.value = true
    const mine = seq
    try {
      const url = `/api/console/diagnosis/runs?${encode({ ...baseParams(committed.value), sort: sort.value, dir: dir.value, limit: '25', cursor: nextCursor.value, include: 'items' })}`
      const res = await useMyFetch<any>(url)
      if (mine !== seq || res.error.value) return
      items.value = items.value.concat(res.data.value.items)
      nextCursor.value = res.data.value.next_cursor
    } finally {
      loadingMore.value = false
    }
  }

  // Facet lookups: debounced by the caller; cached per (field, prefix, range, q).
  const facetCache = new Map<string, Facet[]>()
  const facets = async (field: string, prefix = '', qWithoutTerm = committed.value): Promise<Facet[]> => {
    const key = `${field}|${prefix}|${encodeRange(range.value)}|${qWithoutTerm}`
    const hit = facetCache.get(key)
    if (hit) return hit
    const url = `/api/console/diagnosis/facets/${encodeURIComponent(field)}?${encode({ ...baseParams(qWithoutTerm), prefix })}`
    const res = await useMyFetch<Facet[]>(url)
    const out = res.error.value ? [] : (res.data.value as Facet[])
    facetCache.set(key, out)
    return out
  }

  const toolCalls = async (runIds: string[]): Promise<Record<string, ToolCall[]>> => {
    if (!runIds.length) return {}
    const res = await useMyFetch<Record<string, ToolCall[]>>(`/api/console/diagnosis/runs/tool_calls?run_ids=${runIds.join(',')}`)
    return res.error.value ? {} : (res.data.value as Record<string, ToolCall[]>)
  }

  const fieldsMeta = ref<any>(null)
  const loadFields = async () => {
    if (fieldsMeta.value) return fieldsMeta.value
    const res = await useMyFetch<any>('/api/console/diagnosis/fields')
    fieldsMeta.value = res.error.value ? null : res.data.value
    return fieldsMeta.value
  }

  // --- commits from the page -----------------------------------------------
  const setText = (v: string) => { text.value = v }
  const commit = (v: string) => { text.value = v; return run() }
  const setRange = (r: TimeRange) => { range.value = r; facetCache.clear(); return run() }
  const setSort = (s: string, d: 'asc' | 'desc') => { sort.value = s; dir.value = d; return run() }
  // The committed query again, with a relative range moved up to now.
  const refresh = () => { facetCache.clear(); return run(committed.value) }

  return {
    text, committed, range, sort, dir,
    items, nextCursor, total, totalInRange, summary, buckets, granularity, stepMinutes, tools, problems, canonical,
    loading, loadingMore, serverError, lastMs, parseError, tokens, tz,
    run, loadMore, facets, toolCalls, loadFields, fieldsMeta,
    setText, commit, setRange, setSort, refresh,
  }
}

// --- formatting shared by the components --------------------------------------
export function fmtDuration(ms: number | null | undefined, locale = 'en'): string {
  return ms == null ? '—' : formatDurationMs(ms, locale)
}

export function fmtTokens(n: number | null | undefined): string {
  if (n == null) return '—'
  if (n < 1000) return String(n)
  if (n < 1_000_000) return `${(n / 1000).toFixed(1)}k`
  return `${(n / 1_000_000).toFixed(2)}m`
}

export function fmtCost(usd: number | null | undefined, partial = false): string {
  if (usd == null) return '—'
  const s = usd < 0.01 && usd > 0 ? `$${usd.toFixed(4)}` : `$${usd.toFixed(2)}`
  return partial ? `~${s}` : s
}

export function fmtWhen(iso: string | null | undefined, locale = 'en'): string {
  if (!iso) return '—'
  const d = new Date(iso)
  return new Intl.DateTimeFormat(locale, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(d)
}

export function fmtTime(iso: string | null | undefined, locale = 'en'): string {
  if (!iso) return '—'
  return new Intl.DateTimeFormat(locale, { hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }).format(new Date(iso))
}
