<!-- A dashboard of Monitoring > Dashboards: what it is, what it reads, and who opens it. -->
<template>
    <USlideover :model-value="open" :ui="{ width: 'w-screen max-w-2xl', background: 'bg-surface dark:bg-surface', wrapper: 'z-modal' }" @update:model-value="$emit('close')" @after-leave="$emit('closed')">
        <div class="h-full flex flex-col" data-testid="dashboard-drawer">
            <header class="px-6 pt-5 border-b border-line">
                <div class="flex items-start gap-3">
                    <div class="min-w-0 flex-1">
                        <DialogTitle class="text-lg font-semibold text-ink break-words"><bdi>{{ title }}</bdi></DialogTitle>
                        <p class="text-xs text-ink-muted mt-0.5">{{ typeLabel }}</p>
                    </div>
                    <UButton
                        :to="`/d/${dashboard.id}`"
                        target="_blank"
                        color="white"
                        size="sm"
                        trailing-icon="i-heroicons-arrow-top-right-on-square"
                        data-testid="dashboard-open"
                    >{{ $t('monitoring.dashboards.openDashboard') }}</UButton>
                    <UButton color="gray" variant="ghost" size="sm" icon="i-heroicons-x-mark" :aria-label="$t('common.close')" data-testid="dashboard-drawer-close" @click="$emit('close')" />
                </div>
                <div class="mt-4 flex gap-6" role="tablist" :aria-label="title" @keydown="onTabKey">
                    <button
                        v-for="option in tabs"
                        :id="`dashboard-tab-${option.value}`"
                        :key="option.value"
                        type="button"
                        role="tab"
                        class="-mb-px pb-2.5 text-sm font-medium border-b-2"
                        :class="tab === option.value ? 'border-blue-500 text-ink' : 'border-transparent text-ink-muted hover:text-ink'"
                        :aria-selected="tab === option.value"
                        :aria-controls="`dashboard-panel-${option.value}`"
                        :tabindex="tab === option.value ? 0 : -1"
                        :data-testid="`dashboard-tab-${option.value}`"
                        @click="tab = option.value"
                    >{{ option.label }}</button>
                </div>
            </header>

            <div :id="`dashboard-panel-${tab}`" ref="panel" class="flex-1 overflow-y-auto px-6 py-5" role="tabpanel" :aria-labelledby="`dashboard-tab-${tab}`">
                <template v-if="tab === 'details'">
                    <dl class="grid grid-cols-[minmax(7rem,auto)_1fr] gap-x-6 gap-y-2.5 text-sm" data-testid="dashboard-facts">
                        <template v-for="fact in facts" :key="fact.key">
                            <dt class="text-ink-muted">{{ fact.label }}</dt>
                            <dd class="text-ink min-w-0 break-words"><bdi>{{ fact.value }}</bdi></dd>
                        </template>
                        <dt class="text-ink-muted">{{ $t('monitoring.dashboards.colAgents') }}</dt>
                        <dd class="flex flex-wrap gap-x-4 gap-y-1 text-ink min-w-0">
                            <span v-for="agent in dashboard.agents" :key="agent.id" class="inline-flex items-center gap-1.5 min-w-0">
                                <DataSourceIcon :type="agent.type" :icon-token="agent.icon_token" class="h-4 w-auto shrink-0" />
                                <bdi class="truncate">{{ agent.name }}</bdi>
                            </span>
                            <span v-if="!dashboard.agents.length">{{ $t('monitoring.dashboards.noSources') }}</span>
                        </dd>
                    </dl>

                    <section class="mt-7">
                        <div class="flex items-baseline justify-between gap-3 mb-3">
                            <h3 class="text-sm font-semibold text-ink">{{ $t('artifactResources.views') }} <span class="font-normal text-ink-muted">· {{ periodLabel }}</span></h3>
                            <button type="button" class="text-xs text-blue-600 dark:text-blue-400 hover:underline" data-testid="dashboard-see-analytics" @click="showAnalytics">{{ $t('monitoring.dashboards.seeAnalytics') }}</button>
                        </div>
                        <DashboardViewTiles :analytics="analytics" />
                        <p v-if="analyticsFailed" class="mt-2 text-xs text-red-600 dark:text-red-400">{{ $t('artifactResources.failed') }}</p>
                        <p class="mt-2 text-xs text-ink-muted">{{ dashboard.last_viewed_at ? $t('monitoring.dashboards.lastViewedAt', { when: relativeTime(dashboard.last_viewed_at) }) : $t('monitoring.dashboards.neverViewed') }}</p>
                    </section>

                    <section class="mt-7" :aria-busy="lineageLoading">
                        <h3 class="text-sm font-semibold text-ink mb-3">{{ $t('monitoring.dashboards.colSources') }}</h3>
                        <div v-if="lineageLoading" class="flex justify-center py-8"><Spinner class="size-5 text-ink-muted" /></div>
                        <p v-else-if="!lineage" class="text-sm text-red-600 dark:text-red-400">{{ $t('monitoring.dashboards.sourcesFailed') }}</p>
                        <template v-else>
                            <div v-if="reason" class="mb-3 rounded-lg border border-amber-200 dark:border-amber-900/60 bg-amber-50 dark:bg-amber-950/40 px-4 py-3 text-amber-800 dark:text-amber-200" data-testid="dashboard-not-recorded">
                                <p class="text-sm font-medium">{{ $t('monitoring.dashboards.notRecordedTitle') }}</p>
                                <p class="text-xs mt-1">{{ $t(`monitoring.dashboards.reasons.${reason}`) }}</p>
                            </div>
                            <p v-if="!lineage.queries.length" class="text-sm text-ink-muted">{{ $t('monitoring.dashboards.noQueries') }}</p>
                            <ul v-else class="space-y-3">
                                <DashboardQuerySources v-for="query in lineage.queries" :key="query.id" :query="query" :explained="!!reason" @filter="$emit('filter', $event)" />
                            </ul>
                        </template>
                    </section>
                </template>

                <template v-else>
                    <p class="mb-4 text-sm text-ink-muted">{{ periodLabel }}</p>
                    <p v-if="analyticsFailed" class="mb-4 text-sm text-red-600 dark:text-red-400">{{ $t('artifactResources.failed') }}</p>
                    <DashboardAnalyticsPanel :dashboard-id="dashboard.id" :analytics="analytics" :start="start" :end="end" />
                </template>
            </div>
        </div>
    </USlideover>
</template>

<script setup lang="ts">
import { DialogTitle } from '@headlessui/vue'
import DashboardAnalyticsPanel from '~/components/monitoring/DashboardAnalyticsPanel.vue'
import DashboardQuerySources from '~/components/monitoring/DashboardQuerySources.vue'
import DashboardViewTiles from '~/components/monitoring/DashboardViewTiles.vue'
import DataSourceIcon from '~/components/DataSourceIcon.vue'
import Spinner from '~/components/Spinner.vue'
import type { DashboardAnalytics, DashboardLineage, DashboardSource, MonitoredDashboard } from '~/utils/monitoredDashboard'

type Tab = 'details' | 'analytics'

const props = defineProps<{
    open: boolean
    dashboard: MonitoredDashboard
    title: string
    typeLabel: string
    sharedWith: string
    periodLabel: string
    start: string            // '' for all time
    end: string
    agentIds: string[]       // the page's agent filter: what "N dashboards" counts among
}>()
// `closed`: it has slid out.
defineEmits<{ close: []; closed: []; filter: [source: DashboardSource] }>()

const { t, d } = useI18n()
const { relativeTime } = useRelativeTime()

const tab = ref<Tab>('details')
const panel = ref<HTMLElement | null>(null)
const tabs = computed<{ value: Tab; label: string }[]>(() => [
    { value: 'details', label: t('monitoring.dashboards.tabDetails') },
    { value: 'analytics', label: t('artifactResources.analytics') },
])
const focusTab = (value: Tab) => {
    tab.value = value
    nextTick(() => document.getElementById(`dashboard-tab-${value}`)?.focus())
}
const onTabKey = (event: KeyboardEvent) => {
    if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return
    event.preventDefault()
    focusTab(tab.value === 'details' ? 'analytics' : 'details')
}
const showAnalytics = () => focusTab('analytics')
watch(tab, () => { if (panel.value) panel.value.scrollTop = 0 })

const lineage = ref<DashboardLineage | null>(null)
const lineageLoading = ref(true)
const loadLineage = async () => {
    const query = props.agentIds.length ? `?data_source_ids=${encodeURIComponent(props.agentIds.join(','))}` : ''
    const res = await useMyFetch<DashboardLineage>(`/api/console/dashboards/${encodeURIComponent(props.dashboard.id)}/sources${query}`)
    lineage.value = (res.data.value as DashboardLineage | null) || null
    lineageLoading.value = false
}

const analytics = ref<DashboardAnalytics | null>(null)
const analyticsFailed = ref(false)
const loadAnalytics = async () => {
    // Both ends included. All time asks for more days than the counters keep.
    const days = props.start ? Math.round((Date.parse(props.end) - Date.parse(props.start)) / 86_400_000) + 1 : 3660
    const res = await useMyFetch<DashboardAnalytics>(`/api/artifacts/${encodeURIComponent(props.dashboard.id)}/runtime/analytics?days=${days}`)
    analytics.value = (res.data.value as DashboardAnalytics | null) || null
    analyticsFailed.value = !analytics.value
}
onMounted(() => { loadLineage(); loadAnalytics() })

const published = computed(() => {
    if (!lineage.value?.published_at) return lineageLoading.value ? '…' : '—'
    const date = d(new Date(lineage.value.published_at), 'short')
    return lineage.value.published_by ? t('monitoring.dashboards.byPerson', { date, name: lineage.value.published_by }) : date
})
const facts = computed(() => [
    { key: 'owner', label: t('monitoring.dashboards.colOwner'), value: props.dashboard.owner_name || props.dashboard.owner_email || '—' },
    { key: 'shared', label: t('monitoring.dashboards.colSharedWith'), value: props.sharedWith },
    { key: 'created', label: t('monitoring.dashboards.kpiCreated'), value: d(new Date(props.dashboard.created_at), 'short') },
    { key: 'published', label: t('monitoring.dashboards.lastPublished'), value: published.value },
])

// Said once, above the queries, when the same thing explains all of them.
const reason = computed(() => {
    const reasons = new Set((lineage.value?.queries || []).map(q => q.reason || null))
    return reasons.size === 1 ? [...reasons][0] : null
})
</script>
