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
          {{ $t('notifications.dashboards.resultChanged') }}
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

function problemLines(d: Dashboard): string[] {
  const out: string[] = []
  for (const p of d.problems) {
    const query = iso(p.query)
    if (p.kind === 'result_changed') {
      for (const i of p.issues || []) out.push(t('notifications.dashboards.issueLine', { query, issue: issueText(i, iso) }))
    } else if (p.kind === 'column_removed') {
      out.push(t('notifications.dashboards.columnRemoved', { query, table: iso(p.table), column: iso(p.column) }))
    } else {
      out.push(t('notifications.dashboards.tableRemoved', { query, table: iso(p.table) }))
    }
    // The schema diff's guess at what replaced it (same columns, same type).
    if (p.kind !== 'result_changed' && p.renamed_to) {
      out.push(t(p.renamed_to_inactive ? 'notifications.dashboards.renamedToInactive' : 'notifications.dashboards.renamedTo',
        { name: iso(p.renamed_to) }))
    }
    // What the query read from that table: what a replacement must provide.
    if (p.kind !== 'result_changed' && p.columns?.length) {
      out.push(t('notifications.dashboards.usedColumns', { columns: iso(p.columns.join(', ')) }))
    }
  }
  return out
}

function addedLines(d: Dashboard): string[] {
  if (!d.problems.some(p => p.kind !== 'result_changed')) return []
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
function fixPrompt(d: Dashboard): string {
  const P = 'notifications.dashboards.prompt.'
  const removed = d.problems.filter(p => p.kind !== 'result_changed')
  const changed = d.problems.filter(p => p.kind === 'result_changed')
  const queryNames = new Set(d.problems.map(p => p.query || ''))
  const when = d.detected_at
    ? new Date(d.detected_at).toLocaleString(locale.value, { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })
    : ''
  const where = [d.agent ? t(P + 'inAgent', { agent: d.agent }) : '', when ? t(P + 'detectedAt', { when }) : '']
    .filter(Boolean).join(' ')
  const lines: string[] = []

  if (removed.length) {
    lines.push(t(P + (queryNames.size === 1 ? 'introOne' : 'introMany'),
      { dashboard: d.title, n: queryNames.size, where: where ? ' ' + where : '' }), '')
    lines.push(t(P + 'removedHeading'))
    for (const p of removed) {
      const cols = (p.columns || []).join(', ')
      if (p.kind === 'column_removed') {
        lines.push(t(P + 'columnRemoved', { query: p.query || '', table: p.table || '', column: p.column || '' }))
      } else {
        lines.push(t(P + (cols ? 'tableRemovedCols' : 'tableRemoved'), { query: p.query || '', table: p.table || '', columns: cols }))
      }
      if (p.renamed_to) lines.push(t(P + 'renamedTo', { name: p.renamed_to }))
      if (p.renamed_to && p.renamed_to_inactive) lines.push(t(P + 'renamedInactive', { name: p.renamed_to }))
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
    await navigateTo({ path: `/reports/${reportId}`, query: { dashboard: d.id, prefill: fixPrompt(d) } })
  } finally {
    opening.value = null
  }
}
</script>
