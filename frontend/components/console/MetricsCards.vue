<template>
    <div class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-6 gap-6 mb-8">
        <!-- Messages -->
        <div class="bg-white dark:bg-gray-900 p-6 border border-gray-200 dark:border-gray-700 rounded-xl shadow-sm">
            <div class="text-2xl font-bold text-gray-900 dark:text-white" :title="formatExact(metricsComparison?.current.total_messages)">
                {{ formatCompact(metricsComparison?.current.total_messages) }}
            </div>
            <div class="text-sm font-medium text-gray-600 dark:text-gray-400 mt-1">{{ $t('monitoring.cards.messages') }}</div>
            <div v-if="metricsComparison?.changes.total_messages" class="text-xs mt-2">
                <span :class="getChangeClass(metricsComparison.changes.total_messages.percentage)">
                    {{ formatChange(metricsComparison.changes.total_messages) }}
                </span>
            </div>
        </div>

        <!-- Queries -->
        <div class="bg-white dark:bg-gray-900 p-6 border border-gray-200 dark:border-gray-700 rounded-xl shadow-sm">
            <div class="text-2xl font-bold text-gray-900 dark:text-white" :title="formatExact(metricsComparison?.current.total_queries)">
                {{ formatCompact(metricsComparison?.current.total_queries) }}
            </div>
            <div class="text-sm font-medium text-gray-600 dark:text-gray-400 mt-1">{{ $t('monitoring.cards.queries') }}</div>
            <div v-if="metricsComparison?.changes.total_queries" class="text-xs mt-2">
                <span :class="getChangeClass(metricsComparison.changes.total_queries.percentage)">
                    {{ formatChange(metricsComparison.changes.total_queries) }}
                </span>
            </div>
        </div>

        <!-- Judge: how often the answer did the job, and how often it followed the instructions -->
        <div v-for="m in judgeCards" :key="m.key" class="bg-white dark:bg-gray-900 p-6 border border-gray-200 dark:border-gray-700 rounded-xl shadow-sm" :data-testid="`card-${m.key}`">
            <div class="text-2xl font-bold text-gray-900 dark:text-white">
                {{ m.value != null ? `${Math.round(m.value)}%` : $t('monitoring.cards.na') }}
            </div>
            <div class="text-sm font-medium text-gray-600 dark:text-gray-400 mt-1 flex items-center">
                {{ m.label }}
                <UTooltip :text="isJudgeEnabled ? m.hint : $t('monitoring.cards.judgeDisabled')">
                    <Icon name="heroicons-information-circle" class="w-4 h-4 ms-1 text-ink-muted cursor-help" />
                </UTooltip>
            </div>
            <div v-if="m.change" class="text-xs mt-2">
                <span :class="getChangeClass(m.change.percentage)">{{ formatJudgeChange(m.change) }}</span>
            </div>
        </div>

        <!-- Context Coverage -->
        <div class="bg-white dark:bg-gray-900 p-6 border hidden border-gray-200 dark:border-gray-700 rounded-xl shadow-sm">
            <div class="text-2xl font-bold text-gray-900 dark:text-white">
                {{ formatScore(metricsComparison?.current.context_effectiveness) }}
            </div>
            <div class="text-sm font-medium text-gray-600 dark:text-gray-400 mt-1 flex items-center">
                {{ $t('monitoring.cards.contextCoverage') }}
                <UTooltip :text="isJudgeEnabled ? $t('monitoring.cards.contextCoverageTooltip') : $t('monitoring.cards.judgeDisabled')">
                    <Icon name="heroicons-information-circle" class="w-4 h-4 ms-1 text-ink-muted cursor-help" />
                </UTooltip>
            </div>
            <div v-if="metricsComparison?.changes.context_effectiveness" class="text-xs mt-2">
                <span :class="getChangeClass(metricsComparison.changes.context_effectiveness.percentage)">
                    {{ formatJudgeChange(metricsComparison.changes.context_effectiveness) }}
                </span>
            </div>
        </div>

        <!-- Response Quality -->
        <div class="bg-white dark:bg-gray-900 p-6 border hidden border-gray-200 dark:border-gray-700 rounded-xl shadow-sm">
            <div class="text-2xl font-bold text-gray-900 dark:text-white">
                {{ formatScore(metricsComparison?.current.response_quality) }}
            </div>
            <div class="text-sm font-medium text-gray-600 dark:text-gray-400 mt-1 flex items-center">
                {{ $t('monitoring.cards.responseQuality') }}
                <UTooltip :text="isJudgeEnabled ? $t('monitoring.cards.responseQualityTooltip') : $t('monitoring.cards.judgeDisabled')">
                    <Icon name="heroicons-information-circle" class="w-4 h-4 ms-1 text-ink-muted cursor-help" />
                </UTooltip>
            </div>
            <div v-if="metricsComparison?.changes.response_quality" class="text-xs mt-2">
                <span :class="getChangeClass(metricsComparison.changes.response_quality.percentage)">
                    {{ formatJudgeChange(metricsComparison.changes.response_quality) }}
                </span>
            </div>
        </div>

        <!-- Feedbacks -->
        <div class="bg-white dark:bg-gray-900 p-6 border border-gray-200 dark:border-gray-700 rounded-xl shadow-sm">
            <div class="text-2xl font-bold text-gray-900 dark:text-white" :title="formatExact(metricsComparison?.current.total_feedbacks)">
                {{ formatCompact(metricsComparison?.current.total_feedbacks) }}
            </div>
            <div class="text-sm font-medium text-gray-600 dark:text-gray-400 mt-1">{{ $t('monitoring.cards.feedbacks') }}</div>
            <div v-if="metricsComparison?.changes.total_feedbacks" class="text-xs mt-2">
                <span :class="getChangeClass(metricsComparison.changes.total_feedbacks.percentage)">
                    {{ formatChange(metricsComparison.changes.total_feedbacks) }}
                </span>
            </div>
        </div>

        <!-- Active Users -->
        <div class="bg-white dark:bg-gray-900 p-6 border border-gray-200 dark:border-gray-700 rounded-xl shadow-sm">
            <div class="text-2xl font-bold text-gray-900 dark:text-white" :title="formatExact(metricsComparison?.current.active_users)">
                {{ formatCompact(metricsComparison?.current.active_users) }}
            </div>
            <div class="text-sm font-medium text-gray-600 dark:text-gray-400 mt-1">{{ $t('monitoring.cards.activeUsers') }}</div>
            <div v-if="metricsComparison?.changes.active_users" class="text-xs mt-2">
                <span :class="getChangeClass(metricsComparison.changes.active_users.percentage)">
                    {{ formatChange(metricsComparison.changes.active_users) }}
                </span>
            </div>
        </div>
    </div>
</template>

<script setup lang="ts">
interface MetricChange {
    absolute: number
    percentage: number
}

interface SimpleMetrics {
    total_messages: number
    total_queries: number
    total_feedbacks: number
    accuracy: string
    instructions_coverage: string
    instructions_effectiveness: number
    context_effectiveness: number
    response_quality: number
    /** Percent of judged answers; null when nothing was judged. */
    task_completed: number | null
    followed_instructions: number | null
    active_users: number
}

interface MetricsComparison {
    current: SimpleMetrics
    previous: SimpleMetrics
    changes: Record<string, MetricChange>
    period_days: number
}

interface Props {
    metricsComparison: MetricsComparison | null
}

const props = defineProps<Props>()

const { isJudgeEnabled } = useOrgSettings()

const formatChange = (change: MetricChange) => {
    const sign = change.percentage > 0 ? '+' : ''
    return `${sign}${change.percentage.toFixed(1)}% (${sign}${formatCompact(change.absolute)})`
}

const formatJudgeChange = (change: MetricChange) => {
    const sign = change.percentage > 0 ? '+' : ''
    return `${sign}${change.percentage.toFixed(1)}% (${sign}${change.absolute.toFixed(1)})`
}

const { t, locale } = useI18n()

const judgeCards = computed(() => {
    const m = props.metricsComparison
    const card = (key: 'task_completed' | 'followed_instructions', label: string, hint: string) =>
        ({ key, label, hint, value: m?.current?.[key] ?? null, change: m?.changes?.[key] })
    return [
        card('task_completed', t('monitoring.cards.taskCompleted'), t('monitoring.cards.taskCompletedTooltip')),
        card('followed_instructions', t('monitoring.cards.followedInstructions'), t('monitoring.cards.followedInstructionsTooltip')),
    ]
})

// Large counts read as 1.2K / 3.4M; the exact value stays in the hover title.
const formatCompact = (value: number | null | undefined) =>
    new Intl.NumberFormat(locale.value, { notation: 'compact', maximumFractionDigits: 1 }).format(value || 0)

const formatExact = (value: number | null | undefined) =>
    new Intl.NumberFormat(locale.value).format(value || 0)

const formatScore = (score: number | undefined) => {
    if (score === undefined || score === null) return t('monitoring.cards.na')
    return score.toFixed(1)
}

const getChangeClass = (percentage: number) => {
    if (percentage > 0) return 'text-green-600'
    if (percentage < 0) return 'text-red-600'
    return 'text-gray-500'
}
</script>
