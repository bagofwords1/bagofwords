<template>
    <div class="bg-white dark:bg-gray-900 rounded-2xl border border-gray-100 dark:border-gray-800 shadow-sm overflow-hidden">
        <div class="p-6 border-b border-gray-50 dark:border-gray-800" :class="headerClass">
            <slot name="header">
                <h3 class="text-lg font-semibold text-gray-900 dark:text-white">{{ title }}</h3>
                <p class="text-sm text-gray-500 dark:text-gray-400 mt-1">{{ subtitle }}</p>
            </slot>
        </div>
        <div class="p-6">
            <div class="h-80">
                <div v-if="isLoading" class="flex items-center justify-center h-full">
                    <div class="flex items-center space-x-2">
                        <div class="animate-spin rounded-full h-6 w-6 border-b-2 border-blue-600"></div>
                        <span class="text-gray-600 dark:text-gray-400">{{ loadingText }}</span>
                    </div>
                </div>
                <VChart
                    v-else-if="option"
                    :theme="colorMode.value === 'dark' ? 'dark' : undefined"
                    class="chart"
                    :option="option"
                    autoresize
                />
                <slot v-else name="empty">
                    <div v-if="emptyText" class="flex items-center justify-center h-full text-gray-500 dark:text-gray-400">
                        {{ emptyText }}
                    </div>
                </slot>
            </div>
        </div>
    </div>
</template>

<script setup lang="ts">
// The card every chart on the monitoring overview sits in: title and subtitle
// (or a `header` slot for more), then a fixed-height body that shows a spinner
// while loading, the chart when there is an option, and otherwise the empty
// text (or an `empty` slot). Each chart component keeps its own ECharts setup
// and option; this holds only the frame they repeated.
import type { EChartsOption } from 'echarts'

withDefaults(defineProps<{
    title?: string
    subtitle?: string
    headerClass?: string
    isLoading: boolean
    option: EChartsOption | null
    loadingText?: string
    emptyText?: string
}>(), {
    title: '',
    subtitle: '',
    headerClass: '',
    loadingText: 'Loading chart...',
    emptyText: '',
})

const colorMode = useColorMode()
</script>

<style scoped>
.chart {
    width: 100%;
    height: 100%;
}
</style>
