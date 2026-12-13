<template>
    <div ref="root" class="relative flex items-center gap-2 flex-shrink-0">
        <button
            type="button"
            class="inline-flex items-center gap-1.5 h-8 ps-2.5 pe-2 min-w-44 max-w-xs rounded-md text-sm text-gray-700 dark:text-gray-300 bg-white dark:bg-gray-800 ring-1 ring-inset hover:bg-gray-50 dark:hover:bg-gray-700"
            :class="open ? 'ring-2 ring-blue-500' : 'ring-gray-300 dark:ring-gray-700'"
            data-testid="diagnosis-range"
            @click="toggle"
        >
            <UIcon name="i-heroicons-calendar" class="w-4 h-4 text-ink-muted flex-shrink-0" />
            <span class="truncate flex-grow text-start">{{ buttonLabel }}</span>
            <UIcon name="i-heroicons-chevron-down" class="w-4 h-4 text-ink-muted flex-shrink-0" />
        </button>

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

        <div
            v-if="open"
            class="absolute end-10 top-full mt-1 z-30 flex rounded-lg bg-white dark:bg-gray-900 ring-1 ring-gray-200 dark:ring-gray-700 shadow-lg"
        >
            <!-- Presets -->
            <div class="w-44 p-1.5" :class="editing ? 'border-e border-gray-100 dark:border-gray-800' : ''">
                <button
                    v-for="o in options"
                    :key="o.value"
                    type="button"
                    class="w-full flex items-center justify-between h-8 px-2.5 rounded-md text-sm text-start hover:bg-gray-100 dark:hover:bg-gray-800"
                    :class="isCurrent(o.value) ? 'text-blue-600 dark:text-blue-400 font-medium' : 'text-gray-700 dark:text-gray-300'"
                    @click="pick(o.value)"
                >
                    <span>{{ o.label }}</span>
                    <UIcon v-if="o.value === 'custom'" name="i-heroicons-chevron-right" class="w-3.5 h-3.5 text-ink-muted rtl:rotate-180" />
                    <UIcon v-else-if="isCurrent(o.value)" name="i-heroicons-check" class="w-4 h-4" />
                </button>
            </div>

            <!-- Custom from / to -->
            <div v-if="editing" class="w-72 p-3 flex flex-col gap-3">
                <div class="text-xs font-medium text-gray-900 dark:text-white">{{ $t('monitoring.diagnosis.rangeCustom') }}</div>
                <div v-for="side in (['start', 'end'] as const)" :key="side" class="flex flex-col gap-1">
                    <label class="text-2xs uppercase tracking-wider text-ink-muted">
                        {{ side === 'start' ? $t('monitoring.diagnosis.customFrom') : $t('monitoring.diagnosis.customTo') }}
                    </label>
                    <div class="flex gap-1.5">
                        <input
                            v-model="draft[side].day"
                            type="date"
                            :class="field"
                            class="flex-grow"
                            :data-testid="`diagnosis-range-${side}-day`"
                        />
                        <input
                            v-model="draft[side].time"
                            type="time"
                            :class="field"
                            class="w-24"
                            :data-testid="`diagnosis-range-${side}-time`"
                        />
                    </div>
                </div>
                <div v-if="invalid" class="text-2xs text-red-600 dark:text-red-400">{{ $t('monitoring.diagnosis.customInvalid') }}</div>
                <div class="flex justify-end gap-2 pt-1">
                    <UButton size="xs" color="gray" variant="ghost" @click="close">{{ $t('common.cancel') }}</UButton>
                    <UButton size="xs" color="blue" :disabled="invalid" data-testid="diagnosis-range-apply" @click="apply">
                        {{ $t('monitoring.diagnosis.customApply') }}
                    </UButton>
                </div>
            </div>
        </div>
    </div>
</template>

<script setup lang="ts">
import { localDay, rangeForPreset, type RangePreset, type TimeRange } from '~/composables/useDiagnosisQuery'

const props = defineProps<{ range: TimeRange; loading?: boolean }>()
const emit = defineEmits<{ (e: 'change', r: TimeRange): void; (e: 'refresh'): void }>()
const { t, locale } = useI18n()

const field = 'h-8 px-2 rounded-md text-sm bg-white dark:bg-gray-800 text-gray-900 dark:text-white ring-1 ring-inset ring-gray-300 dark:ring-gray-700 focus:outline-none focus:ring-2 focus:ring-blue-500'

const options = computed<{ value: RangePreset; label: string }[]>(() => [
    { value: '15m', label: t('monitoring.diagnosis.range15m') },
    { value: '1h', label: t('monitoring.diagnosis.range1h') },
    { value: '4h', label: t('monitoring.diagnosis.range4h') },
    { value: '24h', label: t('monitoring.diagnosis.range24h') },
    { value: '7d', label: t('monitoring.diagnosis.range7d') },
    { value: '30d', label: t('monitoring.diagnosis.range30d') },
    { value: '90d', label: t('monitoring.diagnosis.range90d') },
    { value: 'all', label: t('monitoring.diagnosis.rangeAll') },
    { value: 'custom', label: t('monitoring.diagnosis.rangeCustom') },
])

// "Dec 13, 09:30 – 11:45" on one day, "Dec 12, 09:30 – Dec 13, 11:45" across days.
const buttonLabel = computed(() => {
    const r = props.range
    if (r.preset !== 'custom') return options.value.find(o => o.value === r.preset)?.label ?? t('monitoring.diagnosis.range30d')
    const day = new Intl.DateTimeFormat(locale.value, { month: 'short', day: 'numeric' })
    const time = new Intl.DateTimeFormat(locale.value, { hour: '2-digit', minute: '2-digit' })
    const sameDay = localDay(r.start) === localDay(r.end)
    return sameDay
        ? `${day.format(r.start)}, ${time.format(r.start)} – ${time.format(r.end)}`
        : `${day.format(r.start)}, ${time.format(r.start)} – ${day.format(r.end)}, ${time.format(r.end)}`
})

const open = ref(false)
const editing = ref(false)
const root = ref<HTMLElement | null>(null)

const pad = (n: number) => String(n).padStart(2, '0')
const hm = (d: Date) => `${pad(d.getHours())}:${pad(d.getMinutes())}`
const draft = reactive({ start: { day: '', time: '' }, end: { day: '', time: '' } })
const seedDraft = () => {
    // "All time" has no start worth editing (the epoch): seed the last 30 days.
    const seed = props.range.preset === 'all' ? rangeForPreset('30d') : props.range
    draft.start = { day: localDay(seed.start), time: hm(seed.start) }
    draft.end = { day: localDay(seed.end), time: hm(seed.end) }
}
const parse = (s: { day: string; time: string }) => (s.day ? new Date(`${s.day}T${s.time || '00:00'}:00`) : null)
const invalid = computed(() => {
    const a = parse(draft.start), b = parse(draft.end)
    return !a || !b || isNaN(a.getTime()) || isNaN(b.getTime()) || b <= a
})

const isCurrent = (v: RangePreset) => (editing.value ? v === 'custom' : props.range.preset === v)

const pick = (v: RangePreset) => {
    if (v === 'custom') {
        seedDraft()
        editing.value = true
        return
    }
    emit('change', rangeForPreset(v))
    close()
}

const apply = () => {
    if (invalid.value) return
    const start = parse(draft.start)!
    // A whole minute picked as the end includes that minute.
    const end = new Date(parse(draft.end)!.getTime() + 59_999)
    emit('change', { preset: 'custom', start, end })
    close()
}

const toggle = () => {
    if (open.value) return close()
    open.value = true
    editing.value = props.range.preset === 'custom'
    if (editing.value) seedDraft()
}
const close = () => { open.value = false; editing.value = false }

const onDocClick = (e: MouseEvent) => {
    if (open.value && root.value && !root.value.contains(e.target as Node)) close()
}
const onKey = (e: KeyboardEvent) => { if (open.value && e.key === 'Escape') close() }
onMounted(() => { document.addEventListener('mousedown', onDocClick); document.addEventListener('keydown', onKey) })
onBeforeUnmount(() => { document.removeEventListener('mousedown', onDocClick); document.removeEventListener('keydown', onKey) })
</script>
