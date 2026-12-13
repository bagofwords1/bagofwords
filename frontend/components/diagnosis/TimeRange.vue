<template>
    <div class="flex items-center gap-2 flex-shrink-0">
        <USelectMenu
            :model-value="selected"
            :options="options"
            size="sm"
            class="w-44 whitespace-nowrap"
            @update:model-value="onPreset"
        >
            <template #label>
                <span class="flex items-center gap-1.5">
                    <UIcon name="i-heroicons-calendar" class="w-4 h-4 text-ink-muted" />
                    <span>{{ selected.label }}</span>
                </span>
            </template>
        </USelectMenu>
        <template v-if="range.preset === 'custom'">
            <input
                type="datetime-local"
                :value="localMinute(range.start)"
                :max="localMinute(range.end)"
                class="text-xs border border-gray-300 dark:border-gray-700 rounded-md px-2 py-1.5 bg-white dark:bg-gray-800 text-gray-700 dark:text-gray-300"
                @change="onCustom('start', ($event.target as HTMLInputElement).value)"
            />
            <span class="text-xs text-ink-muted">–</span>
            <input
                type="datetime-local"
                :value="localMinute(range.end)"
                :min="localMinute(range.start)"
                class="text-xs border border-gray-300 dark:border-gray-700 rounded-md px-2 py-1.5 bg-white dark:bg-gray-800 text-gray-700 dark:text-gray-300"
                @change="onCustom('end', ($event.target as HTMLInputElement).value)"
            />
        </template>
        <UTooltip :text="$t('monitoring.diagnosis.refresh')">
            <button
                type="button"
                class="inline-flex items-center justify-center h-8 w-8 rounded-md text-gray-700 dark:text-gray-300 bg-white dark:bg-gray-800 ring-1 ring-inset ring-gray-300 dark:ring-gray-700 hover:bg-gray-50 dark:hover:bg-gray-700 disabled:opacity-60"
                :aria-label="$t('monitoring.diagnosis.refresh')"
                :disabled="loading"
                data-testid="diagnosis-refresh"
                @click="emit('refresh')"
            >
                <UIcon name="i-heroicons-arrow-path" class="w-4 h-4" :class="loading ? 'animate-spin' : ''" />
            </button>
        </UTooltip>
    </div>
</template>

<script setup lang="ts">
import { localMinute, rangeForPreset, type RangePreset, type TimeRange } from '~/composables/useDiagnosisQuery'

const props = defineProps<{ range: TimeRange; loading?: boolean }>()
const emit = defineEmits<{ (e: 'change', r: TimeRange): void; (e: 'refresh'): void }>()
const { t } = useI18n()

const options = computed(() => [
    { value: 'all', label: t('monitoring.diagnosis.rangeAll') },
    { value: '15m', label: t('monitoring.diagnosis.range15m') },
    { value: '1h', label: t('monitoring.diagnosis.range1h') },
    { value: '4h', label: t('monitoring.diagnosis.range4h') },
    { value: '24h', label: t('monitoring.diagnosis.range24h') },
    { value: '7d', label: t('monitoring.diagnosis.range7d') },
    { value: '30d', label: t('monitoring.diagnosis.range30d') },
    { value: '90d', label: t('monitoring.diagnosis.range90d') },
    { value: 'custom', label: t('monitoring.diagnosis.rangeCustom') },
])
const selected = computed(() => options.value.find(o => o.value === props.range.preset) || options.value.find(o => o.value === '30d')!)

const onPreset = (opt: { value: RangePreset }) => {
    if (opt.value === 'custom') {
        // Seed the inputs from the current bounds; "all time" has none worth
        // editing (its start is the epoch), so start from the last 30 days.
        const seed = props.range.preset === 'all' ? rangeForPreset('30d') : props.range
        emit('change', { preset: 'custom', start: seed.start, end: seed.end })
        return
    }
    emit('change', rangeForPreset(opt.value))
}

// Values are local "YYYY-MM-DDTHH:MM", which Date reads as local time.
const onCustom = (which: 'start' | 'end', value: string) => {
    if (!value) return
    const picked = new Date(value)
    if (isNaN(picked.getTime())) return
    const start = which === 'start' ? picked : props.range.start
    const end = which === 'end' ? picked : props.range.end
    if (end <= start) return
    emit('change', { preset: 'custom', start, end })
}
</script>
