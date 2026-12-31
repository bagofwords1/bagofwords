<template>
    <dl class="grid grid-cols-3 border border-line rounded-lg divide-x divide-line rtl:divide-x-reverse" data-testid="dashboard-view-tiles">
        <div v-for="tile in tiles" :key="tile.key" class="px-4 py-3 min-w-0 flex flex-col-reverse justify-end" :title="tile.hint" :data-testid="`dashboard-tile-${tile.key}`">
            <dt class="text-xs text-ink-muted mt-0.5">{{ tile.label }}</dt>
            <dd class="text-xl font-semibold text-ink nums">{{ tile.value }}</dd>
        </div>
    </dl>
</template>

<script setup lang="ts">
import type { DashboardAnalytics } from '~/utils/monitoredDashboard'

const props = defineProps<{ analytics: DashboardAnalytics | null }>()
const { t, n } = useI18n()

const tiles = computed(() => {
    const a = props.analytics
    const show = (value?: number) => (value === undefined ? '—' : n(value, { maximumFractionDigits: 1 }))
    return [
        { key: 'views', label: t('monitoring.dashboards.colTotalViews'), value: show(a?.views) },
        { key: 'viewers', label: t('monitoring.dashboards.signedInViewers'), value: show(a?.authenticatedViewers) },
        {
            key: 'per-viewer', label: t('monitoring.dashboards.viewsPerViewer'), hint: t('monitoring.dashboards.viewsPerViewerHint'),
            value: a?.authenticatedViewers ? show(a.signedInViews / a.authenticatedViewers) : '—',
        },
    ]
})
</script>
