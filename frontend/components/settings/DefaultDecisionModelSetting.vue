<template>
    <div class="flex items-start justify-between gap-4" :class="child ? 'ps-6' : ''" data-testid="ai-setting-default_decision_model_id">
        <div class="min-w-0">
            <div class="text-sm font-medium text-ink">{{ label }}</div>
            <p class="mt-1 text-sm text-ink-2 leading-relaxed">{{ description }}</p>
            <span
                v-if="loadFailed"
                data-testid="default-decision-model-load-error"
                class="mt-1 text-xs text-red-600 dark:text-red-400 flex items-center gap-2"
            >
                {{ $t('settings.aiSettingsPage.defaultDecisionModel.loadFailed') }}
                <button type="button" class="underline" @click.prevent="load">
                    {{ $t('settings.aiSettingsPage.defaultDecisionModel.retry') }}
                </button>
            </span>
        </div>
        <USelect
            class="w-56 shrink-0"
            :model-value="current"
            :options="options"
            :disabled="disabled || saving"
            data-testid="default-decision-model-select"
            @update:model-value="save"
        />
    </div>
</template>

<script setup lang="ts">
// The org's default decision model (`default_decision_model_id`): what LLM
// functions in code, the tool judge and the Auto router use unless they name
// their own. The server checks it is an enabled decision model of the org.
import { ref, computed, onMounted } from 'vue'

const props = defineProps<{ feature: any, label: string, description: string, child?: boolean, disabled?: boolean }>()
const emit = defineEmits<{ (e: 'updated', feature: any): void }>()
const { t } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()

const models = ref<{ id: string, name: string }[]>([])
const loaded = ref(false)
const loadFailed = ref(false)
const saving = ref(false)

async function load() {
    const { data, error } = await useMyFetch('/llm/models', { method: 'GET', query: { kind: 'decision' } })
    if (error.value || !Array.isArray(data.value)) {
        loadFailed.value = true
        return
    }
    models.value = (data.value as any[]).filter(m => m?.is_enabled !== false)
    loadFailed.value = false
    loaded.value = true
}
onMounted(load)

// Anything but a model id means no default was chosen.
const current = computed(() => (typeof props.feature?.value === 'string' ? props.feature.value : ''))
const options = computed(() => {
    const out = [
        { value: '', label: t('settings.aiSettingsPage.defaultDecisionModel.none') },
        ...models.value.map(m => ({ value: m.id, label: m.name })),
    ]
    const stored = current.value
    if (stored && !models.value.some(m => m.id === stored)) {
        out.push({ value: stored, label: loaded.value
            ? t('settings.aiSettingsPage.defaultDecisionModel.unavailable')
            : t('settings.aiSettingsPage.defaultDecisionModel.notLoaded') })
    }
    return out
})

async function save(v: string) {
    saving.value = true
    try {
        const response = await useMyFetch('/api/organization/settings', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ config: { default_decision_model_id: { value: v || null } } }),
        })
        if (response.status.value !== 'success') {
            toast.add({ title: getErrorMessage(response.error?.value, t('settings.aiSettingsPage.updateError')), color: 'red' })
            return
        }
        const updated = (response.data?.value as any)?.config?.default_decision_model_id
        if (updated) emit('updated', updated)
    } catch (e: any) {
        toast.add({ title: getErrorMessage(e, t('settings.aiSettingsPage.updateError')), color: 'red' })
    } finally {
        saving.value = false
    }
}
</script>
