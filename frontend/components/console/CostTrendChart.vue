<template>
    <VChart
        :theme="colorMode.value === 'dark' ? 'dark' : undefined"
        class="chart"
        :option="option"
        autoresize
    />
</template>

<script setup lang="ts">
// Spend over time, one line per top user / group / model. "Other" and "Total"
// are in the legend but start off: in a large organization they are far bigger
// than any single line and would flatten the rest.
import { use } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { LineChart } from 'echarts/charts'
import { TooltipComponent, GridComponent, LegendComponent } from 'echarts/components'
import type { EChartsOption } from 'echarts'

use([CanvasRenderer, LineChart, TooltipComponent, GridComponent, LegendComponent])

interface Point { date: string; cost_usd: number; tokens: number }
interface Line { key: string; label: string; sublabel?: string | null; series: Point[] }

const props = defineProps<{
    total: Point[]
    lines: Line[]
    /** Add the spend outside `lines`. Only where rows don't overlap: a person in
     *  two groups counts in both, so there the remainder would be wrong. */
    showOther: boolean
    metric: 'cost' | 'tokens'
}>()

const { t } = useI18n()
const colorMode = useColorMode()

const LIGHT = ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#6a4ce2', '#ec4647']
const DARK = ['#338ced', '#e76624', '#00a888', '#d28e05', '#e24d8b', '#0aac23', '#9887ef', '#eb6263']

const compact = (n: number) => Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 }).format(n || 0)

// ECharts identifies a series by its name, and names repeat in a large
// organization, so repeated ones carry the email, then a number.
const uniqueNames = (lines: Line[], reserved: string[]) => {
    const count = new Map<string, number>()
    lines.forEach(l => count.set(l.label, (count.get(l.label) || 0) + 1))
    const used = new Set(reserved)
    return lines.map((l) => {
        const base = (count.get(l.label) || 0) > 1 && l.sublabel ? `${l.label} (${l.sublabel})` : l.label
        let name = base
        for (let i = 2; used.has(name); i++) name = `${base} (${i})`
        used.add(name)
        return name
    })
}

const option = computed((): EChartsOption => {
    const dark = colorMode.value === 'dark'
    const colors = dark ? DARK : LIGHT
    const muted = dark ? '#9ca3af' : '#667085'
    const isCost = props.metric === 'cost'
    const value = (p?: Point) => Number((isCost ? p?.cost_usd : p?.tokens) || 0)
    const format = (v: number) => isCost ? `$${Number(v).toFixed(2)}` : compact(Number(v))
    const totalName = t('monitoring.cost.legendTotal')
    const otherName = t('monitoring.cost.legendOther')
    const names = uniqueNames(props.lines, [totalName, otherName])
    const base = { type: 'line' as const, showSymbol: props.total.length === 1, symbolSize: 8 }

    const series: any[] = props.lines.map((line, i) => ({
        ...base,
        name: names[i],
        data: line.series.map(value),
        lineStyle: { width: 2 },
        color: colors[i % colors.length],
    }))
    if (props.showOther) {
        series.push({
            ...base,
            name: otherName,
            data: props.total.map((p, i) =>
                Math.max(0, value(p) - props.lines.reduce((sum, l) => sum + value(l.series[i]), 0))),
            lineStyle: { width: 2, type: 'dotted' },
            color: muted,
        })
    }
    series.push({
        ...base,
        name: totalName,
        data: props.total.map(value),
        lineStyle: { width: 2, type: 'dashed' },
        color: muted,
    })

    return {
        backgroundColor: 'transparent',
        tooltip: {
            trigger: 'axis',
            order: 'valueDesc',
            confine: true,
            backgroundColor: dark ? '#111827' : '#ffffff',
            borderColor: dark ? '#374151' : '#e5e7eb',
            textStyle: { color: dark ? '#f9fafb' : '#111827', fontSize: 12 },
            valueFormatter: (v: any) => format(v),
        },
        legend: {
            type: 'scroll',
            bottom: 0,
            textStyle: { color: muted, fontSize: 12, width: 180, overflow: 'truncate' },
            // The dark theme draws switched-off entries brighter than the rest.
            inactiveColor: dark ? '#4b5563' : '#cbd5e1',
            inactiveBorderColor: dark ? '#4b5563' : '#cbd5e1',
            selected: { [otherName]: false, [totalName]: false },
        },
        grid: { left: 8, right: 40, bottom: 40, top: 12, containLabel: true },
        xAxis: {
            type: 'category',
            boundaryGap: props.total.length === 1,
            data: props.total.map(p => p.date),
            axisLabel: { color: muted, fontSize: 11 },
            axisLine: { lineStyle: { color: dark ? '#374151' : '#e5e7eb' } },
            axisTick: { show: false },
        },
        yAxis: {
            type: 'value',
            min: 0,
            axisLine: { show: false },
            axisTick: { show: false },
            splitLine: { lineStyle: { color: dark ? '#1f2937' : '#f3f4f6' } },
            axisLabel: { color: muted, fontSize: 11, formatter: (v: number) => format(v) },
        },
        series,
    }
})
</script>

<style scoped>
.chart { width: 100%; height: 100%; }
</style>
