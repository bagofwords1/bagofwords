<template>
    <!-- Harness for this conversation. Rendered only when there is something
         to pick: an organization with no harnesses sees nothing here. -->
    <UPopover v-if="options.length" :popper="popper">
        <UTooltip :text="tooltip" :popper="{ strategy: 'fixed', placement: 'top' }">
            <button
                type="button"
                data-testid="harness-picker-button"
                class="text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white hover:bg-gray-50 dark:hover:bg-gray-800/50 rounded-md px-2 py-1 text-xs flex items-center max-w-[180px]"
            >
                <Icon name="heroicons-adjustments-horizontal" class="w-4 h-4 flex-shrink-0" />
                <span v-if="!compact" class="ms-1 truncate">{{ label }}</span>
            </button>
        </UTooltip>
        <template #panel="{ close }">
            <div class="w-64 p-1" data-testid="harness-picker-panel">
                <div class="px-2 pt-1.5 pb-1 text-2xs font-medium uppercase tracking-wide text-ink-muted">
                    {{ $t('harnesses.picker.title') }}
                </div>
                <button
                    type="button"
                    data-testid="harness-option-auto"
                    class="w-full flex items-start gap-2 px-2 py-1.5 rounded-md text-start hover:bg-surface-subtle"
                    @click="choose('', close)"
                >
                    <Icon name="heroicons-check" class="w-4 h-4 mt-0.5 flex-shrink-0 text-ink" :class="{ invisible: !!modelValue }" />
                    <span class="min-w-0">
                        <span class="block text-xs font-medium text-ink">{{ $t('harnesses.picker.automatic') }}</span>
                        <span class="block text-2xs text-ink-muted truncate">{{ automaticHint }}</span>
                    </span>
                </button>
                <button
                    v-for="option in options"
                    :key="option.id"
                    type="button"
                    :data-testid="`harness-option-${option.id}`"
                    class="w-full flex items-start gap-2 px-2 py-1.5 rounded-md text-start hover:bg-surface-subtle"
                    @click="choose(option.id, close)"
                >
                    <Icon name="heroicons-check" class="w-4 h-4 mt-0.5 flex-shrink-0 text-ink" :class="{ invisible: modelValue !== option.id }" />
                    <span class="min-w-0">
                        <span class="block text-xs font-medium text-ink truncate">{{ option.name }}</span>
                        <span v-if="option.description" class="block text-2xs text-ink-muted truncate">{{ option.description }}</span>
                    </span>
                </button>
            </div>
        </template>
    </UPopover>
</template>

<script setup lang="ts">
// `modelValue` is the conversation's explicit pick ('' = Automatic: the
// harness of the selected agents, else the organization's default, else the
// organization's own settings). The list is what this person may run with
// for the selected agents; the server checks the pick again on save and on
// every run, so this component never decides access.
interface HarnessOption { id: string; name: string; description?: string | null; scope: string; is_default: boolean }

const props = defineProps<{
    modelValue: string
    dataSourceIds: string[]
    compact?: boolean
    popper?: Record<string, any>
}>()
const emit = defineEmits<{ (e: 'update:modelValue', value: string): void; (e: 'pick', value: string): void }>()

const { t } = useI18n()
const options = ref<HarnessOption[]>([])
const automatic = ref<HarnessOption | null>(null)

const selected = computed(() => options.value.find(o => o.id === props.modelValue) || null)
const label = computed(() => selected.value?.name || automatic.value?.name || t('harnesses.picker.standard'))
const automaticHint = computed(() =>
    automatic.value ? t('harnesses.picker.automaticUses', { name: automatic.value.name }) : t('harnesses.picker.automaticNone'))
const tooltip = computed(() => t('harnesses.picker.tooltip', { name: label.value }))

let seq = 0
async function load() {
    const mine = ++seq
    const query = (props.dataSourceIds || []).map(id => `data_source_ids=${encodeURIComponent(id)}`).join('&')
    try {
        const { data, error } = await useMyFetch(`/harnesses/available${query ? '?' + query : ''}`, { method: 'GET' })
        if (mine !== seq || error.value) return
        const payload = (data.value || {}) as { items?: HarnessOption[]; automatic?: HarnessOption | null }
        options.value = payload.items || []
        automatic.value = payload.automatic || null
        // A pick that no longer fits the selected agents falls back to Automatic.
        if (props.modelValue && !options.value.some(o => o.id === props.modelValue)) {
            emit('update:modelValue', '')
            emit('pick', '')
        }
    } catch {
        // No harness list: the chip stays hidden and runs use the automatic one.
    }
}

function choose(id: string, close: () => void) {
    close()
    if (id === props.modelValue) return
    emit('update:modelValue', id)
    emit('pick', id)
}

watch(() => (props.dataSourceIds || []).slice().sort().join(','), load)
onMounted(load)
defineExpose({ reload: load })
</script>
