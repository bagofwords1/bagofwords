<template>
    <div class="space-y-6" data-testid="dashboard-analytics">
        <DashboardViewTiles :analytics="analytics" />

        <p v-if="split" class="text-xs text-ink-muted" data-testid="dashboard-view-split">{{ split }}</p>

        <section v-if="analytics?.views && buckets.length">
            <div class="flex items-baseline justify-between gap-3">
                <h3 class="text-sm font-medium text-ink">{{ $t(weekly ? 'monitoring.dashboards.viewsPerWeek' : 'monitoring.dashboards.viewsPerDay') }}</h3>
                <span class="text-xs text-ink-muted nums" data-testid="dashboard-chart-readout">{{ readout }}</span>
            </div>
            <!-- Time runs left to right in every language, as in the other charts. -->
            <div dir="ltr" class="mt-3">
                <div
                    class="flex items-end gap-[2px] h-32 border-b border-line"
                    role="img"
                    :aria-label="chartLabel"
                    data-testid="dashboard-chart"
                    @mouseleave="hovered = null"
                >
                    <div
                        v-for="bucket in buckets"
                        :key="bucket.from"
                        class="group flex-1 h-full flex items-end min-w-0"
                        @mouseenter="hovered = bucket"
                    >
                        <div
                            class="w-full rounded-t-sm bg-blue-500 dark:bg-blue-400 group-hover:bg-blue-700 dark:group-hover:bg-blue-200"
                            :style="{ height: bucket.views ? `max(2px, ${(bucket.views / highest) * 100}%)` : '0' }"
                        />
                    </div>
                </div>
                <div class="mt-1.5 flex justify-between text-xs text-ink-muted nums">
                    <span dir="auto">{{ day(buckets[0]!.from) }}</span>
                    <span dir="auto">{{ day(buckets[buckets.length - 1]!.to) }}</span>
                </div>
            </div>
        </section>
        <p v-else-if="analytics" class="text-sm text-ink-muted">{{ $t('monitoring.dashboards.noViews') }}</p>

        <section data-testid="dashboard-viewers">
            <h3 class="text-sm font-medium text-ink">{{ $t('artifactResources.whoViewed') }}</h3>
            <div v-if="viewers.length" class="mt-3 border border-line rounded-lg overflow-hidden">
                <table class="w-full text-sm nums">
                    <thead class="bg-surface-subtle text-xs text-ink-muted">
                        <tr>
                            <th class="px-3 py-2 font-medium text-start">{{ $t('artifactResources.person') }}</th>
                            <th class="px-3 py-2 font-medium text-end">{{ $t('artifactResources.visits') }}</th>
                            <th class="px-3 py-2 font-medium text-start">{{ $t('monitoring.dashboards.colLastViewed') }}</th>
                        </tr>
                    </thead>
                    <tbody class="divide-y divide-line-subtle">
                        <tr v-for="viewer in viewers" :key="viewer.id" data-testid="dashboard-viewer">
                            <td class="px-3 py-2 text-ink"><bdi>{{ viewer.name || viewer.email }}</bdi>
                                <span v-if="viewer.name" class="block text-xs text-ink-muted"><bdi>{{ viewer.email }}</bdi></span></td>
                            <td class="px-3 py-2 text-end font-medium text-ink">{{ $n(viewer.visits) }}</td>
                            <td class="px-3 py-2 text-ink-2 whitespace-nowrap" :title="new Date(viewer.last_visited_at).toLocaleString()">{{ relativeTime(viewer.last_visited_at) }}</td>
                        </tr>
                    </tbody>
                </table>
            </div>
            <p v-else-if="viewersFailed" class="mt-2 text-sm text-red-600 dark:text-red-400">{{ $t('artifactResources.failed') }}</p>
            <p v-else-if="!viewersLoading" class="mt-2 text-sm text-ink-muted">{{ $t('artifactResources.noViewers') }}</p>
            <UButton
                v-if="viewers.length < viewersTotal"
                class="mt-3"
                size="xs"
                color="gray"
                variant="solid"
                :loading="viewersLoading"
                data-testid="dashboard-viewers-more"
                @click="loadViewers"
            >{{ $t('artifactResources.moreViewers', { count: $n(viewersTotal - viewers.length) }) }}</UButton>
            <p class="mt-3 text-xs text-ink-muted">{{ $t('monitoring.dashboards.visitsTotal') }} {{ $t('artifactResources.viewersNote') }}</p>
        </section>
    </div>
</template>

<script setup lang="ts">
import DashboardViewTiles from '~/components/monitoring/DashboardViewTiles.vue'
import { viewBuckets, type DashboardAnalytics, type ViewBucket } from '~/utils/monitoredDashboard'

interface Viewer { id: string; name?: string | null; email?: string | null; visits: number; last_visited_at: string }

const props = defineProps<{ dashboardId: string; analytics: DashboardAnalytics | null; start: string; end: string }>()

const { t, n, d } = useI18n()
const { relativeTime } = useRelativeTime()

const buckets = computed(() => (props.analytics ? viewBuckets(props.analytics.daily, props.start, props.end) : []))
const weekly = computed(() => buckets.value.some(b => b.from !== b.to))
const highest = computed(() => Math.max(1, ...buckets.value.map(b => b.views)))
const hovered = ref<ViewBucket | null>(null)

// The days are UTC days: written as such, wherever the reader is.
const day = (iso: string) => d(new Date(iso), { month: 'short', day: 'numeric', timeZone: 'UTC' })
const span = (b: ViewBucket) => (b.from === b.to ? day(b.from) : `${day(b.from)} – ${day(b.to)}`)
const busiest = computed(() => {
    const top = buckets.value.reduce((a, b) => (b.views > a.views ? b : a))
    return t('monitoring.dashboards.busiest', { date: span(top), count: n(top.views) })
})
const readout = computed(() => (hovered.value ? `${span(hovered.value)}: ${n(hovered.value.views)}` : busiest.value))
const chartLabel = computed(() => `${t(weekly.value ? 'monitoring.dashboards.viewsPerWeek' : 'monitoring.dashboards.viewsPerDay')}. ${busiest.value}`)

const split = computed(() => {
    const a = props.analytics
    if (!a?.views) return ''
    const parts = [t('monitoring.dashboards.viewSplit', { signedIn: n(a.signedInViews), anonymous: n(a.views - a.signedInViews) })]
    if (a.surfaces.embedded) parts.push(t('monitoring.dashboards.insideReport', { count: n(a.surfaces.embedded) }))
    return parts.join(' · ')
})

const viewers = ref<Viewer[]>([])
const viewersTotal = ref(0)
const viewersLoading = ref(false)
const viewersFailed = ref(false)
const loadViewers = async () => {
    if (viewersLoading.value) return
    viewersLoading.value = true
    const res = await useMyFetch<{ items: Viewer[]; total_items: number }>(
        `/api/artifacts/${encodeURIComponent(props.dashboardId)}/runtime/viewers?limit=10&offset=${viewers.value.length}`)
    viewersLoading.value = false
    const page = res.data.value as { items: Viewer[]; total_items: number } | null
    viewersFailed.value = !page
    if (!page) return
    // Someone may have moved between pages since the last one.
    const seen = new Set(viewers.value.map(v => v.id))
    viewers.value.push(...page.items.filter(v => !seen.has(v.id)))
    viewersTotal.value = page.items.length ? page.total_items : viewers.value.length
}
onMounted(loadViewers)
</script>
