<template>
    <div class="space-y-1.5" data-testid="litellm-auto-sync-section">
        <label class="flex items-center gap-2 text-sm text-gray-700 dark:text-gray-300">
            <UCheckbox
                :model-value="state.auto_sync"
                :disabled="!canManage || saving"
                data-testid="litellm-auto-sync"
                @update:model-value="(value: boolean) => save({ auto_sync: value })"
            />
            {{ $t('settings.llms.litellm.autoSync.sync') }}
        </label>
        <div class="ms-6 space-y-1.5">
            <label class="flex items-center gap-2 text-sm text-gray-700 dark:text-gray-300" :class="{ 'opacity-60': !state.auto_sync }">
                <UCheckbox
                    :model-value="state.auto_add"
                    :disabled="!canManage || saving || !state.auto_sync"
                    data-testid="litellm-auto-add"
                    @update:model-value="(value: boolean) => save({ auto_add: value })"
                />
                {{ $t('settings.llms.litellm.autoSync.add') }}
            </label>
            <label class="flex items-center gap-2 text-sm text-gray-700 dark:text-gray-300" :class="{ 'opacity-60': !state.auto_sync }">
                <UCheckbox
                    :model-value="state.auto_prune"
                    :disabled="!canManage || saving || !state.auto_sync"
                    data-testid="litellm-auto-prune"
                    @update:model-value="(value: boolean) => save({ auto_prune: value })"
                />
                {{ $t('settings.llms.litellm.autoSync.prune') }}
            </label>
        </div>
        <p v-if="error" class="text-xs text-red-600 dark:text-red-400" data-testid="litellm-auto-sync-error">{{ error }}</p>
        <p v-if="statusLine" class="text-xs" :class="status?.ok === false ? 'text-red-600 dark:text-red-400' : 'text-gray-500 dark:text-gray-400'" data-testid="litellm-sync-status">
            {{ statusLine }}
        </p>
        <p
            v-for="model in defaultMissing"
            :key="model"
            class="flex items-start gap-1 text-xs text-amber-600 dark:text-amber-400"
            data-testid="litellm-default-missing"
        >
            <Icon name="heroicons:exclamation-triangle" class="w-3.5 h-3.5 mt-0.5 shrink-0" />
            {{ $t('settings.llms.litellm.autoSync.defaultMissing', { model }) }}
        </p>
    </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'

type Switches = { auto_sync: boolean; auto_add: boolean; auto_prune: boolean }
type SyncStatus = {
    at?: string
    ok?: boolean
    error_code?: string | null
    proxy_model_count?: number | null
    added?: string[]
    removed?: string[]
    default_missing?: string[]
}

const props = defineProps<{
    provider: { id: string; additional_config?: Record<string, any> | null }
    // Only an org LLM admin changes the switches; a provider manager sees them.
    canManage: boolean
}>()

const emit = defineEmits<{ updated: [provider: any] }>()

const { t, te } = useI18n()
const { getErrorMessage } = useErrorMessage()
const { relativeTime } = useRelativeTime()

function switchesOf(config?: Record<string, any> | null): Switches {
    return {
        auto_sync: !!config?.litellm_auto_sync,
        auto_add: !!config?.litellm_auto_add,
        auto_prune: !!config?.litellm_auto_prune,
    }
}

const state = ref<Switches>(switchesOf(props.provider?.additional_config))
const saving = ref(false)
const error = ref('')

watch(() => [props.provider?.id, props.provider?.additional_config], () => {
    state.value = switchesOf(props.provider?.additional_config)
    error.value = ''
})

const status = computed<SyncStatus | null>(() => props.provider?.additional_config?.litellm_sync_status || null)
const defaultMissing = computed<string[]>(() => status.value?.default_missing || [])

const statusLine = computed(() => {
    const current = status.value
    if (!current) return state.value.auto_sync ? t('settings.llms.litellm.autoSync.neverSynced') : ''
    const when = relativeTime(current.at)
    if (current.ok === false) {
        const reason = String(current.error_code || '').replace('llm.litellm_', '')
        const key = `settings.llms.litellm.autoSync.reasons.${reason}`
        return t('settings.llms.litellm.autoSync.lastFailed', {
            when,
            reason: te(key) ? t(key) : t('settings.llms.litellm.autoSync.reasons.sync_failed'),
        })
    }
    const parts = [t('settings.llms.litellm.autoSync.lastSynced', { when, count: current.proxy_model_count ?? 0 })]
    if (current.added?.length) parts.push(t('settings.llms.litellm.autoSync.added', { count: current.added.length }))
    if (current.removed?.length) parts.push(t('settings.llms.litellm.autoSync.removed', { count: current.removed.length }))
    return parts.join(' · ')
})

async function save(patch: Partial<Switches>) {
    const before = { ...state.value }
    const next = { ...before, ...patch }
    if (!next.auto_sync) {
        next.auto_add = false
        next.auto_prune = false
    }
    state.value = next
    saving.value = true
    error.value = ''
    const response = await useMyFetch(`/api/llm/providers/${props.provider.id}/litellm/auto_sync`, { method: 'PUT', body: next })
    saving.value = false
    if (response.status.value !== 'success') {
        state.value = before
        error.value = getErrorMessage((response.error as any)?.value || response.error, t('errors.generic'))
        return
    }
    emit('updated', response.data.value)
}
</script>
