<template>
    <div class="mt-6">
        <DateRangePicker :selected-period="selectedPeriod" :date-range="dateRange" @period-change="handlePeriodChange">
            <AgentSelector :collapsed="false" :show-text="true" :show-label="false" console-scope />
            <span class="ms-auto text-xs text-ink-muted">{{ $t('monitoring.dashboards.adminsOnly') }}</span>
        </DateRangePicker>

        <div class="grid grid-cols-2 md:grid-cols-4 gap-6 mb-6">
            <div
                v-for="card in cards"
                :key="card.key"
                class="bg-surface p-6 border border-line rounded-xl shadow-sm"
                :data-testid="`dashboards-kpi-${card.key}`"
            >
                <div class="text-2xl font-bold text-ink nums">{{ card.value }}</div>
                <div class="text-sm font-medium text-ink-muted mt-1">{{ card.label }}</div>
                <div class="text-xs text-ink-muted mt-1">{{ card.note }}</div>
            </div>
        </div>

        <div class="bg-surface rounded-2xl border border-line-subtle shadow-sm overflow-hidden">
            <div class="p-6 border-b border-line-subtle flex items-center justify-between flex-wrap gap-3">
                <UButtonGroup size="sm" role="group" :aria-label="$t('monitoring.dashboards.colSharedWith')">
                    <UButton
                        v-for="opt in reachOptions"
                        :key="opt.value"
                        :label="opt.label"
                        :color="reach === opt.value ? 'primary' : 'white'"
                        :aria-pressed="reach === opt.value"
                        :data-testid="`dashboards-reach-${opt.value}`"
                        @click="reach = opt.value"
                    />
                </UButtonGroup>
                <div class="flex items-center gap-2 flex-wrap">
                    <UInput
                        v-model="search"
                        icon="i-heroicons-magnifying-glass"
                        size="sm"
                        :placeholder="$t('dashboards.searchPlaceholder')"
                        :aria-label="$t('dashboards.searchPlaceholder')"
                        data-testid="dashboards-search"
                    />
                    <USelectMenu
                        v-model="sort"
                        :options="sortOptions"
                        option-attribute="label"
                        value-attribute="value"
                        size="sm"
                        class="w-40"
                        :aria-label="$t('dashboards.sort.label')"
                        data-testid="dashboards-sort"
                    />
                    <UButton
                        icon="i-heroicons-arrow-down-tray"
                        color="gray"
                        variant="solid"
                        size="sm"
                        :disabled="!items.length"
                        :loading="isExporting"
                        data-testid="dashboards-export"
                        @click="exportCsv"
                    >
                        {{ $t('monitoring.cost.exportCsv') }}
                    </UButton>
                </div>
            </div>

            <div class="overflow-x-auto">
                <table class="min-w-full nums" :class="{ 'opacity-60': loading }" :aria-busy="loading">
                    <thead class="bg-surface-subtle">
                        <tr>
                            <th
                                v-for="col in columns"
                                :key="col.key"
                                class="px-4 py-3 text-xs font-medium text-ink-muted uppercase tracking-wider whitespace-nowrap"
                                :class="col.end ? 'text-end' : 'text-start'"
                            >{{ col.label }}</th>
                            <th class="px-4 py-3"><span class="sr-only">{{ $t('artifactResources.whoViewed') }}</span></th>
                        </tr>
                    </thead>
                    <tbody class="bg-surface divide-y divide-line text-sm">
                        <tr v-for="item in items" :key="item.id" class="hover:bg-surface-subtle" data-testid="dashboards-row">
                            <td class="px-4 py-3 max-w-xs">
                                <NuxtLink :to="`/d/${item.id}`" target="_blank" class="block truncate font-medium text-ink hover:underline"><bdi>{{ titleOf(item) }}</bdi></NuxtLink>
                                <div class="text-xs text-ink-muted">{{ modeOf(item) }}</div>
                            </td>
                            <td class="px-4 py-3 text-ink-2" :title="item.owner_email || undefined">{{ item.owner_name || item.owner_email || '—' }}</td>
                            <td class="px-4 py-3 text-ink-2 whitespace-nowrap">{{ d(new Date(item.created_at), 'short') }}</td>
                            <td class="px-4 py-3">
                                <UBadge size="xs" variant="subtle" :color="item.shared_with.kind === 'public' ? 'amber' : 'gray'">{{ sharedWith(item) }}</UBadge>
                            </td>
                            <td class="px-4 py-3 text-end font-semibold text-ink">{{ n(item.views) }}</td>
                            <td class="px-4 py-3 text-ink-2 whitespace-nowrap" :title="item.last_viewed_at ? new Date(item.last_viewed_at).toLocaleString() : undefined">
                                {{ item.last_viewed_at ? relativeTime(item.last_viewed_at) : $t('monitoring.dashboards.never') }}
                            </td>
                            <td class="px-4 py-3 text-end">
                                <UButton
                                    icon="i-heroicons-eye"
                                    color="gray"
                                    variant="ghost"
                                    size="xs"
                                    :title="$t('artifactResources.whoViewed')"
                                    :aria-label="`${$t('artifactResources.whoViewed')}: ${titleOf(item)}`"
                                    data-testid="dashboards-viewers"
                                    @click="opened = item"
                                />
                            </td>
                        </tr>
                        <tr v-if="!loading && !items.length">
                            <td colspan="7" class="px-6 py-12 text-center text-ink-muted">{{ emptyText }}</td>
                        </tr>
                    </tbody>
                </table>
            </div>

            <div v-if="data" class="px-6 py-3 flex items-center justify-between flex-wrap gap-3 text-xs text-ink-muted border-t border-line-subtle">
                <span v-if="totalItems > PAGE_SIZE">{{ $t('monitoring.cost.pageRange', { from: n(pageFrom), to: n(pageTo), total: n(totalItems) }) }}</span>
                <span v-if="data.totals.drafts">{{ $t('monitoring.dashboards.draftsNote', { count: n(data.totals.drafts) }, data.totals.drafts) }}</span>
                <UPagination v-if="totalItems > PAGE_SIZE" v-model="page" :page-count="PAGE_SIZE" :total="totalItems" :max="7" size="xs" />
            </div>
        </div>

        <ArtifactResourceExplorer
            v-if="opened"
            :key="opened.id"
            :artifact-id="opened.id"
            :title="titleOf(opened)"
            view="analytics"
            @close="opened = null"
        />
    </div>
</template>

<script setup lang="ts">
import DateRangePicker from '~/components/console/DateRangePicker.vue'
import AgentSelector from '~/components/AgentSelector.vue'
import ArtifactResourceExplorer from '~/components/ArtifactResourceExplorer.vue'

definePageMeta({
    auth: true,
    layout: 'monitoring',
    // Full admins only, unlike the other monitoring tabs: it names every
    // dashboard of the organization (GET /console/dashboards checks the same).
    permissions: ['full_admin_access'],
})

type Reach = 'all' | 'shared' | 'public'
type Sort = 'views' | 'last_viewed' | 'created' | 'title'
interface SharedWith { kind: 'public' | 'organization' | 'people' | 'folder' | 'project' | 'none'; name?: string | null; users: number; groups: number }
interface Row {
    id: string
    title?: string | null
    mode: string
    owner_name?: string | null
    owner_email?: string | null
    created_at: string
    shared_with: SharedWith
    views: number
    last_viewed_at?: string | null
}
interface Page {
    totals: { created: number; created_in_period: number; drafts: number; published: number; shared: number; public: number; views: number }
    items: Row[]
    total_items: number
}

const PAGE_SIZE = 25

const { t, n, d } = useI18n()
const { relativeTime } = useRelativeTime()
const { consoleSelectedAgents, consoleSelectionKey } = useAgent()

const data = ref<Page | null>(null)
const loading = ref(true)
const failed = ref(false)
const isExporting = ref(false)
const opened = ref<Row | null>(null)
const reach = ref<Reach>('all')
const sort = ref<Sort>('views')
const search = ref('')
const appliedSearch = ref('')
const page = ref(1)
const selectedPeriod = ref({ label: t('monitoring.overview.last30d'), value: '30_days' })
const dateRange = ref({ start: '', end: '' })

const items = computed(() => data.value?.items || [])
const totalItems = computed(() => data.value?.total_items || 0)
const pageFrom = computed(() => (page.value - 1) * PAGE_SIZE + 1)
const pageTo = computed(() => Math.min(page.value * PAGE_SIZE, totalItems.value))

const periodLabel = computed(() => ({
    '30_days': t('monitoring.overview.last30d'),
    '90_days': t('monitoring.overview.last90d'),
} as Record<string, string>)[selectedPeriod.value.value] || t('monitoring.overview.allTime'))

const cards = computed(() => {
    const totals = data.value?.totals
    const show = (value?: number) => (value === undefined ? '—' : n(value))
    return [
        {
            key: 'created', label: t('monitoring.dashboards.kpiCreated'), value: show(totals?.created),
            note: totals && dateRange.value.start
                ? t('monitoring.dashboards.inPeriod', { count: n(totals.created_in_period), period: periodLabel.value })
                : periodLabel.value,
        },
        {
            key: 'shared', label: t('monitoring.dashboards.kpiShared'), value: show(totals?.shared),
            note: totals ? t('monitoring.dashboards.ofPublished', { count: n(totals.published) }) : '',
        },
        { key: 'public', label: t('monitoring.dashboards.kpiPublic'), value: show(totals?.public), note: t('dashboards.reasonTitle.public') },
        { key: 'views', label: t('artifactResources.views'), value: show(totals?.views), note: periodLabel.value },
    ]
})

const reachOptions = computed<{ label: string; value: Reach }[]>(() => [
    { label: t('dashboards.typeAll'), value: 'all' },
    { label: t('monitoring.dashboards.kpiShared'), value: 'shared' },
    { label: t('monitoring.dashboards.kpiPublic'), value: 'public' },
])
const sortOptions = computed<{ label: string; value: Sort }[]>(() => [
    { label: t('monitoring.dashboards.sortViews'), value: 'views' },
    { label: t('monitoring.dashboards.sortLastViewed'), value: 'last_viewed' },
    { label: t('dashboards.sort.newest'), value: 'created' },
    { label: t('dashboards.sort.title'), value: 'title' },
])
const columns = computed(() => [
    { key: 'name', label: t('monitoring.dashboards.colName') },
    { key: 'owner', label: t('monitoring.dashboards.colOwner') },
    { key: 'created', label: t('monitoring.dashboards.kpiCreated') },
    { key: 'shared', label: t('monitoring.dashboards.colSharedWith') },
    { key: 'views', label: t('artifactResources.views'), end: true },
    { key: 'last', label: t('monitoring.dashboards.colLastViewed') },
])
const emptyText = computed(() => {
    if (failed.value) return t('dashboards.fetchFailed')
    return t('dashboards.empty')
})

const titleOf = (item: Row) => item.title || t('monitoring.dashboards.untitled')
const modeOf = (item: Row) => t(`dashboards.mode.${['slides', 'doc'].includes(item.mode) ? item.mode : 'page'}`)
const sharedWith = (item: Row) => {
    const to = item.shared_with
    if (to.kind === 'public') return t('monitoring.dashboards.kpiPublic')
    if (to.kind === 'organization') return t('dashboards.reason.org')
    if (to.kind === 'folder') return to.name ? t('dashboards.reason.folder', { name: to.name }) : t('dashboards.reason.folderAny')
    if (to.kind === 'project') return to.name ? t('dashboards.reason.project', { name: to.name }) : t('monitoring.dashboards.kpiShared')
    if (to.kind === 'people') {
        if (to.name) return to.name
        const parts = []
        if (to.users) parts.push(t('monitoring.dashboards.people', { count: n(to.users) }, to.users))
        if (to.groups) parts.push(t('monitoring.dashboards.groups', { count: n(to.groups) }, to.groups))
        return parts.join(' · ')
    }
    return t('monitoring.dashboards.notShared')
}

const fetchPage = async (extra: Record<string, string>) => {
    const params = new URLSearchParams({ reach: reach.value, sort: sort.value, ...extra })
    if (dateRange.value.start) params.append('start_date', dateRange.value.start)
    if (dateRange.value.end) params.append('end_date', dateRange.value.end)
    if (consoleSelectedAgents.value.length) params.append('data_source_ids', consoleSelectedAgents.value.join(','))
    if (appliedSearch.value) params.append('search', appliedSearch.value)
    const res = await useMyFetch<Page>(`/api/console/dashboards?${params}`)
    return (res.data.value as Page | null) || null
}

// Answers can arrive out of order: only the newest request writes its result.
let request = 0
const load = async () => {
    const mine = ++request
    loading.value = true
    const result = await fetchPage({ limit: String(PAGE_SIZE), offset: String((page.value - 1) * PAGE_SIZE) })
    if (mine !== request) return
    data.value = result
    failed.value = !result
    loading.value = false
}
// Back to page 1; the page watcher loads when the page changes.
const restart = () => {
    if (page.value === 1) load()
    else page.value = 1
}
watch(page, load)
watch([reach, sort], restart)
// Also fires once the agent list and the permission map land.
watch(consoleSelectionKey, restart)

let searchTimer: ReturnType<typeof setTimeout> | undefined
watch(search, (value) => {
    clearTimeout(searchTimer)
    searchTimer = setTimeout(() => {
        if (value.trim() === appliedSearch.value) return
        appliedSearch.value = value.trim()
        restart()
    }, 300)
})
onBeforeUnmount(() => clearTimeout(searchTimer))

const handlePeriodChange = (period: { label: string; value: string }) => {
    selectedPeriod.value = period
    const day = (ago: number) => new Date(Date.now() - ago * 86_400_000).toISOString().slice(0, 10)
    // Today included, as each dashboard's own Analytics counts its days.
    const days = ({ '30_days': 30, '90_days': 90 } as Record<string, number>)[period.value]
    dateRange.value = { start: days ? day(days - 1) : '', end: day(0) }
    restart()
}

// A cell starting with =, +, - or @ runs as a formula in a spreadsheet, and
// titles are written by anyone.
const csvCell = (value: unknown) => {
    let s = String(value ?? '')
    if (/^[=+\-@\t\r]/.test(s)) s = `'${s}`
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
}
const exportCsv = async () => {
    if (isExporting.value) return
    isExporting.value = true
    // Every row that matches, not only the page on screen.
    const all = await fetchPage({})
    isExporting.value = false
    if (!all) {
        useToast().add({ title: t('dashboards.fetchFailed'), color: 'red' })
        return
    }
    const header = [t('monitoring.dashboards.colName'), 'Type', t('monitoring.dashboards.colOwner'), 'Email',
        t('monitoring.dashboards.kpiCreated'), t('monitoring.dashboards.colSharedWith'), t('artifactResources.views'),
        t('monitoring.dashboards.colLastViewed')]
    const lines = all.items.map(i => [titleOf(i), modeOf(i), i.owner_name, i.owner_email, i.created_at.slice(0, 10),
        sharedWith(i), i.views, i.last_viewed_at || ''])
    const csv = '\uFEFF' + [header, ...lines].map(line => line.map(csvCell).join(',')).join('\n')
    const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8;' }))
    const a = document.createElement('a')
    a.href = url
    a.download = `dashboards_${dateRange.value.start || 'all'}_${dateRange.value.end}.csv`
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
}

onMounted(() => handlePeriodChange(selectedPeriod.value))
</script>
