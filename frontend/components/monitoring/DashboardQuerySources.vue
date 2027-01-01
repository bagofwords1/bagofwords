<!-- One query of a published dashboard: the tables and files behind it. -->
<template>
    <li class="border border-line rounded-lg overflow-hidden" data-testid="dashboard-query">
        <div class="px-4 py-3 bg-surface-subtle flex items-baseline justify-between gap-3">
            <h4 class="text-sm font-medium text-ink min-w-0 break-words"><bdi>{{ query.title || $t('monitoring.dashboards.untitled') }}</bdi></h4>
            <span v-if="query.agents.length" class="text-xs text-ink-muted shrink-0 max-w-[50%] truncate"><bdi>{{ query.agents.join(', ') }}</bdi></span>
        </div>

        <ul v-if="query.sources.length" class="divide-y divide-line-subtle">
            <li v-for="source in query.sources" :key="source.key" class="px-4 py-3 flex items-start gap-3" data-testid="dashboard-source">
                <UIcon v-if="source.kind === 'file'" name="i-heroicons-document-text" class="mt-0.5 size-4 shrink-0 text-ink-muted" />
                <UIcon v-else name="i-heroicons-table-cells" class="mt-0.5 size-4 shrink-0 text-ink-muted" />
                <div class="min-w-0 flex-1">
                    <div class="flex items-center gap-2 flex-wrap">
                        <span class="text-sm font-mono break-all" :class="source.available ? 'text-ink' : 'text-ink-muted'"><bdi>{{ nameOf(source) }}</bdi></span>
                        <UBadge v-if="!source.certain" size="xs" color="gray" variant="subtle" :title="$t('monitoring.dashboards.mayReadHint')">{{ $t('monitoring.dashboards.mayRead') }}</UBadge>
                    </div>
                    <p class="text-xs text-ink-muted mt-0.5">{{ originOf(source) }}</p>
                    <p v-if="source.columns.length" class="text-xs text-ink-2 mt-1 break-words" data-testid="dashboard-source-columns">
                        <bdi>{{ $t('monitoring.dashboards.columnsUsed', { names: source.columns.join(', ') }) }}</bdi>
                    </p>
                </div>
                <button
                    v-if="source.name"
                    type="button"
                    class="mt-0.5 shrink-0 text-xs text-blue-600 dark:text-blue-400 hover:underline nums"
                    :aria-label="$t('monitoring.dashboards.showUsers', { name: source.name })"
                    :title="$t('monitoring.dashboards.showUsers', { name: source.name })"
                    data-testid="dashboard-source-users"
                    @click="$emit('filter', source)"
                >{{ $t('monitoring.dashboards.dashboardCount', { count: $n(source.dashboards) }, source.dashboards) }}</button>
            </li>
        </ul>

        <div v-if="notes.length" class="px-4 py-3 space-y-1 text-xs text-ink-2" :class="{ 'border-t border-line-subtle': query.sources.length }">
            <p v-for="note in notes" :key="note"><bdi>{{ note }}</bdi></p>
        </div>

        <details v-if="query.statements.length" class="border-t border-line-subtle" data-testid="dashboard-statement">
            <summary class="px-4 py-2 text-xs text-ink-muted cursor-pointer hover:text-ink">{{ $t('monitoring.dashboards.statement') }}</summary>
            <pre
                v-for="(statement, i) in query.statements"
                :key="i"
                dir="ltr"
                tabindex="0"
                class="mx-4 mb-3 p-3 rounded-md bg-surface-subtle text-xs text-ink-2 font-mono text-start whitespace-pre-wrap break-words max-h-72 overflow-y-auto"
            >{{ statement.trim() }}</pre>
        </details>
    </li>
</template>

<script setup lang="ts">
import type { DashboardQuery, DashboardSource } from '~/utils/monitoredDashboard'

// `explained`: why nothing is known is already said once for all the queries.
const props = defineProps<{ query: DashboardQuery; explained?: boolean }>()
defineEmits<{ filter: [source: DashboardSource] }>()
const { t } = useI18n()

const nameOf = (s: DashboardSource) => s.name || t('monitoring.dashboards.fileGone')
const originOf = (s: DashboardSource) => {
    const kind = t(s.kind === 'file' ? 'monitoring.dashboards.kindFile' : 'monitoring.dashboards.kindTable')
    if (s.kind === 'table') return `${kind} · ${s.available ? s.connection_name || '' : t('monitoring.dashboards.tableGone')}`.replace(/ · $/, '')
    if (!s.available) return kind
    if (s.origin === 'connector') return s.connection_name ? `${kind} · ${s.connection_name}` : kind
    return `${kind} · ${t(s.origin === 'artifact' ? 'monitoring.dashboards.originCreated' : 'monitoring.dashboards.originUpload')}`
}

const notes = computed(() => {
    const { query } = props
    const out: string[] = []
    if (query.saved_queries.length) out.push(t('monitoring.dashboards.savedQueries', { names: query.saved_queries.join(', ') }))
    if (query.reason) {
        if (!props.explained) out.push(t(`monitoring.dashboards.reasons.${query.reason}`))
    } else if (!query.sources.length) {
        out.push(t(query.statements.length ? 'monitoring.dashboards.noTableFound' : 'monitoring.dashboards.readsNothing'))
    }
    return out
})
</script>
