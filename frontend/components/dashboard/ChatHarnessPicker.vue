<template>
    <!-- The harness every chat on this app runs with. "" = Automatic. -->
    <div data-testid="chat-harness">
        <div class="text-xs font-medium text-gray-600 dark:text-gray-400 mb-1">{{ $t('dashboardSettings.harnessLabel') }}</div>
        <USelectMenu :model-value="modelValue || AUTOMATIC" :options="options" value-attribute="value" option-attribute="label"
            size="sm" :disabled="disabled" :ui="{ rounded: 'rounded-lg' }" :aria-label="$t('dashboardSettings.harnessLabel')"
            data-testid="chat-harness-select"
            @update:model-value="(v: string) => emit('update:modelValue', v === AUTOMATIC ? '' : v)" />
        <p v-if="showsMissing" class="text-xs text-amber-700 dark:text-amber-400 mt-1" role="status" data-testid="chat-harness-missing">
            {{ $t('dashboardSettings.harnessMissingHint') }}
        </p>
        <p v-else class="text-2xs text-ink-muted mt-1">{{ $t('dashboardSettings.harnessDesc') }}</p>

        <!-- Only offered: nothing is created or chosen until someone clicks. -->
        <div v-if="offersTemplate" class="mt-2 flex items-start justify-between gap-3 rounded-lg border border-line bg-surface-subtle px-3 py-2"
            data-testid="chat-harness-suggestion">
            <div class="min-w-0">
                <div class="text-xs font-medium text-ink">{{ $t('dashboardSettings.harnessSuggestTitle') }}</div>
                <p class="text-2xs text-ink-muted mt-0.5">{{ $t('dashboardSettings.harnessSuggestDesc') }}</p>
            </div>
            <UButton size="xs" color="gray" class="shrink-0" :loading="creating" data-testid="chat-harness-use-template" @click="useTemplate">
                {{ $t('dashboardSettings.harnessSuggestAction') }}
            </UButton>
        </div>
    </div>
</template>

<script setup lang="ts">
import { customerAppHarness } from '~/utils/harnessTemplates'

const props = defineProps<{ modelValue: string; missing: boolean; disabled?: boolean; appName?: string }>()
const emit = defineEmits<{ (e: 'update:modelValue', id: string): void }>()

const { t } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()

// USelectMenu reads '' as nothing picked, so Automatic carries a sentinel.
const AUTOMATIC = '__automatic__'
interface Option { id: string; name: string }
const items = ref<Option[]>([])
const canCreate = ref(false)
const loaded = ref(false)
const creating = ref(false)

// `missing` is about the harness as saved; picking another one settles it.
const savedId = ref(props.modelValue)
const showsMissing = computed(() => props.missing && !!props.modelValue && props.modelValue === savedId.value)

const options = computed(() => {
    const out = [{ value: AUTOMATIC, label: t('dashboardSettings.harnessAutomatic') },
        ...items.value.map(h => ({ value: h.id, label: h.name }))]
    if (loaded.value && props.modelValue && !items.value.some(h => h.id === props.modelValue)) {
        // Deleted, or chosen by someone else and not shared with this person.
        out.push({ value: props.modelValue, label: t(showsMissing.value ? 'dashboardSettings.harnessMissing' : 'dashboardSettings.harnessNotShared') })
    }
    return out
})
const offersTemplate = computed(() => loaded.value && canCreate.value && !props.disabled && (!props.modelValue || showsMissing.value))

async function load() {
    const { data } = await useMyFetch('/harnesses/available', { method: 'GET' })
    const body = (data.value || {}) as any
    // An agent's harness comes with its agent: Automatic already uses it.
    items.value = ((body.items || []) as any[]).filter(h => h.scope !== 'agents').map(h => ({ id: String(h.id), name: h.name }))
    canCreate.value = !!body.can_create
    loaded.value = true
}
onMounted(load)

// Creates the harness with its check and chooses it; the app itself changes
// only when its settings are saved. One made earlier is chosen, not doubled.
async function useTemplate() {
    const name = t('harnesses.templates.customerApp.name')
    const existing = items.value.find(h => h.name === name)
    if (existing) return emit('update:modelValue', existing.id)
    creating.value = true
    try {
        let res = await useMyFetch('/harnesses', { method: 'POST', body: customerAppHarness(t) })
        if (res.error.value && (res.error.value as any).statusCode === 409 && props.appName) {
            // Someone else's has the name.
            res = await useMyFetch('/harnesses', { method: 'POST', body: customerAppHarness(t, `${name} (${props.appName})`.slice(0, 120)) })
        }
        if (res.error.value) throw res.error.value
        const made = res.data.value as any
        items.value.push({ id: String(made.id), name: made.name })
        emit('update:modelValue', String(made.id))
        toast.add({ title: t('dashboardSettings.harnessCreated', { name: made.name }), color: 'green' })
    } catch (e) {
        toast.add({ title: t('harnesses.saveFailed'), description: getErrorMessage(e), color: 'red' })
    } finally {
        creating.value = false
    }
}
</script>
