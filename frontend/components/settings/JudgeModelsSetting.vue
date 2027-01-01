<template>
    <!-- The judge's two models. Automatic follows the organization's defaults,
         and says which model that is today. -->
    <div class="space-y-6 ps-4 border-s-2 border-line" data-testid="ai-setting-judge_models">
        <div v-for="row in rows" :key="row.key" class="flex flex-col sm:flex-row sm:items-start justify-between gap-x-4 gap-y-2">
            <div class="min-w-0">
                <div class="text-sm font-medium text-ink">{{ row.label }}</div>
                <p class="mt-1 text-sm text-ink-muted leading-relaxed">{{ row.description }}</p>
            </div>
            <USelect
                class="w-full sm:w-72 sm:max-w-[50%] shrink-0"
                :model-value="row.value"
                :options="row.options"
                :disabled="row.locked || !!saving"
                :aria-label="row.label"
                :data-testid="`select-${row.key}`"
                @update:model-value="(v: string) => save(row.key, v)"
            />
        </div>
        <span v-if="loadFailed" class="text-xs text-red-600 dark:text-red-400 flex items-center gap-2" data-testid="judge-models-load-error">
            {{ $t('settings.judge.modelsLoadFailed') }}
            <button type="button" class="underline" @click="load">{{ $t('settings.aiSettingsPage.defaultDecisionModel.retry') }}</button>
        </span>
    </div>
</template>

<script setup lang="ts">
type Key = 'judge_first_model_id' | 'judge_second_model_id'
interface JudgeModel { id: string; name: string; provider: string | null; kind: 'chat' | 'decision' }
interface JudgeModels { automatic_first: JudgeModel | null; automatic_second: JudgeModel | null; first: JudgeModel[]; second: JudgeModel[] }

const props = defineProps<{
    /** The two settings, by key. */
    features: Record<Key, any>
    labelOf: (key: string, fallback?: string) => string
    descriptionOf: (key: string, fallback?: string) => string
}>()
const emit = defineEmits<{ (e: 'updated', key: string, feature: any): void }>()
const { t } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()

const models = ref<JudgeModels | null>(null)
const loadFailed = ref(false)
const saving = ref('')

async function load() {
    const { data, error } = await useMyFetch<JudgeModels>('/judge/models', { method: 'GET' })
    loadFailed.value = !!error.value
    if (!error.value) models.value = data.value as JudgeModels
}
onMounted(load)

const nameOf = (m: JudgeModel) => [
    m.name, m.provider, m.kind === 'decision' ? t('settings.judge.decisionModel') : null,
].filter(Boolean).join(' · ')

const rows = computed(() => (['first', 'second'] as const).map((which) => {
    const key = `judge_${which}_model_id` as Key
    const feature = props.features[key]
    const value = typeof feature?.value === 'string' ? feature.value : ''
    const list = models.value?.[which] || []
    const automatic = models.value?.[`automatic_${which}`]
    const options = [
        {
            value: '',
            label: !models.value ? t('settings.judge.automatic')
                : automatic ? t('settings.judge.automaticNow', { model: automatic.name })
                    : t('settings.judge.automaticNone'),
        },
        ...list.map(m => ({ value: m.id, label: nameOf(m) })),
    ]
    if (value && !list.some(m => m.id === value)) {
        options.push({ value, label: t(models.value ? 'settings.aiSettingsPage.defaultDecisionModel.unavailable' : 'settings.aiSettingsPage.defaultDecisionModel.notLoaded') })
    }
    return {
        key, value, options,
        label: props.labelOf(key, feature?.name),
        description: props.descriptionOf(key, feature?.description),
        locked: !feature?.editable || feature?.state === 'locked',
    }
}))

async function save(key: Key, value: string) {
    saving.value = key
    try {
        const { data, error } = await useMyFetch('/organization/settings', { method: 'PUT', body: { config: { [key]: { value } } } })
        if (error.value) throw error.value
        const updated = (data.value as any)?.config?.[key]
        if (updated) emit('updated', key, updated)
    } catch (e) {
        toast.add({ title: getErrorMessage(e, t('settings.aiSettingsPage.updateError')), color: 'red' })
    } finally {
        saving.value = ''
    }
}
</script>
