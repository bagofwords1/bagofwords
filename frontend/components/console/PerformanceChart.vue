<template>
    <ConsoleChartCard :is-loading="isLoading" :option="chartOptions">
        <template #header>
            <h3 class="text-lg font-semibold text-gray-900 dark:text-white">{{ $t('monitoring.charts.performanceTitle') }}</h3>
            <p class="text-sm text-gray-500 dark:text-gray-400 mt-1 flex items-center">
                <span>{{ $t('monitoring.charts.performanceSubtitle') }}</span>
                <UTooltip v-if="!isJudgeEnabled" :text="$t('monitoring.cards.judgeDisabled')">
                    <Icon name="heroicons-information-circle" class="w-4 h-4 ms-2 text-ink-muted cursor-help" />
                </UTooltip>
            </p>
        </template>
        <template #empty>
            <div class="flex items-center justify-center h-full">
                <div class="text-center">
                    <div class="text-ink-muted text-sm">{{ $t('monitoring.charts.performanceEmpty') }}</div>
                    <div class="text-ink-muted text-xs mt-1">{{ $t('monitoring.charts.performanceEmptyHint') }}</div>
                </div>
            </div>
        </template>
    </ConsoleChartCard>
</template>

<script setup lang="ts">
import ConsoleChartCard from '~/components/console/ConsoleChartCard.vue'
import { use } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { LineChart } from 'echarts/charts'
import {
    TitleComponent,
    TooltipComponent,
    GridComponent,
    LegendComponent,
    MarkLineComponent,
} from 'echarts/components'
import type { EChartsOption, SeriesOption } from 'echarts'
const { isJudgeEnabled } = useOrgSettings()
const { t, locale } = useI18n()

// Register ECharts components
use([
    CanvasRenderer,
    LineChart,
    TitleComponent,
    TooltipComponent,
    GridComponent,
    LegendComponent,
    MarkLineComponent,
])

interface TimeSeriesPointFloat {
    date: string
    value: number
}

interface PerformanceMetrics {
    accuracy: TimeSeriesPointFloat[]
    instructions_coverage: TimeSeriesPointFloat[]
    instructions_effectiveness: TimeSeriesPointFloat[]
    context_effectiveness: TimeSeriesPointFloat[]
    response_quality: TimeSeriesPointFloat[]
    positive_feedback_rate: TimeSeriesPointFloat[]
    // Only the days that have judged answers.
    task_completed: TimeSeriesPointFloat[]
    followed_instructions: TimeSeriesPointFloat[]
    /** The day the current judge took over, when both judges are in the range. */
    judge_changed_on: string | null
}

interface Props {
    performanceMetrics: PerformanceMetrics | null
    isLoading: boolean
}

const props = defineProps<Props>()

const dayLabel = (day: string) => {
    // The server sends plain days; a Date of one is UTC midnight, the day
    // before west of it.
    const [y, m, d] = day.slice(0, 10).split('-').map(Number)
    return new Intl.DateTimeFormat(locale.value, { month: 'short', day: 'numeric' }).format(new Date(y, m - 1, d))
}

const chartOptions = computed((): EChartsOption | null => {
    const m = props.performanceMetrics
    if (!m) return null

    const byDay = (points: TimeSeriesPointFloat[] | undefined, skipZero = false) =>
        new Map((points || []).filter(p => !skipZero || p.value > 0).map(p => [p.date.slice(0, 10), p.value]))
    const completed = byDay(m.task_completed)
    const followed = byDay(m.followed_instructions)
    // Scores of the earlier judge: days it scored nothing are sent as 0.
    const coverage = byDay(m.instructions_effectiveness, true)

    const days = [...new Set([...completed.keys(), ...followed.keys(), ...coverage.keys()])].sort()
    if (!days.length) return null
    const dates = days.map(dayLabel)

    const numDates = dates.length
    let interval = 0
    if (numDates > 20) {
        interval = Math.floor(numDates / 8)
    } else if (numDates > 10) {
        interval = Math.floor(numDates / 6)
    }

    const line = (name: string, values: Map<string, number>, color: string, type: 'solid' | 'dashed' = 'solid'): SeriesOption => ({
        name,
        type: 'line',
        data: days.map(d => values.get(d) ?? null),
        smooth: true,
        connectNulls: true,
        // A single day draws no line, so show its point.
        showSymbol: values.size < 2,
        lineStyle: { width: type === 'dashed' ? 2 : 3, color, type },
        itemStyle: { color },
    })

    const series: SeriesOption[] = []
    if (completed.size) series.push(line(t('monitoring.cards.taskCompleted'), completed, '#4ade80'))
    if (followed.size) series.push(line(t('monitoring.cards.followedInstructions'), followed, '#3b82f6'))
    if (coverage.size) series.push(line(t('monitoring.charts.coverageEarlier'), coverage, '#9ca3af', 'dashed'))

    // The two judges measure different things: mark the day one replaced the other.
    const changedAt = m.judge_changed_on ? days.findIndex(d => d >= m.judge_changed_on!) : -1
    if (changedAt >= 0) {
        (series[0] as any).markLine = {
            symbol: 'none',
            silent: true,
            lineStyle: { color: '#9ca3af', type: 'dashed', width: 1 },
            label: { formatter: t('monitoring.charts.newJudge'), color: '#9ca3af', fontSize: 11, position: 'insideEndTop', rotate: 0 },
            data: [{ xAxis: changedAt }],
        }
    }

    return {
        tooltip: {
            trigger: 'axis',
            axisPointer: {
                type: 'line',
                lineStyle: {
                    color: '#999',
                    width: 1,
                    type: 'dashed'
                }
            },
            backgroundColor: 'rgba(50, 50, 50, 0.9)',
            borderColor: 'transparent',
            textStyle: {
                color: '#fff',
                fontSize: 12
            },
            formatter: (params: any) => {
                let tooltip = `<div style="font-weight: 600; margin-bottom: 4px;">${params[0].axisValue}</div>`
                params.forEach((param: any) => {
                    if (param.value == null) return
                    const formattedValue = `${Math.round(param.value)}%`
                    tooltip += `<div style="display: flex; align-items: center; margin-bottom: 2px;">
                        <span style="display: inline-block; width: 10px; height: 10px; background-color: ${param.color}; border-radius: 50%; margin-right: 8px;"></span>
                        <span style="margin-right: 8px;">${param.seriesName}:</span>
                        <span style="font-weight: 600;">${formattedValue}</span>
                    </div>`
                })
                return tooltip
            }
        },
        grid: {
            left: '3%',
            right: '4%',
            bottom: '15%',
            top: '5%',
            containLabel: true,
            show: true,
            borderColor: '#f0f0f0'
        },
        xAxis: {
            type: 'category',
            data: dates,
            axisLine: {
                lineStyle: {
                    color: '#e0e0e0'
                }
            },
            axisTick: {
                show: false
            },
            axisLabel: {
                interval: interval,
                color: '#666',
                fontSize: 12
            },
            splitLine: {
                show: false
            }
        },
        yAxis: {
            type: 'value',
            min: 0,
            max: 100,
            axisLine: {
                show: false
            },
            axisTick: {
                show: false
            },
            axisLabel: {
                color: '#666',
                fontSize: 12,
                formatter: (value: number) => `${value.toFixed(0)}%`
            },
            splitLine: {
                show: true,
                lineStyle: {
                    color: '#f0f0f0',
                    type: 'dashed'
                }
            }
        },
        legend: {
            show: true,
            bottom: 10,
            textStyle: {
                fontSize: 12,
                color: '#666'
            },
            icon: 'circle',
            itemWidth: 8,
            itemHeight: 8
        },
        series
    }
})
</script>
