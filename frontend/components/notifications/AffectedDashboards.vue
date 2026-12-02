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
interface Problem { query?: string | null; table?: string; column?: string | null; kind: string; issues?: Issue[]; retyped?: Retyped[] }
interface Dashboard {
  id: string; title: string; link: string; can_fix: boolean; status?: string
  problems: Problem[]; added?: Record<string, string[]>
}

defineProps<{ dashboards: Dashboard[]; hidden: number }>()
const emit = defineEmits<{ (e: 'navigate'): void }>()

const { t } = useI18n()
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
  }
  return out
}

function fixPrompt(d: Dashboard): string {
  const plain = (s?: string | null) => s || ''
  const removed = d.problems.filter(p => p.kind !== 'result_changed')
  const changed = d.problems.filter(p => p.kind === 'result_changed')
  const lines: string[] = []
  if (removed.length) lines.push(t('notifications.dashboards.prompt.intro'))
  for (const p of removed) {
    lines.push(p.kind === 'column_removed'
      ? t('notifications.dashboards.prompt.columnRemoved', { query: p.query || '', table: p.table || '', column: p.column || '' })
      : t('notifications.dashboards.prompt.tableRemoved', { query: p.query || '', table: p.table || '' }))
  }
  if (changed.length) {
    if (lines.length) lines.push('')
    lines.push(t('notifications.dashboards.prompt.introChanged'))
    const moves = new Map<string, Retyped>()
    for (const p of changed) for (const r of p.retyped || []) moves.set(`${r.table}.${r.column}`, r)
    for (const r of moves.values()) {
      lines.push(t('notifications.dashboards.prompt.retyped', { table: r.table, column: r.column, from: r.from || '?', to: r.to || '?' }))
    }
    for (const p of changed) {
      for (const i of p.issues || []) lines.push(t('notifications.dashboards.prompt.resultLine', { query: p.query || '', issue: issueText(i, plain) }))
    }
  }
  for (const [table, cols] of Object.entries(d.added || {})) {
    if (cols?.length) lines.push(t('notifications.dashboards.prompt.added', { table, columns: cols.join(', ') }))
  }
  lines.push('', t('notifications.dashboards.prompt.ask'))
  return lines.join('\n')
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
