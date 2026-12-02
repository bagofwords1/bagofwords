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
        <span v-for="(p, i) in d.problems" :key="i" class="text-2xs text-gray-500 dark:text-gray-400">
          {{ problemText(p) }}
        </span>
      </div>
      <div class="flex items-center gap-1.5 shrink-0">
        <span class="text-2xs font-semibold px-1.5 py-px rounded-full bg-red-50 text-red-700 dark:bg-red-500/10 dark:text-red-300">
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
interface Problem { query?: string | null; table: string; column?: string | null; kind: string }
interface Dashboard { id: string; title: string; link: string; can_fix: boolean; problems: Problem[]; added?: Record<string, string[]> }

defineProps<{ dashboards: Dashboard[]; hidden: number }>()
const emit = defineEmits<{ (e: 'navigate'): void }>()

const { t } = useI18n()
const toast = useToast()
const opening = ref<string | null>(null)

// Names inside a sentence keep their own direction (an English query name
// opening a Hebrew sentence), as utils/notifications.ts does for titles.
const iso = (s?: string | null) => '\u2068' + (s || '') + '\u2069'

function problemText(p: Problem): string {
  const query = iso(p.query)
  return p.kind === 'column_removed'
    ? t('notifications.dashboards.columnRemoved', { query, table: iso(p.table), column: iso(p.column) })
    : t('notifications.dashboards.tableRemoved', { query, table: iso(p.table) })
}

function fixPrompt(d: Dashboard): string {
  const lines = [t('notifications.dashboards.prompt.intro')]
  for (const p of d.problems) {
    lines.push(p.kind === 'column_removed'
      ? t('notifications.dashboards.prompt.columnRemoved', { query: p.query || '', table: p.table, column: p.column || '' })
      : t('notifications.dashboards.prompt.tableRemoved', { query: p.query || '', table: p.table }))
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
