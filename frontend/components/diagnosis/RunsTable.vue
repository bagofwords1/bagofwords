<template>
    <div class="mt-4 bg-white dark:bg-gray-900 shadow-sm border border-gray-200 dark:border-gray-700 rounded-lg overflow-hidden">
        <div class="overflow-x-auto">
            <table class="min-w-full divide-y divide-gray-200 dark:divide-gray-700">
                <thead class="bg-gray-50 dark:bg-gray-900">
                    <tr>
                        <th v-for="col in columns" :key="col.key" :class="['px-2 py-3 text-xs font-medium text-gray-500 dark:text-gray-400 uppercase tracking-wider whitespace-nowrap', col.align === 'right' ? 'text-end' : 'text-start']">
                            <button v-if="col.sort" type="button" class="inline-flex items-center gap-1 uppercase tracking-wider hover:text-gray-700 dark:hover:text-gray-200" @click="$emit('sort', col.sort)">
                                {{ col.label }}
                                <UIcon v-if="sort === col.sort" :name="dir === 'asc' ? 'i-heroicons-chevron-up' : 'i-heroicons-chevron-down'" class="w-3 h-3" />
                            </button>
                            <span v-else>{{ col.label }}</span>
                        </th>
                    </tr>
                </thead>
                <tbody class="divide-y divide-gray-200 dark:divide-gray-700 text-xs">
                    <template v-for="item in items" :key="item.id">
                        <tr class="hover:bg-gray-50 dark:hover:bg-gray-800 cursor-pointer" data-testid="run-row" @click="$emit('open', item)">
                            <td class="px-2 py-3 whitespace-nowrap text-gray-500 dark:text-gray-400 align-top tabular-nums">{{ fmtWhen(item.created_at, locale) }}</td>
                            <td class="px-2 py-3 align-top">
                                <UTooltip v-if="item.status === 'stale'" :text="$t('monitoring.diagnosis.staleHelp')">
                                    <span class="inline-flex px-2 py-0.5 rounded-full font-medium" :class="statusClass(item.status)">{{ $t('monitoring.diagnosis.statusStale') }}</span>
                                </UTooltip>
                                <span v-else class="inline-flex px-2 py-0.5 rounded-full font-medium" :class="statusClass(item.status)">{{ item.status }}</span>
                            </td>
                            <!-- w-full + max-w-0 lets this column absorb the remaining width and
                                 truncate, so the fixed columns to its right always fit. -->
                            <td class="px-2 py-3 align-top w-full max-w-0">
                                <div class="flex items-start gap-2 min-w-0">
                                    <button type="button" class="mt-0.5 text-ink-muted hover:text-ink-2 flex-shrink-0" :aria-label="$t('monitoring.diagnosis.expandRow')" data-testid="expand-row" @click.stop="toggle(item)">
                                        <UIcon :name="expanded.has(item.id) ? 'i-heroicons-chevron-down' : 'i-heroicons-chevron-right'" class="w-3 h-3" />
                                    </button>
                                    <div class="min-w-0">
                                        <div class="flex items-center gap-1.5 text-gray-900 dark:text-white">
                                            <UTooltip v-if="platformOf(item)" :text="platformOf(item)!.label">
                                                <img v-if="platformOf(item)!.img" :src="platformOf(item)!.img!" class="h-3.5 w-3.5 inline flex-shrink-0" :alt="platformOf(item)!.label" />
                                                <UIcon v-else :name="platformOf(item)!.icon!" class="w-3.5 h-3.5 flex-shrink-0 text-ink-muted" />
                                            </UTooltip>
                                            <!-- Private connection, someone else's run: the row stays, the prompt does not. -->
                                            <span v-if="item.content_withheld" class="inline-flex items-center gap-1 min-w-0 text-ink-muted" :title="$t('monitoring.diagnosis.privateContentHelp')" data-testid="run-private-content">
                                                <UIcon name="i-heroicons-lock-closed" class="w-3.5 h-3.5 flex-shrink-0" />
                                                <span class="truncate">{{ $t('monitoring.diagnosis.privateContent') }}</span>
                                            </span>
                                            <span v-else v-text-dir class="truncate" :title="item.prompt">{{ item.prompt || '—' }}</span>
                                        </div>
                                        <div class="flex items-center gap-1.5 mt-0.5 text-2xs text-ink-muted truncate">
                                            <button v-if="item.report.id" type="button" class="text-ink-muted hover:text-blue-600 hover:underline truncate" :title="$t('monitoring.diagnosis.pivotReport')" @click.stop="$emit('pivot', `report_id:${item.report.id}`)">{{ item.content_withheld ? $t('monitoring.diagnosis.privateConversation') : (item.report.title || item.report.id) }}</button>
                                            <NuxtLink v-if="item.report.id && isFullAdmin && !item.content_withheld" :to="`/reports/${item.report.id}`" target="_blank" class="flex-shrink-0 inline-flex text-ink-muted hover:text-blue-600" :title="$t('monitoring.diagnosis.openReport')" :aria-label="$t('monitoring.diagnosis.openReport')" data-testid="open-report" @click.stop>
                                                <UIcon name="i-heroicons-arrow-top-right-on-square" class="w-3 h-3" />
                                            </NuxtLink>
                                            <template v-if="item.origin_app">
                                                <span>·</span>
                                                <span class="inline-flex items-center gap-1 whitespace-nowrap" data-testid="run-origin-app"
                                                      :title="$t(item.origin_app.type === 'host_app' ? 'monitoring.diagnosis.viaHostApp' : 'monitoring.diagnosis.viaOauthApp')">
                                                    <UIcon :name="item.origin_app.type === 'host_app' ? 'i-heroicons-window' : 'i-heroicons-key'" class="w-3 h-3" />
                                                    {{ item.origin_app.name || $t('monitoring.diagnosis.removedApp') }}
                                                </span>
                                            </template>
                                            <template v-if="item.report.turn">
                                                <span>·</span>
                                                <span class="whitespace-nowrap">{{ $t('monitoring.diagnosis.turnOf', { n: item.report.turn, m: item.report.turns || item.report.turn }) }}</span>
                                            </template>
                                            <template v-if="item.error">
                                                <span>·</span>
                                                <span class="text-red-700 dark:text-red-400 truncate font-mono" :title="item.error">{{ item.error }}</span>
                                            </template>
                                        </div>
                                    </div>
                                </div>
                            </td>
                            <td class="px-2 py-3 whitespace-nowrap align-top text-gray-900 dark:text-white max-w-[120px] truncate">
                                <button type="button" class="hover:underline truncate max-w-full" :title="item.user.email || ''" @click.stop="$emit('pivot', item.user.name ? `user:${quote(item.user.name)}` : '')">{{ item.user.name || '—' }}</button>
                            </td>
                            <td class="px-2 py-3 whitespace-nowrap align-top text-gray-900 dark:text-white max-w-[160px]" :title="[...item.agents, ...(item.tried_agents || [])].map(a => a.name).join(', ')">
                                <button
                                    v-if="item.folder"
                                    type="button"
                                    class="mb-1 inline-flex items-center gap-1 min-w-0 max-w-full text-ink-muted hover:underline"
                                    :title="$t('monitoring.diagnosis.pivotFolder')"
                                    data-testid="folder-chip"
                                    @click.stop="$emit('pivot', `folder:${quote(item.folder.name)}`)"
                                >
                                    <UIcon name="i-heroicons-folder" class="h-3.5 w-3.5 flex-shrink-0" />
                                    <span class="truncate">{{ item.folder.name }}</span>
                                </button>
                                <div v-if="item.agents.length || item.tried_agents?.length" class="flex items-center gap-1.5 min-w-0">
                                    <button
                                        v-for="a in item.agents"
                                        :key="a.id"
                                        type="button"
                                        class="inline-flex items-center gap-1 min-w-0 hover:underline"
                                        :class="item.agents.length + (item.tried_agents?.length || 0) > 1 ? 'max-w-[72px]' : 'max-w-full'"
                                        :title="a.name"
                                        data-testid="agent-chip"
                                        @click.stop="$emit('pivot', `agent:${quote(a.name)}`)"
                                    >
                                        <DataSourceIcon :type="a.type" :connector-key="a.connector_key" :icon-token="a.icon_token" :icon="a.icon" class="h-3.5 w-3.5 flex-shrink-0" />
                                        <span class="truncate">{{ a.name }}</span>
                                    </button>
                                    <button
                                        v-for="a in item.tried_agents || []"
                                        :key="'tried-' + a.id"
                                        type="button"
                                        class="inline-flex items-center gap-1 min-w-0 text-ink-muted hover:underline"
                                        :class="item.agents.length + item.tried_agents.length > 1 ? 'max-w-[72px]' : 'max-w-full'"
                                        :title="`${a.name} · ${$t(a.failed ? 'monitoring.diagnosis.triedAgent' : 'monitoring.diagnosis.triedAgentNoFailure', { failed: a.failed, calls: a.calls })}`"
                                        data-testid="tried-agent-chip"
                                        @click.stop="$emit('pivot', `agent:${quote(a.name)}`)"
                                    >
                                        <span class="relative flex-shrink-0">
                                            <DataSourceIcon :type="a.type" :connector-key="a.connector_key" :icon="a.icon" class="h-3.5 w-3.5 opacity-50 grayscale" />
                                            <UIcon v-if="a.failed" name="i-heroicons-x-circle-solid" class="absolute -bottom-1 -end-1 h-2.5 w-2.5 text-red-500" />
                                        </span>
                                        <span class="truncate">{{ a.name }}</span>
                                    </button>
                                </div>
                                <span v-else-if="!item.folder" class="text-ink-muted">—</span>
                            </td>
                            <td class="px-2 py-3 whitespace-nowrap align-top">
                                <UTooltip v-if="!item.indexed" :text="$t('monitoring.diagnosis.notIndexed')"><span class="text-gray-300 dark:text-gray-600">…</span></UTooltip>
                                <div v-else-if="item.tools.total" class="flex items-center gap-2">
                                    <div class="flex gap-0.5">
                                        <span v-for="i in Math.min(item.tools.total, 6)" :key="i" class="inline-block w-2 h-2 rounded-sm" :class="i <= item.tools.failed ? 'bg-red-500' : 'bg-green-500'"></span>
                                    </div>
                                    <span class="text-ink-muted">{{ item.tools.total }}</span>
                                    <span v-if="item.tools.failed" class="text-red-700 dark:text-red-400">· {{ $t('monitoring.diagnosis.nFailed', { n: item.tools.failed }) }}</span>
                                </div>
                                <span v-else class="text-ink-muted">—</span>
                            </td>
                            <td class="px-2 py-3 whitespace-nowrap align-top text-end tabular-nums text-gray-900 dark:text-white">{{ fmtDuration(item.duration_ms) }}</td>
                            <td class="px-2 py-3 whitespace-nowrap align-top text-gray-900 dark:text-white max-w-[160px]" data-testid="run-model">
                                <span v-if="!item.indexed" class="text-gray-300 dark:text-gray-600">…</span>
                                <button v-else-if="item.model" type="button" class="font-mono truncate max-w-full hover:underline" dir="ltr" :title="$t('monitoring.diagnosis.pivotModel')" @click.stop="$emit('pivot', `llm:${quote(item.model)}`)">{{ item.model }}</button>
                                <span v-else class="text-ink-muted">—</span>
                            </td>
                            <td class="px-2 py-3 whitespace-nowrap align-top text-end tabular-nums text-gray-900 dark:text-white" :title="item.model ? `${item.model} · ${fmtTokens(item.tokens)} tokens` : (item.indexed ? '' : $t('monitoring.diagnosis.notIndexed'))">
                                <span v-if="!item.indexed" class="text-gray-300 dark:text-gray-600">…</span>
                                <template v-else>{{ fmtCost(item.cost_usd, item.cost_is_partial) }}</template>
                            </td>
                            <td class="px-2 py-3 whitespace-nowrap align-top">
                                <UTooltip :text="feedbackText(item)" :prevent="!feedbackText(item)">
                                    <span v-if="item.feedback !== 'none'" class="inline-flex px-2 py-0.5 rounded-full font-medium" :class="item.feedback === 'positive' ? 'bg-green-100 dark:bg-green-900/50 text-green-800 dark:text-green-300' : 'bg-red-100 dark:bg-red-900/50 text-red-800 dark:text-red-300'">
                                        {{ item.feedback === 'positive' ? $t('monitoring.diagnosis.feedbackPositive') : $t('monitoring.diagnosis.feedbackNegative') }}
                                    </span>
                                    <span v-else class="text-ink-muted">—</span>
                                </UTooltip>
                            </td>
                            <!-- What the judge found; a click keeps the runs like this one. -->
                            <td class="px-2 py-3 whitespace-nowrap align-top" data-testid="run-judge">
                                <UTooltip v-if="judgeCell(item)" :text="judgeCell(item)!.hint" :prevent="!judgeCell(item)!.hint">
                                    <button
                                        type="button"
                                        :class="[PILL, PILL_TONE[judgeCell(item)!.tone], 'hover:underline']"
                                        :title="$t('monitoring.diagnosis.pivotJudge')"
                                        @click.stop="$emit('pivot', judgeCell(item)!.terms)"
                                    >
                                        {{ judgeCell(item)!.label }}<span v-if="judgeCell(item)!.more" class="ms-1">+{{ judgeCell(item)!.more }}</span>
                                    </button>
                                </UTooltip>
                                <span v-else class="text-ink-muted">—</span>
                            </td>
                        </tr>
                        <!-- Child rows: the run's tool calls -->
                        <tr v-if="expanded.has(item.id)" :key="item.id + ':calls'" data-testid="tool-calls">
                            <td colspan="11" class="p-0">
                                <div v-if="!calls[item.id]" class="px-12 py-2 text-2xs text-ink-muted bg-gray-50 dark:bg-gray-800/50">{{ $t('monitoring.diagnosis.loadingCalls') }}</div>
                                <div v-else-if="!calls[item.id].length" class="px-12 py-2 text-2xs text-ink-muted bg-gray-50 dark:bg-gray-800/50">{{ $t('monitoring.diagnosis.noCalls') }}</div>
                                <div
                                    v-for="c in calls[item.id]"
                                    :key="c.id"
                                    class="flex items-center gap-4 h-9 ps-10 pe-4 border-s-2 ms-4 text-xs cursor-pointer group"
                                    :class="matched(item, c) ? 'bg-red-50/60 dark:bg-red-950/30 border-red-300 dark:border-red-800 hover:bg-red-50' : 'bg-gray-50 dark:bg-gray-800/50 border-gray-200 dark:border-gray-700 hover:bg-gray-100 dark:hover:bg-gray-800'"
                                    :title="$t('monitoring.diagnosis.openCall')"
                                    data-testid="tool-call-row"
                                    @click.stop="$emit('openCall', item, c)"
                                >
                                    <span class="w-[64px] flex-shrink-0 text-ink-muted tabular-nums whitespace-nowrap">{{ fmtTime(c.started_at, locale) }}</span>
                                    <span class="w-[70px] flex-shrink-0"><span class="inline-flex px-2 py-0.5 rounded-full font-medium" :class="statusClass(c.status)">{{ c.status === 'success' ? 'ok' : c.status }}</span></span>
                                    <span class="w-[200px] flex-shrink-0 font-mono text-gray-900 dark:text-white truncate">{{ c.tool }}<span v-if="c.action" class="text-ink-muted"> · </span><span v-if="c.action" class="text-ink-muted">{{ c.action }}</span></span>
                                    <span class="w-11 flex-shrink-0 text-end text-ink-muted tabular-nums">{{ c.attempt }}<span v-if="c.max_retries"> / {{ c.max_retries + 1 }}</span></span>
                                    <span class="w-14 flex-shrink-0 text-end tabular-nums text-gray-900 dark:text-white">{{ fmtDuration(c.duration_ms) }}</span>
                                    <!-- What the tool was asked, the tables it touched, and what it said -->
                                    <span class="flex items-center gap-2 min-w-0 flex-grow">
                                        <span v-if="c.args_preview" class="font-mono text-2xs text-gray-600 dark:text-gray-300 truncate max-w-[45%]" :title="c.args_preview" data-testid="call-args">{{ c.args_preview }}</span>
                                        <button
                                            v-for="tbl in c.tables"
                                            :key="tbl"
                                            type="button"
                                            class="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-blue-50 dark:bg-blue-900/30 text-blue-700 dark:text-blue-300 text-2xs font-mono whitespace-nowrap hover:bg-blue-100 dark:hover:bg-blue-900/50 flex-shrink-0"
                                            :title="$t('monitoring.diagnosis.tableTitle', { table: tbl })"
                                            data-testid="call-table"
                                            @click.stop="$emit('pivot', `table:${quote(tbl)}`)"
                                        ><UIcon name="i-heroicons-table-cells" class="w-3 h-3" />{{ tbl }}</button>
                                        <span v-if="c.content_withheld" class="inline-flex items-center gap-1 text-2xs text-ink-muted" data-testid="call-private-content"><UIcon name="i-heroicons-lock-closed" class="w-3 h-3" />{{ $t('monitoring.diagnosis.privateContent') }}</span>
                                        <span v-if="c.error" class="font-mono text-2xs text-red-700 dark:text-red-400 truncate" :title="c.error">{{ c.error }}</span>
                                        <span v-else-if="c.output_preview" class="text-2xs text-ink-muted truncate" :title="c.result_summary || c.output_preview" data-testid="call-output">→ {{ c.output_preview }}</span>
                                    </span>
                                    <UIcon name="i-heroicons-arrow-top-right-on-square" class="w-3.5 h-3.5 text-gray-300 group-hover:text-ink-muted flex-shrink-0" />
                                </div>
                            </td>
                        </tr>
                    </template>
                </tbody>
            </table>
        </div>

        <div v-if="!items.length && !loading" class="text-center py-12">
            <UIcon name="i-heroicons-magnifying-glass" class="mx-auto h-10 w-10 text-gray-300 dark:text-gray-600" />
            <h3 class="mt-2 text-sm font-medium text-gray-900 dark:text-white">{{ $t('monitoring.diagnosis.emptyTitle') }}</h3>
            <p class="mt-1 text-sm text-gray-500 dark:text-gray-400">{{ $t('monitoring.diagnosis.emptySubtitle') }}</p>
            <div class="mt-3 flex items-center justify-center gap-2 text-xs">
                <button v-for="ex in examples" :key="ex" type="button" class="font-mono px-2 py-1 rounded bg-gray-100 dark:bg-gray-800 text-blue-700 dark:text-blue-300 hover:bg-gray-200" @click="$emit('example', ex)">{{ ex }}</button>
            </div>
        </div>

        <div v-if="nextCursor" class="border-t border-gray-200 dark:border-gray-700 px-4 py-2 flex items-center justify-between text-xs text-ink-muted">
            <span>{{ $t('monitoring.diagnosis.showingOf', { n: items.length, total }) }}</span>
            <UButton size="xs" color="gray" variant="ghost" :loading="loadingMore" @click="$emit('more')">{{ $t('monitoring.diagnosis.loadMore') }}</UButton>
        </div>
    </div>
</template>

<script setup lang="ts">
import DataSourceIcon from '~/components/DataSourceIcon.vue'
import { fmtCost, fmtDuration, fmtTime, fmtTokens, fmtWhen, type RunItem, type ToolCall } from '~/composables/useDiagnosisQuery'
import { issueLabel, PILL, PILL_TONE } from '~/utils/judge'

const props = defineProps<{
    items: RunItem[]
    calls: Record<string, ToolCall[]>
    loading: boolean
    loadingMore: boolean
    nextCursor: string | null
    total: number
    sort: string
    dir: 'asc' | 'desc'
}>()
// Only full admins can open any report; other monitoring roles would 403 on
// reports they don't own, so the link stays hidden for them.
const isFullAdmin = computed(() => useCan('full_admin_access'))
const emit = defineEmits<{
    (e: 'open', item: RunItem): void
    (e: 'openCall', item: RunItem, call: ToolCall): void
    (e: 'expand', item: RunItem): void
    (e: 'pivot', terms: string): void
    (e: 'sort', key: string): void
    (e: 'more'): void
    (e: 'example', q: string): void
}>()
const { t, te, locale } = useI18n()

const columns = computed(() => [
    { key: 'time', label: t('monitoring.diagnosis.colTime'), sort: 'created' },
    { key: 'status', label: t('monitoring.diagnosis.colStatus') },
    { key: 'prompt', label: t('monitoring.diagnosis.colPrompt') },
    { key: 'user', label: t('monitoring.diagnosis.colUser') },
    { key: 'agent', label: t('monitoring.diagnosis.colAgent') },
    { key: 'tools', label: t('monitoring.diagnosis.colTools'), sort: 'tools.failed' },
    { key: 'duration', label: t('monitoring.diagnosis.colDuration'), sort: 'duration', align: 'right' },
    { key: 'model', label: t('monitoring.diagnosis.colModel') },
    { key: 'cost', label: t('monitoring.diagnosis.colCost'), sort: 'cost', align: 'right' },
    { key: 'feedback', label: t('monitoring.diagnosis.colFeedback') },
    { key: 'judge', label: t('monitoring.diagnosis.colJudge') },
])

const examples = ['status:error', 'tool:create_data tool.status:error', 'duration:>30s', 'judge.status:confirmed']

const expanded = ref<Set<string>>(new Set())
// Matched rows (a tool.* query) open on load; reset when the page changes.
watch(() => props.items, (items) => {
    const next = new Set<string>()
    for (const it of items) if (it.matched_tool_call_ids.length && (expanded.value.has(it.id) || !props.calls[it.id])) next.add(it.id)
    for (const it of items) if (expanded.value.has(it.id)) next.add(it.id)
    expanded.value = next
    for (const it of items) if (next.has(it.id) && !props.calls[it.id]) emit('expand', it)
}, { immediate: true })

const toggle = (item: RunItem) => {
    const next = new Set(expanded.value)
    if (next.has(item.id)) next.delete(item.id)
    else {
        next.add(item.id)
        if (!props.calls[item.id]) emit('expand', item)
    }
    expanded.value = next
}

const matched = (item: RunItem, c: ToolCall) => item.matched_tool_call_ids.includes(c.id)

const quote = (v: string) => (/[\s()"]/.test(v) ? `"${v}"` : v)

const statusClass = (s: string) => {
    if (s === 'error' || s === 'sigkill') return 'bg-red-100 dark:bg-red-900/50 text-red-800 dark:text-red-300'
    if (s === 'success') return 'bg-green-100 dark:bg-green-900/50 text-green-800 dark:text-green-300'
    if (s === 'stale' || s === 'stopped') return 'bg-amber-100 dark:bg-amber-900/40 text-amber-800 dark:text-amber-300'
    return 'bg-gray-100 dark:bg-gray-800 text-gray-700 dark:text-gray-300'
}

// What the person wrote with their thumbs up or down.
const feedbackText = (item: RunItem) => (item.feedback_message ? `"${item.feedback_message}"` : '')

interface JudgeCell { label: string; more: number; tone: keyof typeof PILL_TONE; terms: string; hint: string }
const judgeCell = (item: RunItem): JudgeCell | null => {
    const j = item.judge
    const cell = (key: string, tone: keyof typeof PILL_TONE, terms: string, hint = '') =>
        ({ label: t(`judge.status.${key}`), more: 0, tone, terms, hint })
    if (j.status === 'passed') return cell('passed', 'good', 'judge.status:passed')
    if (j.status === 'unconfirmed') return cell('unconfirmed', 'neutral', 'judge.status:unconfirmed', t('judge.statusHint.unconfirmed'))
    if (j.status === 'not_scored') return cell('not_scored', 'neutral', 'judge.status:not_scored')
    if (j.status && j.issues.length) {
        return {
            label: issueLabel(j.issues[0], t, te),
            more: j.issues.length - 1,
            tone: j.status === 'confirmed' ? 'bad' : 'warn',
            terms: `judge.issue:${j.issues[0]}`,
            hint: [
                ...(j.issues.length > 1 ? [j.issues.map(i => issueLabel(i, t, te)).join(', ')] : []),
                ...(j.status === 'flagged' ? [t('judge.statusHint.flagged')] : []),
            ].join(' · '),
        }
    }
    if (j.status) return cell(j.status, j.status === 'confirmed' ? 'bad' : 'warn', `judge.status:${j.status}`)
    // Scored before the current checks: the three 1-5 scores.
    if (j.confidence == null) return null
    return {
        label: t('judge.earlier'), more: 0, tone: 'neutral', terms: `judge.confidence:${j.confidence}`,
        hint: [
            `${t('monitoring.diagnosis.judgeConfidence')} ${j.confidence}`,
            `${t('monitoring.diagnosis.judgeInstructions')} ${j.instructions ?? '—'}`,
            `${t('monitoring.diagnosis.judgeContext')} ${j.context ?? '—'}`,
        ].join(' · '),
    }
}

const PLATFORM_LABELS: Record<string, string> = { slack: 'Slack', teams: 'Microsoft Teams', email: 'Email', mcp: 'MCP', api: 'API' }
const PLATFORM_ICON: Record<string, string> = { email: 'i-heroicons-envelope', mcp: 'i-heroicons-cpu-chip', api: 'i-heroicons-code-bracket' }
const platformOf = (item: RunItem) => {
    const p = (item.platform || 'web').toLowerCase()
    if (p === 'web' || !(p in PLATFORM_LABELS)) return null
    return { label: PLATFORM_LABELS[p], img: p in PLATFORM_ICON ? null : `/icons/${p}.png`, icon: PLATFORM_ICON[p] || null }
}
</script>
