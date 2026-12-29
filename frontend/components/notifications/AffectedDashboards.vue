<template>
  <div class="flex flex-col gap-1 text-xs" data-testid="affected-dashboards">
    <span class="text-2xs font-semibold uppercase tracking-wide text-ink-muted">
      {{ $t('notifications.dashboards.heading', { n: dashboards.length + hidden }) }}
    </span>
    <div
      v-for="d in dashboards"
      :key="d.id"
      class="flex flex-wrap items-start justify-between gap-x-2 gap-y-1 rounded-md border border-gray-100 dark:border-gray-800 px-2 py-1.5"
      data-testid="affected-dashboard"
    >
      <div class="flex flex-col gap-0.5 min-w-0">
        <NuxtLink :to="d.link" class="font-medium text-gray-800 dark:text-gray-200 hover:underline" dir="auto" @click="$emit('navigate')">
          {{ d.title }}
        </NuxtLink>
        <span v-for="(line, i) in problemLines(d)" :key="i" class="text-2xs text-gray-500 dark:text-gray-400">
          {{ line }}
        </span>
        <span
          v-for="(line, i) in showAdded ? addedLines(d) : []"
          :key="'a' + i"
          class="text-2xs text-gray-500 dark:text-gray-400"
          data-testid="affected-dashboard-added"
        >
          {{ line }}
        </span>
      </div>
      <div class="flex items-center gap-1.5 shrink-0">
        <span
          v-if="d.status === 'changed'"
          class="text-2xs font-semibold px-1.5 py-px rounded-full bg-amber-50 text-amber-700 dark:bg-amber-500/10 dark:text-amber-300"
        >
          {{ $t(isStale(d) ? 'notifications.dashboards.notUpdating' : 'notifications.dashboards.resultChanged') }}
        </span>
        <span v-else class="text-2xs font-semibold px-1.5 py-px rounded-full bg-red-50 text-red-700 dark:bg-red-500/10 dark:text-red-300">
          {{ $t('notifications.dashboards.willFail') }}
        </span>
        <UButton
          v-if="d.can_fix"
          size="2xs"
          color="blue"
          variant="soft"
          :loading="opening === d.id"
          data-testid="affected-dashboard-fix"
          @click.stop="fix(d)"
        >
          {{ $t('notifications.dashboards.fix') }}
        </UButton>
        <span v-else class="text-2xs text-ink-muted">{{ $t('notifications.dashboards.onlyEditors') }}</span>
      </div>
    </div>
    <p v-if="hidden > 0" class="text-2xs text-ink-muted" data-testid="affected-dashboards-hidden">
      {{ $t('notifications.dashboards.hidden', { n: hidden }) }}
    </p>
  </div>
</template>

<script setup lang="ts">
import { setComposerPrefill } from '~/utils/composerPrefill'

// The published dashboards a schema change breaks (backend
// app/services/dashboard_dependencies.py), as this reader may see them:
// names only for dashboards they can open, a count for the rest. "Fix with
// the agent" opens the dashboard's edit conversation with a prepared request
// typed into the box, not sent: the reader adds what only they know (a column
// renamed rather than dropped) and sends it.
// A result_changed problem (dashboard_type_check) lists what changed in the
// result's shape and which retyped columns the query reads.
interface Issue { kind: string; column?: string; from?: string; to?: string; reason?: string }
interface Retyped { table: string; column: string; from?: string; to?: string }
interface Problem {
  query?: string | null; table?: string; column?: string | null; kind: string
  columns?: string[]; renamed_to?: string | null; renamed_to_inactive?: boolean; issues?: Issue[]; retyped?: Retyped[]
  // A saved query the dashboard reads changed (backend entity_dependencies).
  entity?: string; ref?: string; reason?: string; failure?: string; sql?: string
  // The columns the dashboard's query shows readers today (a changed result).
  shown?: string[]
  // A connection the dashboard uses was removed from its agent or deleted
  // (backend connection_dependencies): the agent's connections left.
  connection?: string; agent?: string; remaining?: string[]
}
interface Dashboard {
  id: string; title: string; link: string; can_fix: boolean; status?: string
  problems: Problem[]; added?: Record<string, string[]>; added_tables?: string[]
  agent?: string | null; detected_at?: string | null
}

// showAdded: the notification carries no schema diff of its own (a
// dashboard owner's), so what the same change added is said here: a rename
// shows up as one thing removed and another added.
withDefaults(defineProps<{ dashboards: Dashboard[]; hidden: number; showAdded?: boolean }>(), { showAdded: false })
const emit = defineEmits<{ (e: 'navigate'): void }>()

const { t, locale } = useI18n()
const toast = useToast()
const opening = ref<string | null>(null)

// Names inside a sentence keep their own direction (an English query name
// opening a Hebrew sentence), as utils/notifications.ts does for titles.
const iso = (s?: string | null) => '\u2068' + (s || '') + '\u2069'

const ISSUE_KEYS: Record<string, string> = {
  failed: 'notifications.dashboards.issue.failed',
  column_missing: 'notifications.dashboards.issue.columnMissing',
  dtype_changed: 'notifications.dashboards.issue.dtypeChanged',
  nulls_appeared: 'notifications.dashboards.issue.nullsAppeared',
  sort_broken: 'notifications.dashboards.issue.sortBroken',
}

function issueText(i: Issue, wrap: (s?: string | null) => string): string {
  const key = ISSUE_KEYS[i.kind]
  if (!key) return ''
  return t(key, { column: wrap(i.column), from: wrap(i.from), to: wrap(i.to), reason: (i.reason || '').slice(0, 160) })
}

// One removed table or column that several queries read is one entry: the
// queries listed together, the rename hint once, the columns they read merged.
interface Removal {
  kind: string; table: string; column: string | null; queries: string[]; columns: string[]
  renamed_to?: string | null; renamed_to_inactive?: boolean
}

function removals(d: Dashboard): Removal[] {
  const groups = new Map<string, Removal>()
  for (const p of d.problems) {
    if (p.kind === 'result_changed') continue
    const key = `${p.kind}|${(p.table || '').toLowerCase()}|${(p.column || '').toLowerCase()}`
    let g = groups.get(key)
    if (!g) {
      g = { kind: p.kind, table: p.table || '', column: p.column || null, queries: [], columns: [],
            renamed_to: p.renamed_to, renamed_to_inactive: p.renamed_to_inactive }
      groups.set(key, g)
    }
    if (p.query && !g.queries.includes(p.query)) g.queries.push(p.query)
    for (const c of p.columns || []) if (!g.columns.includes(c)) g.columns.push(c)
  }
  for (const g of groups.values()) g.columns.sort()
  return [...groups.values()]
}

// A notice about a saved query the dashboard reads (entity_*), not a schema
// change: its own lines and its own Fix request.
const isEntity = (d: Dashboard) => d.problems.some(p => p.kind.startsWith('entity_'))

// Every problem is a saved query that no longer runs while the dashboard
// keeps its last result: not a changed result, a dashboard that stops updating.
const isStale = (d: Dashboard) => d.problems.length > 0
  && d.problems.every(p => p.kind === 'entity_fails' && p.reason === 'stale')

function entityWhat(p: Problem): string {
  if (p.kind === 'entity_unavailable') return p.reason === 'suggested' ? 'suggested' : 'unpublished'
  // A saved query that no longer runs breaks the dashboard only when it is
  // live; otherwise the dashboard keeps its last result ("stale").
  if (p.kind === 'entity_fails' && p.reason === 'stale') return 'stale'
  return p.kind.replace('entity_', '')
}

// One entry per saved query: the queries that read it together.
function entityGroups(d: Dashboard) {
  const groups = new Map<string, { p: Problem; queries: string[]; items: Problem[] }>()
  for (const p of d.problems) {
    if (!p.kind.startsWith('entity_')) continue
    const key = `${p.kind}|${p.entity}`
    const g = groups.get(key) || { p, queries: [], items: [] }
    if (p.query && !g.queries.includes(p.query)) g.queries.push(p.query)
    g.items.push(p)
    groups.set(key, g)
  }
  return [...groups.values()]
}

function entityLines(d: Dashboard): string[] {
  const out: string[] = []
  for (const { p, queries } of entityGroups(d)) {
    out.push(t(`notifications.dashboards.entity.${entityWhat(p)}`,
      { query: queries.map(q => iso(q)).join(', '), entity: iso(p.entity) }))
    for (const i of p.issues || []) out.push(issueText(i, iso))
  }
  return out
}

// A notice about a connection the dashboard uses (connection_*): its own
// lines and its own Fix request.
const isConnection = (d: Dashboard) => d.problems.some(p => p.kind.startsWith('connection_'))

// One entry per removed connection: the queries that use it together.
function connectionGroups(d: Dashboard) {
  const groups = new Map<string, { p: Problem; queries: string[]; refs: string[] }>()
  for (const p of d.problems) {
    if (!p.kind.startsWith('connection_')) continue
    const key = `${p.kind}|${p.agent}|${p.connection}`
    const g = groups.get(key) || { p, queries: [], refs: [] }
    if (p.query && !g.queries.includes(p.query)) g.queries.push(p.query)
    if (p.ref && !g.refs.includes(p.ref)) g.refs.push(p.ref)
    groups.set(key, g)
  }
  return [...groups.values()]
}

const connectionWhat = (p: Problem) => (p.kind === 'connection_deleted' ? 'deleted' : 'unlinked')

function connectionLines(d: Dashboard): string[] {
  return connectionGroups(d).map(({ p, queries }) => t(`notifications.dashboards.connection.${connectionWhat(p)}`,
    { query: queries.map(q => iso(q)).join(', '), connection: iso(p.connection), agent: iso(p.agent) }))
}

// The Fix request for a connection removed from the dashboard's agent, or
// deleted: which queries use it and how, what the agent has left, and how to
// fix: move them to another connection of the agent that has their tables,
// shown and approved first, else say so; the same output columns, asking
// rather than guessing, a draft, not a Publish.
function connectionFixPrompt(d: Dashboard): string {
  const P = 'notifications.dashboards.connectionPrompt.'
  const when = d.detected_at
    ? new Date(d.detected_at).toLocaleString(locale.value, { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })
    : ''
  const lines: string[] = []
  let anyLeft = false
  for (const { p, queries, refs } of connectionGroups(d)) {
    lines.push(t(P + 'intro', { dashboard: d.title, queries: queries.map(q => `"${q}"`).join(', '),
      connection: p.connection || '', agent: p.agent || '' }, Math.max(queries.length, 1)))
    lines.push(t(P + `what.${connectionWhat(p)}`, { when }))
    for (const ref of refs) lines.push(t(P + 'key', { ref }))
    const left = p.remaining || []
    if (left.length) anyLeft = true
    lines.push(left.length ? t(P + 'remaining', { names: left.join(', ') }) : t(P + 'noneLeft'))
    lines.push('')
  }
  lines.push(t('notifications.dashboards.prompt.please'))
  if (anyLeft) lines.push(t(P + 'stepOther'))
  lines.push(t(P + 'stepNone'), t('notifications.dashboards.prompt.stepColumns'),
    t('notifications.dashboards.prompt.stepAsk'), t('notifications.dashboards.entityPrompt.stepDraft'))
  let n = 0
  return lines.map(l => (l.startsWith('#. ') ? `${++n}. ${l.slice(3)}` : l)).join('\n')
}

function problemLines(d: Dashboard): string[] {
  if (isConnection(d)) return connectionLines(d)
  if (isEntity(d)) return entityLines(d)
  const out: string[] = []
  for (const p of d.problems) {
    if (p.kind !== 'result_changed') continue
    for (const i of p.issues || []) out.push(t('notifications.dashboards.issueLine', { query: iso(p.query), issue: issueText(i, iso) }))
  }
  for (const g of removals(d)) {
    const query = g.queries.map(q => iso(q)).join(', ')
    out.push(g.kind === 'column_removed'
      ? t('notifications.dashboards.columnRemoved', { query, table: iso(g.table), column: iso(g.column) })
      : t('notifications.dashboards.tableRemoved', { query, table: iso(g.table) }))
    // The schema diff's guess at what replaced it (same columns, same type).
    if (g.renamed_to) {
      out.push(t(g.renamed_to_inactive ? 'notifications.dashboards.renamedToInactive' : 'notifications.dashboards.renamedTo',
        { name: iso(g.renamed_to) }))
    }
    // What the queries read from that table: what a replacement must provide.
    if (g.columns.length) {
      out.push(t(g.queries.length > 1 ? 'notifications.dashboards.usedColumnsMany' : 'notifications.dashboards.usedColumns',
        { columns: iso(g.columns.join(', ')) }))
    }
  }
  return out
}

function addedLines(d: Dashboard): string[] {
  if (isEntity(d) || isConnection(d) || !d.problems.some(p => p.kind !== 'result_changed')) return []
  const out: string[] = []
  if (d.added_tables?.length) out.push(t('notifications.dashboards.addedTables', { tables: iso(d.added_tables.join(', ')) }))
  for (const [table, cols] of Object.entries(d.added || {})) {
    if (cols?.length) out.push(t('notifications.dashboards.addedColumns', { table: iso(table), columns: iso(cols.join(', ')) }))
  }
  if (!out.length) out.push(t('notifications.dashboards.nothingAdded'))
  return out
}

// The request typed into the edit conversation: what broke and where, what
// the same change added (a rename shows up as one removed and one added), and
// how to fix it: a replacement only if it fits, the same output columns, ask
// rather than guess, a draft, not a Publish. Older notifications lack the
// agent, the time or the columns read: those parts are left out.
// The Fix request for a saved query that changed: which queries read it, what
// happened to it, and how to fix: adapt to its new result, or replace it (an
// equivalent saved query, shown and approved first; else its SQL in the step,
// which a deleted one's notice carries), keeping the output columns, asking
// rather than guessing, a draft, not a Publish.
function entityFixPrompt(d: Dashboard): string {
  const P = 'notifications.dashboards.entityPrompt.'
  const when = d.detected_at
    ? new Date(d.detected_at).toLocaleString(locale.value, { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })
    : ''
  const lines: string[] = []
  const kinds = new Set<string>()
  let loses = false
  for (const { p, queries, items } of entityGroups(d)) {
    const what = entityWhat(p)
    kinds.add(what)
    lines.push(t(P + 'intro', { dashboard: d.title, queries: queries.map(q => `"${q}"`).join(', '), entity: p.entity || '' },
      queries.length))
    lines.push(t(P + `what.${what}`, { entity: p.entity || '', when }))
    for (const i of p.issues || []) lines.push('- ' + issueText(i, s => s || ''))
    // What each query shows readers today, and what its next refresh loses:
    // once the saved query changed, the agent only sees the new result.
    const gone = new Set((p.issues || []).filter(i => i.kind === 'column_missing' && i.column).map(i => i.column as string))
    for (const item of items) {
      if (!item.shown?.length) continue
      lines.push(t(P + 'shown', { query: item.query || '', columns: item.shown.join(', ') }))
      const lost = item.shown.filter(c => gone.has(c))
      if (lost.length) {
        loses = true
        lines.push(t(P + 'willLose', { query: item.query || '', columns: lost.join(', ') }))
      }
    }
    if (p.failure) lines.push(t(P + 'failure', { reason: p.failure }))
    if (p.sql) {
      // A deleted query's last definition, or a broken one's code as it is now.
      lines.push('', t(P + (p.kind === 'entity_deleted' ? 'definition' : 'currentCode'), { entity: p.entity || '' }),
        '```', p.sql, '```')
      if (p.columns?.length) lines.push(t(P + 'columns', { columns: p.columns.join(', ') }))
    }
    lines.push('')
  }
  lines.push(t('notifications.dashboards.prompt.please'))
  if (kinds.has('changed')) lines.push(t(P + 'stepAdapt'))
  if (loses) lines.push(t(P + 'stepLost'))
  if (kinds.has('suggested')) lines.push(t(P + 'stepWait'))
  // Broken saved query: the fix belongs in it; replacing it is the fallback.
  if (kinds.has('fails') || kinds.has('stale')) lines.push(t(P + 'stepFixQuery'))
  if (kinds.has('unpublished') || kinds.has('suggested') || kinds.has('deleted') || kinds.has('fails')
      || kinds.has('stale')) {
    lines.push(t(P + 'stepEquivalent'), t(P + 'stepInline'))
  }
  // Not "prepare a draft": the agent read that as "change nothing" (it has no
  // separate draft tool). Its edits here are the draft; only Publish reaches readers.
  lines.push(t('notifications.dashboards.prompt.stepColumns'), t('notifications.dashboards.prompt.stepAsk'),
    t(P + 'stepDraft'))
  let n = 0
  return lines.map(l => (l.startsWith('#. ') ? `${++n}. ${l.slice(3)}` : l)).join('\n')
}

function fixPrompt(d: Dashboard): string {
  if (isConnection(d)) return connectionFixPrompt(d)
  if (isEntity(d)) return entityFixPrompt(d)
  const P = 'notifications.dashboards.prompt.'
  const removed = d.problems.filter(p => p.kind !== 'result_changed')
  const changed = d.problems.filter(p => p.kind === 'result_changed')
  // The queries that stop working: those a removal breaks (a changed result
  // is said separately), each counted once, nameless ones not at all.
  const queryNames = new Set(removed.map(p => p.query).filter(Boolean))
  // A query with no title still stops working: never "0 queries".
  const broken = queryNames.size || removals(d).length
  const when = d.detected_at
    ? new Date(d.detected_at).toLocaleString(locale.value, { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })
    : ''
  const where = [d.agent ? t(P + 'inAgent', { agent: d.agent }) : '', when ? t(P + 'detectedAt', { when }) : '']
    .filter(Boolean).join(' ')
  const lines: string[] = []

  if (removed.length) {
    lines.push(t(P + (broken === 1 ? 'introOne' : 'introMany'),
      { dashboard: d.title, n: broken, where: where ? ' ' + where : '' }), '')
    lines.push(t(P + 'removedHeading'))
    for (const g of removals(d)) {
      const cols = g.columns.join(', ')
      const many = g.queries.length > 1
      const args = { query: g.queries[0] || '', queries: g.queries.map(q => `"${q}"`).join(', '),
                     table: g.table, column: g.column || '', columns: cols }
      if (g.kind === 'column_removed') {
        lines.push(t(P + (many ? 'columnRemovedMany' : 'columnRemoved'), args))
      } else {
        lines.push(t(P + (cols ? (many ? 'tableRemovedColsMany' : 'tableRemovedCols') : (many ? 'tableRemovedMany' : 'tableRemoved')), args))
      }
      if (g.renamed_to) lines.push(t(P + 'renamedTo', { name: g.renamed_to }))
      if (g.renamed_to && g.renamed_to_inactive) lines.push(t(P + 'renamedInactive', { name: g.renamed_to }))
    }
    lines.push('')
    const addedCols = Object.entries(d.added || {}).filter(([, cols]) => cols?.length)
    if (d.added_tables?.length || addedCols.length) {
      lines.push(t(P + 'addedHeading'))
      if (d.added_tables?.length) lines.push(t(P + 'addedTables', { tables: d.added_tables.join(', ') }))
      for (const [table, cols] of addedCols) lines.push(t(P + 'added', { table, columns: cols.join(', ') }))
    } else {
      lines.push(t(P + 'nothingAdded'))
    }
  }

  if (changed.length) {
    if (lines.length) lines.push('')
    lines.push(t(P + 'introChanged', { dashboard: d.title, where: where ? ' ' + where : '' }))
    const moves = new Map<string, Retyped>()
    for (const p of changed) for (const r of p.retyped || []) moves.set(`${r.table}.${r.column}`, r)
    for (const r of moves.values()) {
      lines.push(t(P + 'retyped', { table: r.table, column: r.column, from: r.from || '?', to: r.to || '?' }))
    }
    for (const p of changed) {
      for (const i of p.issues || []) lines.push(t(P + 'resultLine', { query: p.query || '', issue: issueText(i, s => s || '') }))
    }
  }

  lines.push('', t(P + 'please'))
  if (removed.length) lines.push(t(P + 'stepReplace'))
  if (changed.length) lines.push(t(P + 'stepRetype'))
  lines.push(t(P + 'stepColumns'), t(P + 'stepAsk'), t(P + 'stepDraft'))
  // Number the steps in order, whichever of the first two apply.
  let n = 0
  return lines.map(l => (l.startsWith('#. ') ? `${++n}. ${l.slice(3)}` : l)).join('\n')
}

async function fix(d: Dashboard) {
  if (opening.value) return
  opening.value = d.id
  try {
    const { data, error } = await useMyFetch(`/api/artifacts/${encodeURIComponent(d.id)}/edit`, { method: 'POST' })
    const reportId = (data.value as any)?.report_id
    if (error.value || !reportId) {
      toast.add({ title: t('notifications.dashboards.fixError'), color: 'red' })
      return
    }
    emit('navigate')
    setComposerPrefill(String(reportId), fixPrompt(d))
    await navigateTo({ path: `/sessions/${reportId}`, query: { dashboard: d.id, prefill: '1' } })
  } finally {
    opening.value = null
  }
}
</script>
