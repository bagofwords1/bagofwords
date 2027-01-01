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
                    <UButtonGroup size="sm">
                        <USelectMenu
                            :model-value="source"
                            :options="[]"
                            by="key"
                            :searchable="searchSources"
                            :searchable-placeholder="$t('monitoring.dashboards.searchSources')"
                            :debounce="200"
                            size="sm"
                            class="w-52"
                            :popper="{ placement: 'bottom-start' }"
                            :ui-menu="{ width: 'w-80', option: { container: 'flex items-center gap-2 min-w-0 w-full' } }"
                            :aria-label="$t('monitoring.dashboards.source')"
                            data-testid="dashboards-source"
                            @update:model-value="setSource"
                        >
                            <template #label>
                                <span class="truncate" :class="{ 'text-ink-muted': !source }"><bdi>{{ source ? source.name : $t('monitoring.dashboards.anySource') }}</bdi></span>
                            </template>
                            <template #option="{ option }">
                                <UIcon :name="option.kind === 'file' ? 'i-heroicons-document-text' : 'i-heroicons-table-cells'" class="size-4 shrink-0 text-ink-muted" />
                                <span class="min-w-0 flex-1">
                                    <bdi class="block truncate">{{ option.name }}</bdi>
                                    <bdi v-if="option.connection_name" class="block truncate text-xs text-ink-muted">{{ option.connection_name }}</bdi>
                                </span>
                                <span class="shrink-0 text-xs text-ink-muted nums">{{ n(option.dashboards) }}</span>
                            </template>
                        </USelectMenu>
                        <UButton
                            v-if="source"
                            icon="i-heroicons-x-mark"
                            color="white"
                            :aria-label="$t('monitoring.dashboards.clearSource')"
                            :title="$t('monitoring.dashboards.clearSource')"
                            data-testid="dashboards-source-clear"
                            @click="setSource(null)"
                        />
                    </UButtonGroup>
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

            <p v-if="source && data" class="px-6 py-2.5 text-sm text-ink-2 border-b border-line-subtle bg-surface-subtle" data-testid="dashboards-used-by">
                {{ $t('monitoring.dashboards.usedBy', { count: n(totalItems), name: source.name }, totalItems) }}
            </p>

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
                        </tr>
                    </thead>
                    <tbody class="bg-surface divide-y divide-line text-sm">
                        <tr v-for="item in items" :key="item.id" class="cursor-pointer hover:bg-surface-subtle" data-testid="dashboards-row" @click="openRow(item, $event)">
                            <td class="px-4 py-3 max-w-xs">
                                <button
                                    type="button"
                                    class="block max-w-full truncate font-medium text-ink text-start hover:underline"
                                    aria-haspopup="dialog"
                                    :aria-label="$t('monitoring.dashboards.openDetails', { name: titleOf(item) })"
                                    data-testid="dashboards-open"
                                ><bdi>{{ titleOf(item) }}</bdi></button>
                                <div class="text-xs text-ink-muted">{{ modeOf(item) }}</div>
                            </td>
                            <td class="px-4 py-3 text-end font-semibold text-ink">{{ n(item.views) }}</td>
                            <td class="px-4 py-3 whitespace-nowrap" :class="item.sources.status === 'not_recorded' ? 'text-amber-700 dark:text-amber-400' : 'text-ink-2'" data-testid="dashboards-sources">
                                {{ sourcesOf(item) }}
                                <div v-if="item.sources.status === 'partial' && (item.sources.tables || item.sources.files)" class="text-xs text-amber-700 dark:text-amber-400">{{ $t('monitoring.dashboards.partlyRecorded') }}</div>
                            </td>
                            <td class="px-4 py-3 text-ink-2 max-w-[12rem]" data-testid="dashboards-agents">
                                <span v-if="item.agents.length" class="flex items-center gap-1.5 min-w-0" :title="item.agents.map(a => a.name).join(', ')">
                                    <DataSourceIcon :type="item.agents[0]!.type" :icon-token="item.agents[0]!.icon_token" class="h-4 w-auto shrink-0" />
                                    <bdi class="truncate">{{ item.agents[0]!.name }}</bdi>
                                    <span v-if="item.agents.length > 1" class="shrink-0 text-xs text-ink-muted" dir="ltr">+{{ n(item.agents.length - 1) }}</span>
                                </span>
                                <template v-else>—</template>
                            </td>
                            <td class="px-4 py-3 text-ink-2" :title="item.owner_email || undefined">{{ item.owner_name || item.owner_email || '—' }}</td>
                            <td class="px-4 py-3">
                                <UBadge size="xs" variant="subtle" :color="item.shared_with.kind === 'public' ? 'amber' : 'gray'">{{ sharedWith(item) }}</UBadge>
                            </td>
                            <td class="px-4 py-3 text-ink-2 whitespace-nowrap" :title="item.last_viewed_at ? new Date(item.last_viewed_at).toLocaleString() : undefined">
                                {{ item.last_viewed_at ? relativeTime(item.last_viewed_at) : $t('monitoring.dashboards.never') }}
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

        <DashboardDrawer
            v-if="opened"
            :key="opened.id"
            :open="drawerOpen"
            :dashboard="opened"
            :title="titleOf(opened)"
            :type-label="modeOf(opened)"
            :shared-with="sharedWith(opened)"
            :period-label="periodLabel"
            :start="dateRange.start"
            :end="dateRange.end"
            :agent-ids="consoleSelectedAgents"
            @close="drawerOpen = false"
            @closed="openedFrom?.focus()"
            @filter="showUsersOf"
        />
    </div>
</template>

<script setup lang="ts">
import DateRangePicker from '~/components/console/DateRangePicker.vue'
import AgentSelector from '~/components/AgentSelector.vue'
import DashboardDrawer from '~/components/monitoring/DashboardDrawer.vue'
import DataSourceIcon from '~/components/DataSourceIcon.vue'
import type { DashboardSource, MonitoredDashboard as Row } from '~/utils/monitoredDashboard'

definePageMeta({
    auth: true,
    layout: 'monitoring',
    // Full admins only, unlike the other monitoring tabs: it names every
    // dashboard of the organization (GET /console/dashboards checks the same).
    permissions: ['full_admin_access'],
})

type Reach = 'all' | 'shared' | 'public'
type Sort = 'views' | 'last_viewed' | 'created' | 'title'
interface Page {
    totals: { created: number; created_in_period: number; drafts: number; published: number; shared: number; public: number; views: number }
    items: Row[]
    total_items: number
}

const PAGE_SIZE = 25

const { t, n } = useI18n()
const { relativeTime } = useRelativeTime()
const { consoleSelectedAgents, consoleSelectionKey } = useAgent()

const data = ref<Page | null>(null)
const loading = ref(true)
const failed = ref(false)
const isExporting = ref(false)
// Kept while the drawer slides out.
const opened = ref<Row | null>(null)
const drawerOpen = ref(false)
let openedFrom: HTMLElement | null = null
const openRow = (item: Row, event: MouseEvent) => {
    // Text of the row being selected is not a click on it.
    if (window.getSelection()?.toString()) return
    openedFrom = (event.currentTarget as HTMLElement).querySelector('button')
    opened.value = item
    drawerOpen.value = true
}
const source = ref<DashboardSource | null>(null)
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
    { key: 'views', label: t('monitoring.dashboards.colTotalViews'), end: true },
    { key: 'sources', label: t('monitoring.dashboards.colSources') },
    { key: 'agents', label: t('monitoring.dashboards.colAgents') },
    { key: 'owner', label: t('monitoring.dashboards.colOwner') },
    { key: 'shared', label: t('monitoring.dashboards.colSharedWith') },
    { key: 'last', label: t('monitoring.dashboards.colLastViewed') },
])
const emptyText = computed(() => {
    if (failed.value) return t('dashboards.fetchFailed')
    return t('dashboards.empty')
})

const titleOf = (item: Row) => item.title || t('monitoring.dashboards.untitled')
const modeOf = (item: Row) => t(`dashboards.mode.${['slides', 'doc'].includes(item.mode) ? item.mode : 'page'}`)
const sourcesOf = ({ sources }: Row) => {
    const parts = []
    if (sources.tables) parts.push(t('monitoring.dashboards.tables', { count: n(sources.tables) }, sources.tables))
    if (sources.files) parts.push(t('monitoring.dashboards.files', { count: n(sources.files) }, sources.files))
    if (parts.length) return parts.join(', ')
    return t(sources.status === 'recorded' ? 'monitoring.dashboards.noSources' : 'monitoring.dashboards.notRecorded')
}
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
    if (source.value) params.append('source', source.value.key)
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

// What the published dashboards read, most used first.
const searchSources = async (query: string) => {
    const params = new URLSearchParams({ search: query })
    if (consoleSelectedAgents.value.length) params.append('data_source_ids', consoleSelectedAgents.value.join(','))
    const res = await useMyFetch<{ items: DashboardSource[] }>(`/api/console/dashboards/sources?${params}`)
    return (res.data.value as { items: DashboardSource[] } | null)?.items || []
}
const setSource = (value: DashboardSource | null) => {
    source.value = value
    restart()
}
// "N dashboards" in the drawer: the other filters go, so the list shows N.
const showUsersOf = (value: DashboardSource) => {
    drawerOpen.value = false
    clearTimeout(searchTimer)
    search.value = appliedSearch.value = ''
    reach.value = 'all'
    setSource(value)
}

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
        t('monitoring.dashboards.kpiCreated'), t('monitoring.dashboards.colSharedWith'), t('monitoring.dashboards.colTotalViews'),
        t('monitoring.dashboards.colLastViewed'), t('monitoring.dashboards.colSources'), t('monitoring.dashboards.colAgents')]
    const lines = all.items.map(i => [titleOf(i), modeOf(i), i.owner_name, i.owner_email, i.created_at.slice(0, 10),
        sharedWith(i), i.views, i.last_viewed_at || '',
        sourcesOf(i) + (i.sources.status === 'partial' ? ` (${t('monitoring.dashboards.partlyRecorded')})` : ''),
        i.agents.map(a => a.name).join('; ')])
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
