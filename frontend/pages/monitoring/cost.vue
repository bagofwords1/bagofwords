<template>
    <!-- Enterprise-gated: direct navigation without the license shows a notice
         instead of a broken page (the API returns 402). -->
    <div v-if="!costLicensed" class="mt-6">
        <div class="bg-surface border border-line rounded-xl p-12 text-center max-w-xl mx-auto">
            <UIcon name="i-heroicons-lock-closed" class="w-6 h-6 text-ink-muted mx-auto mb-3" />
            <h3 class="text-base font-semibold text-ink">{{ $t('monitoring.cost.lockedTitle') }}</h3>
            <p class="text-sm text-ink-muted mt-1.5">{{ $t('monitoring.cost.lockedBody') }}</p>
        </div>
    </div>

    <div v-else class="mt-6">
        <!-- Date range + agent (data source) filter -->
        <DateRangePicker
            :selected-period="selectedPeriod"
            :date-range="dateRange"
            @period-change="handlePeriodChange"
        >
            <AgentSelector :collapsed="false" :show-text="true" :show-label="false" console-scope />
        </DateRangePicker>

        <!-- KPI cards -->
        <div class="grid grid-cols-1 gap-6 mb-6" :class="data?.routing?.enabled ? 'md:grid-cols-5' : 'md:grid-cols-4'">
            <div class="bg-surface p-6 border border-line rounded-xl shadow-sm">
                <div class="text-2xl font-bold text-ink">${{ formatNum(data?.total_cost_usd || 0, 2) }}</div>
                <div class="text-sm font-medium text-ink-muted mt-1">
                    {{ $t('monitoring.cost.kpiTotalCost') }}
                    <span v-if="hasEstimated" class="text-ink-muted font-normal">· {{ $t('monitoring.cost.estimated') }}</span>
                </div>
            </div>
            <div class="bg-surface p-6 border border-line rounded-xl shadow-sm">
                <div class="text-2xl font-bold text-ink">{{ compactNum(data?.total_tokens || 0) }}</div>
                <div class="text-sm font-medium text-ink-muted mt-1">{{ $t('monitoring.cost.kpiTotalTokens') }}</div>
            </div>
            <div class="bg-surface p-6 border border-line rounded-xl shadow-sm">
                <div class="text-2xl font-bold text-ink">{{ compactNum(data?.total_calls || 0) }}</div>
                <div class="text-sm font-medium text-ink-muted mt-1">{{ $t('monitoring.cost.kpiTotalCalls') }}</div>
            </div>
            <div class="bg-surface p-6 border border-line rounded-xl shadow-sm">
                <div class="text-2xl font-bold text-ink">${{ formatNum(avgCostPerCall, 4) }}</div>
                <div class="text-sm font-medium text-ink-muted mt-1">{{ $t('monitoring.cost.kpiAvgCostPerCall') }}</div>
            </div>
            <!-- Auto model router savings — 5th KPI tile in the same row, only when enabled -->
            <div v-if="data?.routing?.enabled" class="bg-emerald-50 dark:bg-emerald-950 p-6 border border-emerald-200 dark:border-emerald-800 rounded-xl shadow-sm" data-testid="cost-routing-savings">
                <div class="flex items-center gap-1.5">
                    <UIcon name="i-heroicons-arrow-trending-down" class="w-5 h-5 text-emerald-600" />
                    <div class="text-2xl font-bold text-emerald-700">${{ formatNum(data.routing.savings_usd || 0, 2) }}</div>
                </div>
                <div class="text-sm font-medium text-emerald-700 mt-1">{{ $t('monitoring.cost.kpiSaved') }}</div>
                <div class="text-xs text-emerald-600/80 mt-0.5">
                    {{ compactNum(data.routing.routed_calls || 0) }} / {{ compactNum(data.routing.total_calls || 0) }}
                    {{ $t('monitoring.cost.kpiSavedSub') }} ({{ Math.round((data.routing.routed_share || 0) * 100) }}%)
                </div>
                <!-- Upfront picks by a decision model (their cost is already netted out). -->
                <div v-if="data.routing.decision_calls" class="text-xs text-emerald-600/80 mt-0.5" data-testid="cost-routing-decisions">
                    {{ $t('monitoring.cost.kpiDecisions', { n: compactNum(data.routing.decision_calls), cost: '$' + formatNum(data.routing.decision_cost_usd || 0, (data.routing.decision_cost_usd || 0) < 0.01 ? 4 : 2) }) }}
                </div>
            </div>
        </div>

        <!-- What the chart and the table below are broken down by -->
        <UButtonGroup size="sm" class="mb-6 flex-wrap" role="group" :aria-label="$t('monitoring.cost.breakdownTitle')">
            <UButton
                v-for="opt in dimensions"
                :key="opt.value"
                :label="opt.label"
                :color="dimension === opt.value ? 'primary' : 'white'"
                :aria-pressed="dimension === opt.value"
                :data-testid="`cost-by-${opt.value}`"
                @click="setDimension(opt.value)"
            />
        </UButtonGroup>

        <!-- Trend chart -->
        <div class="bg-surface rounded-2xl border border-line-subtle shadow-sm overflow-hidden mb-6">
            <div class="p-6 border-b border-line-subtle flex items-center justify-between">
                <div>
                    <h3 class="text-lg font-semibold text-ink">{{ $t('monitoring.cost.trendTitle') }}</h3>
                    <p v-if="top && top.total_items > top.items.length" class="text-sm text-ink-muted mt-1">
                        {{ $t('monitoring.cost.topNote', { n: top.items.length, total: top.total_items.toLocaleString() }) }}
                    </p>
                </div>
                <div class="inline-flex rounded-md border border-line overflow-hidden">
                    <button
                        v-for="opt in metricOptions"
                        :key="opt.value"
                        class="px-3 py-1 text-xs font-medium transition border-s first:border-s-0 border-line"
                        :class="selectedMetric === opt.value ? 'bg-surface-muted text-ink' : 'bg-surface text-ink-muted hover:text-ink-2'"
                        @click="selectedMetric = opt.value"
                    >
                        {{ opt.label }}
                    </button>
                </div>
            </div>
            <div class="p-6">
                <div class="h-72">
                    <div v-if="isLoading" class="flex items-center justify-center h-full">
                        <div class="flex items-center gap-2">
                            <div class="animate-spin rounded-full h-6 w-6 border-b-2 border-blue-600"></div>
                            <span class="text-ink-muted">{{ $t('monitoring.cost.loading') }}</span>
                        </div>
                    </div>
                    <CostTrendChart
                        v-else-if="data && top?.items.length"
                        :total="data.timeseries"
                        :lines="trendLines"
                        :show-other="showOther"
                        :metric="selectedMetric"
                    />
                    <div v-else class="flex items-center justify-center h-full text-ink-muted">
                        {{ $t(trendFailed ? 'monitoring.cost.loadFailed' : 'monitoring.cost.noData') }}
                    </div>
                </div>
            </div>
        </div>

        <!-- Breakdown -->
        <div class="bg-surface rounded-2xl border border-line-subtle shadow-sm overflow-hidden">
            <div class="p-6 border-b border-line-subtle flex items-center justify-between flex-wrap gap-3">
                <div>
                    <h3 class="text-lg font-semibold text-ink">{{ $t('monitoring.cost.breakdownTitle') }}</h3>
                </div>
                <div class="flex items-center gap-2">
                    <UInput
                        v-model="search"
                        icon="i-heroicons-magnifying-glass"
                        size="sm"
                        :placeholder="$t('monitoring.cost.searchPlaceholder')"
                        :aria-label="$t('monitoring.cost.searchPlaceholder')"
                        data-testid="cost-search"
                    />
                    <UButton
                        icon="i-heroicons-arrow-down-tray"
                        color="gray"
                        variant="solid"
                        size="sm"
                        :disabled="!items.length"
                        :loading="isExporting"
                        @click="exportCsv"
                    >
                        {{ $t('monitoring.cost.exportCsv') }}
                    </UButton>
                </div>
            </div>

            <div class="overflow-x-auto">
                <table class="min-w-full nums" :class="{ 'opacity-60': rowsLoading }">
                    <thead class="bg-surface-subtle">
                        <tr>
                            <th class="px-6 py-3 text-start text-xs font-medium text-ink-muted uppercase tracking-wider">{{ $t('monitoring.cost.colName') }}</th>
                            <th class="px-4 py-3 text-end text-xs font-medium text-ink-muted uppercase tracking-wider">{{ $t('monitoring.cost.colCalls') }}</th>
                            <th class="px-4 py-3 text-end text-xs font-medium text-ink-muted uppercase tracking-wider">{{ $t('monitoring.cost.colTokens') }}</th>
                            <th class="px-4 py-3 text-end text-xs font-medium text-ink-muted uppercase tracking-wider">{{ $t('monitoring.cost.colInputCost') }}</th>
                            <th class="px-4 py-3 text-end text-xs font-medium text-ink-muted uppercase tracking-wider">{{ $t('monitoring.cost.colOutputCost') }}</th>
                            <th class="px-4 py-3 text-end text-xs font-medium text-ink-muted uppercase tracking-wider">{{ $t('monitoring.cost.colTotalCost') }}</th>
                            <th class="px-6 py-3 text-end text-xs font-medium text-ink-muted uppercase tracking-wider">{{ $t('monitoring.cost.colShare') }}</th>
                        </tr>
                    </thead>
                    <tbody class="bg-surface divide-y divide-line text-sm">
                        <tr v-for="item in items" :key="item.key" class="hover:bg-surface-subtle">
                            <td class="px-6 py-4">
                                <div class="font-medium text-ink">{{ rowLabel(item) }}</div>
                                <div v-if="item.sublabel" class="text-xs text-ink-muted">{{ item.sublabel }}</div>
                            </td>
                            <td class="px-4 py-4 text-end text-ink-muted tabular-nums">{{ compactNum(item.total_calls) }}</td>
                            <td class="px-4 py-4 text-end text-ink-muted tabular-nums">{{ compactNum(item.total_tokens) }}</td>
                            <td class="px-4 py-4 text-end text-ink-muted tabular-nums">${{ formatNum(item.input_cost_usd, 4) }}</td>
                            <td class="px-4 py-4 text-end text-ink-muted tabular-nums">${{ formatNum(item.output_cost_usd, 4) }}</td>
                            <td class="px-4 py-4 text-end font-semibold text-ink tabular-nums">${{ formatNum(item.total_cost_usd, 4) }}</td>
                            <td class="px-6 py-4 text-end text-ink-muted tabular-nums">{{ sharePct(item) }}%</td>
                        </tr>
                        <tr v-if="!rowsLoading && items.length === 0">
                            <td colspan="7" class="px-6 py-12 text-center text-ink-muted">{{ emptyText }}</td>
                        </tr>
                    </tbody>
                </table>
            </div>

            <div
                v-if="totalItems > PAGE_SIZE"
                class="px-6 py-3 flex items-center justify-between flex-wrap gap-3 text-xs text-ink-muted border-t border-line-subtle"
                data-testid="cost-pagination"
            >
                <span>{{ $t('monitoring.cost.pageRange', { from: pageFrom.toLocaleString(), to: pageTo.toLocaleString(), total: totalItems.toLocaleString() }) }}</span>
                <UPagination v-model="page" :page-count="PAGE_SIZE" :total="totalItems" :max="7" size="xs" />
            </div>

            <div v-if="dimension === 'data_source' || dimension === 'group'"
                 class="px-6 py-3 text-xs text-ink-muted border-t border-line-subtle">
                {{ $t(dimension === 'group' ? 'monitoring.cost.groupNote' : 'monitoring.cost.fanoutNote') }}
            </div>
        </div>
    </div>
</template>

<script setup lang="ts">
import DateRangePicker from '~/components/console/DateRangePicker.vue'
import AgentSelector from '~/components/AgentSelector.vue'
import CostTrendChart from '~/components/console/CostTrendChart.vue'

const { t } = useI18n()
// The console is scoped to the agents the user manages, so the filter it sends
// is the selection narrowed to that set — never the raw chat-context selection.
const { consoleSelectedAgents, consoleSelectionKey } = useAgent()
const { hasFeature } = useEnterprise()

// Cost is an enterprise feature; gate matches the backend `cost_dashboard` check.
const costLicensed = computed(() => hasFeature('cost_dashboard'))

definePageMeta({
    auth: true,
    layout: 'monitoring',
    // Mirrors the /console/* gate: org admins see the org-wide console, agent
    // managers see it scoped to the agents they manage.
    // Keep in step with useCanAccessMonitoring() — the sidebar entry and the tab
    // strip use that predicate, and a page that guards on less would let a user
    // click an entry that bounces them straight back to '/'.
    anyOf: ['manage_settings', 'manage_connections', { permission: 'manage', resourceType: 'data_source' }]
})

interface CostBreakdownItem {
    key: string
    label: string
    sublabel?: string | null
    provider_type?: string | null
    total_calls: number
    prompt_tokens: number
    completion_tokens: number
    cache_read_tokens: number
    cache_creation_tokens: number
    total_tokens: number
    input_cost_usd: number
    output_cost_usd: number
    total_cost_usd: number
    series?: CostTimeSeriesPoint[] | null
}
interface CostTimeSeriesPoint { date: string; cost_usd: number; tokens: number }
interface CostBreakdownPage { items: CostBreakdownItem[]; total_items: number }
interface RoutingSavings {
    enabled: boolean
    savings_usd: number
    routed_calls: number
    total_calls: number
    routed_share: number
    decision_calls?: number
    decision_cost_usd?: number
}
interface CostMetrics {
    timeseries: CostTimeSeriesPoint[]
    total_calls: number
    total_prompt_tokens: number
    total_completion_tokens: number
    total_tokens: number
    total_cost_usd: number
    has_estimated_provider: boolean
    routing?: RoutingSavings
    date_range: { start: string; end: string }
}
interface DateRange { start: string; end: string }

// An organization can have thousands of users and groups, so the server ranks,
// searches and pages the rows; only the top few come with a trend line.
const PAGE_SIZE = 25
const TREND_LINES = 8

const data = ref<CostMetrics | null>(null)       // totals and overall trend
const top = ref<CostBreakdownPage | null>(null)  // highest spenders, with series
const rows = ref<CostBreakdownPage | null>(null) // current page of the table
const isLoading = ref(false)
const rowsLoading = ref(false)
const isExporting = ref(false)
const trendFailed = ref(false)
const rowsFailed = ref(false)

const selectedPeriod = ref({ label: t('monitoring.overview.last30d'), value: '30_days' })
const dateRange = ref<DateRange>({ start: '', end: '' })

type Dimension = 'user' | 'group' | 'model' | 'data_source' | 'provider' | 'scope'
const dimensions = computed<{ label: string; value: Dimension }[]>(() => [
    { label: t('monitoring.cost.tabUsers'), value: 'user' },
    { label: t('monitoring.cost.tabGroups'), value: 'group' },
    { label: t('monitoring.cost.tabModels'), value: 'model' },
    { label: t('monitoring.cost.tabAgents'), value: 'data_source' },
    { label: t('monitoring.cost.tabProviders'), value: 'provider' },
    { label: t('monitoring.cost.tabFeatures'), value: 'scope' },
])
const dimension = ref<Dimension>('user')
const search = ref('')
const appliedSearch = ref('')
const page = ref(1)

const metricOptions = computed(() => [
    { label: t('monitoring.cost.metricCost'), value: 'cost' as const },
    { label: t('monitoring.cost.metricTokens'), value: 'tokens' as const },
])
const selectedMetric = ref<'cost' | 'tokens'>('cost')

const items = computed(() => rows.value?.items || [])
const totalItems = computed(() => rows.value?.total_items || 0)
const pageFrom = computed(() => (page.value - 1) * PAGE_SIZE + 1)
const pageTo = computed(() => Math.min(page.value * PAGE_SIZE, totalItems.value))
const emptyText = computed(() => {
    if (rowsFailed.value) return t('monitoring.cost.loadFailed')
    return appliedSearch.value ? t('monitoring.cost.noMatches') : t('monitoring.cost.noData')
})

const rowLabel = (item: CostBreakdownItem) => {
    if (item.key === '__unattributed__') return t('monitoring.cost.unattributed')
    if (item.key === '__no_group__') return t('monitoring.cost.noGroup')
    return item.label
}
const trendLines = computed(() => (top.value?.items || []).map(item => ({
    key: item.key, label: rowLabel(item), sublabel: item.sublabel, series: item.series || [],
})))
// Group and agent rows overlap, so what is left after the top ones is unknown.
const showOther = computed(() =>
    !['group', 'data_source'].includes(dimension.value) && (top.value?.total_items || 0) > TREND_LINES)

const hasEstimated = computed(() => data.value?.has_estimated_provider ?? false)
const avgCostPerCall = computed(() => {
    const calls = data.value?.total_calls || 0
    return calls > 0 ? (data.value!.total_cost_usd / calls) : 0
})

const formatNum = (n: number, digits = 2) => Number(n || 0).toFixed(digits)
const compactNum = (n: number) => Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 }).format(n || 0)
const sharePct = (item: CostBreakdownItem) => {
    const total = data.value?.total_cost_usd || 0
    if (total <= 0) return 0
    return Math.round((item.total_cost_usd / total) * 1000) / 10
}

const csvCell = (v: any) => {
    const s = String(v ?? '')
    return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
}

const exportCsv = async () => {
    if (!data.value || isExporting.value) return
    isExporting.value = true
    // Every row that matches the search, not only the page on screen.
    const by = dimension.value
    const all = await fetchBreakdown(by, appliedSearch.value ? { search: appliedSearch.value } : {})
    isExporting.value = false
    if (!all || !data.value) {
        useToast().add({ title: t('monitoring.cost.loadFailed'), color: 'red' })
        return
    }
    const dim = dimensions.value.find(d => d.value === by)?.label
    const header = [dim, 'Detail', 'Provider', 'Calls', 'Prompt tokens', 'Completion tokens',
        'Cache read tokens', 'Cache creation tokens', 'Total tokens',
        'Input cost (USD)', 'Output cost (USD)', 'Total cost (USD)', 'Share %']
    const lines: any[][] = all.items.map(i => [
        rowLabel(i), i.sublabel || '', i.provider_type || '', i.total_calls,
        i.prompt_tokens, i.completion_tokens, i.cache_read_tokens, i.cache_creation_tokens,
        i.total_tokens, i.input_cost_usd, i.output_cost_usd, i.total_cost_usd, sharePct(i),
    ])
    // Trailing total row so the export is self-checking; a searched export is
    // only part of the spend, so the overall total would not match its rows.
    if (!appliedSearch.value) {
        lines.push(['TOTAL', '', '', data.value.total_calls, data.value.total_prompt_tokens,
            data.value.total_completion_tokens, '', '', data.value.total_tokens,
            '', '', data.value.total_cost_usd, 100])
    }
    const csv = [header, ...lines].map(r => r.map(csvCell).join(',')).join('\n')

    const range = data.value.date_range
    const fname = `cost_${by}_${(range.start || '').slice(0, 10)}_${(range.end || '').slice(0, 10)}.csv`
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = fname
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
}

const baseParams = () => {
    const params = new URLSearchParams()
    if (dateRange.value.start) params.append('start_date', new Date(dateRange.value.start).toISOString())
    if (dateRange.value.end) params.append('end_date', new Date(dateRange.value.end).toISOString())
    if (consoleSelectedAgents.value.length > 0) {
        params.append('data_source_ids', consoleSelectedAgents.value.join(','))
    }
    return params
}

const fetchBreakdown = async (by: Dimension, extra: Record<string, string>) => {
    const params = baseParams()
    params.append('group_by', by)
    Object.entries(extra).forEach(([k, v]) => params.append(k, v))
    const res = await useMyFetch<CostBreakdownPage>(`/api/console/metrics/cost/breakdown?${params}`)
    return res.data.value || null
}

// Answers can arrive out of order (typing, quick tab changes): only the newest
// request of each kind may write its result.
let trendRequest = 0
let rowsRequest = 0

const fetchTrend = async (refreshTotals: boolean) => {
    if (!costLicensed.value) return  // enterprise-gated; nothing to fetch
    const request = ++trendRequest
    isLoading.value = true
    const params = baseParams()
    params.append('include_items', 'false')
    params.append('granularity', 'auto')
    const [totals, leaders] = await Promise.all([
        refreshTotals || !data.value
            ? useMyFetch<CostMetrics>(`/api/console/metrics/cost?${params}`).then(r => r.data.value || null)
            : data.value,
        fetchBreakdown(dimension.value, { limit: String(TREND_LINES), item_series: 'true', granularity: 'auto' }),
    ])
    if (request !== trendRequest) return
    data.value = totals
    top.value = leaders
    trendFailed.value = !totals || !leaders
    isLoading.value = false
}

const fetchRows = async () => {
    if (!costLicensed.value) return
    const request = ++rowsRequest
    rowsLoading.value = true
    const extra: Record<string, string> = { limit: String(PAGE_SIZE), offset: String((page.value - 1) * PAGE_SIZE) }
    if (appliedSearch.value) extra.search = appliedSearch.value
    const result = await fetchBreakdown(dimension.value, extra)
    if (request !== rowsRequest) return
    rows.value = result
    rowsFailed.value = !result
    rowsLoading.value = false
}

// Back to page 1. The page watcher loads the rows when the page changes, so
// load them here only when it already is 1.
const restartRows = () => {
    if (page.value === 1) fetchRows()
    else page.value = 1
}
watch(page, fetchRows)

const refreshAll = () => {
    fetchTrend(true)
    restartRows()
}

let searchTimer: ReturnType<typeof setTimeout> | undefined
watch(search, (value) => {
    clearTimeout(searchTimer)
    searchTimer = setTimeout(() => {
        if (value.trim() === appliedSearch.value) return
        appliedSearch.value = value.trim()
        restartRows()
    }, 300)
})
onBeforeUnmount(() => clearTimeout(searchTimer))

const setDimension = (value: Dimension) => {
    if (value === dimension.value) return
    dimension.value = value
    clearTimeout(searchTimer)
    search.value = ''
    appliedSearch.value = ''
    rows.value = null
    fetchTrend(false)
    restartRows()
}

const handlePeriodChange = (period: { label: string; value: string }) => {
    selectedPeriod.value = period
    const end = new Date()
    let start: Date | null = null
    switch (period.value) {
        case '30_days': start = new Date(); start.setDate(start.getDate() - 30); break
        case '90_days': start = new Date(); start.setDate(start.getDate() - 90); break
        case 'all_time': default: start = null; break
    }
    dateRange.value = {
        start: start ? start.toISOString().split('T')[0] : '',
        end: end.toISOString().split('T')[0]
    }
    refreshAll()
}

// Also fires once the agent list and the permission map land, which is what
// turns a raw selection into a scoped one.
watch(consoleSelectionKey, () => refreshAll())

onMounted(() => {
    handlePeriodChange(selectedPeriod.value)
})
</script>
