<template>
    <div class="space-y-2" data-testid="litellm-models-panel">
        <div class="flex items-center gap-2">
            <UButton
                type="button"
                size="xs"
                color="gray"
                variant="soft"
                icon="i-heroicons-arrow-path"
                :loading="loading"
                :disabled="loading || !canLoad"
                :data-testid="providerId ? 'litellm-refresh-models' : 'litellm-load-models'"
                @click="load"
            >
                {{ providerId ? $t('settings.llms.litellm.refreshModels') : $t('settings.llms.litellm.loadModels') }}
            </UButton>
            <span v-if="loading" class="text-xs text-gray-500 dark:text-gray-400">{{ $t('settings.llms.litellm.loading') }}</span>
        </div>

        <p v-if="error" class="text-xs text-red-600 dark:text-red-400" data-testid="litellm-error">{{ error }}</p>

        <template v-else-if="loaded">
            <p v-if="source === 'models'" class="text-xs text-amber-600 dark:text-amber-400" data-testid="litellm-ids-only">
                {{ $t('settings.llms.litellm.idsOnly') }}
            </p>
            <p v-if="!rows.length" class="text-xs text-gray-500 dark:text-gray-400 italic" data-testid="litellm-empty">
                {{ $t('settings.llms.litellm.empty') }}
            </p>
            <template v-else>
                <div class="flex items-center gap-2">
                    <span class="text-xs text-gray-600 dark:text-gray-300" data-testid="litellm-found">
                        {{ $t('settings.llms.litellm.found', { count: rows.length }) }}
                    </span>
                    <input
                        v-model="search"
                        type="text"
                        :placeholder="$t('settings.llms.litellm.search')"
                        data-testid="litellm-search"
                        class="ms-auto w-44 text-xs border border-gray-300 dark:border-gray-600 rounded px-2 py-1 focus:outline-none focus:border-blue-500"
                    />
                </div>
                <div class="flex items-center gap-3">
                    <label v-if="selectable.length" class="flex items-center gap-2 text-xs text-gray-700 dark:text-gray-300 cursor-pointer">
                        <UCheckbox :model-value="allSelected" data-testid="litellm-select-all" @update:model-value="toggleAll" />
                        {{ $t('settings.llms.litellm.selectAll', { count: selectable.length }) }}
                    </label>
                    <button
                        v-if="removable.length"
                        type="button"
                        class="ms-auto text-xs text-red-600 dark:text-red-400 hover:underline"
                        data-testid="litellm-remove-all-missing"
                        @click="removeAllMissing"
                    >
                        {{ $t('settings.llms.litellm.removeAllMissing', { count: removable.length }) }}
                    </button>
                </div>
                <div class="max-h-72 overflow-y-auto space-y-1.5 pe-1">
                    <div
                        v-for="row in filtered"
                        :key="row.model_id"
                        :data-testid="`litellm-model-row-${row.model_id}`"
                        class="flex items-start gap-2 p-2 border border-gray-200 dark:border-gray-700 rounded-lg"
                        :class="{ 'opacity-60': removed.has(row.model_id) }"
                    >
                        <UCheckbox
                            v-if="row.status !== 'missing'"
                            class="mt-0.5"
                            :model-value="row.status === 'added' || ticked.has(row.model_id)"
                            :disabled="row.status === 'added'"
                            @update:model-value="(value: boolean) => toggle(row.model_id, value)"
                        />
                        <span v-else class="w-4 shrink-0" />
                        <div class="flex-1 min-w-0">
                            <div class="flex items-center gap-1.5 flex-wrap">
                                <span class="text-sm font-medium text-gray-900 dark:text-white break-all">{{ row.model_id }}</span>
                                <UBadge v-if="row.status === 'new' && providerId" color="blue" variant="subtle" size="xs">
                                    {{ $t('settings.llms.litellm.badgeNew') }}
                                </UBadge>
                                <UBadge v-if="row.status === 'missing'" color="amber" variant="subtle" size="xs">
                                    {{ $t('settings.llms.litellm.notOnProxy') }}
                                </UBadge>
                            </div>
                            <div v-if="origin(row)" class="text-xs text-gray-500 dark:text-gray-400 break-all">{{ origin(row) }}</div>
                            <div class="text-xs text-gray-500 dark:text-gray-400">{{ facts(row) }}</div>
                            <p v-if="row.status === 'missing' && row.is_default" class="text-xs text-amber-600 dark:text-amber-400 mt-0.5">
                                {{ $t('settings.llms.litellm.defaultKept') }}
                            </p>
                        </div>
                        <button
                            v-if="row.status === 'missing' && !row.is_default"
                            type="button"
                            class="text-xs text-red-600 dark:text-red-400 hover:underline shrink-0"
                            :data-testid="`litellm-remove-${row.model_id}`"
                            @click="toggleRemove(row.model_id)"
                        >
                            {{ removed.has(row.model_id) ? $t('settings.llms.litellm.keep') : $t('settings.llms.litellm.remove') }}
                        </button>
                    </div>
                </div>
            </template>
        </template>
    </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'

type DiscoveredRow = {
    model_id: string
    providers: string[]
    underlying_model: string | null
    context_window_tokens: number | null
    max_output_tokens: number | null
    input_cost_per_million_tokens_usd: number | null
    output_cost_per_million_tokens_usd: number | null
    supports_vision: boolean | null
    reasoning: { supported?: boolean } | null
    status: 'new' | 'available' | 'added' | 'missing'
    llm_model_id: string | null
    is_enabled: boolean | null
    is_default: boolean
}

const props = defineProps<{
    // A saved provider: its stored key is used and each row says where it stands.
    providerId?: string
    credentials: Record<string, any>
    providerName?: string
    // Lets the parent fold unsaved form state into `credentials` first.
    beforeLoad?: () => void
}>()

const emit = defineEmits<{
    'update:selection': [selection: { add: string[]; remove: string[] }]
    loaded: [result: { source: string; count: number }]
    // The list is gone (a failed load, another provider): nothing to sync.
    unloaded: []
}>()

const { t } = useI18n()
const { getErrorMessage } = useErrorMessage()

const rows = ref<DiscoveredRow[]>([])
const source = ref('')
const defaultContextTokens = ref(0)
const loading = ref(false)
const loaded = ref(false)
const error = ref('')
const search = ref('')
const ticked = ref(new Set<string>())
const removed = ref(new Set<string>())

const canLoad = computed(() => !!props.providerId || !!props.credentials?.base_url)

const filtered = computed(() => {
    const needle = search.value.trim().toLowerCase()
    if (!needle) return rows.value
    return rows.value.filter(row =>
        [row.model_id, row.underlying_model || '', ...(row.providers || [])].some(text => text.toLowerCase().includes(needle)),
    )
})
const selectable = computed(() => filtered.value.filter(row => row.status === 'new' || row.status === 'available'))
const removable = computed(() => rows.value.filter(row => row.status === 'missing' && !row.is_default))
const allSelected = computed(() => selectable.value.length > 0 && selectable.value.every(row => ticked.value.has(row.model_id)))

function publish() {
    emit('update:selection', { add: [...ticked.value], remove: [...removed.value] })
}

function toggle(modelId: string, value: boolean) {
    const next = new Set(ticked.value)
    if (value) next.add(modelId)
    else next.delete(modelId)
    ticked.value = next
    publish()
}

function toggleAll(value: boolean) {
    const next = new Set(ticked.value)
    selectable.value.forEach(row => (value ? next.add(row.model_id) : next.delete(row.model_id)))
    ticked.value = next
    publish()
}

function toggleRemove(modelId: string) {
    const next = new Set(removed.value)
    if (next.has(modelId)) next.delete(modelId)
    else next.add(modelId)
    removed.value = next
    publish()
}

function removeAllMissing() {
    removed.value = new Set(removable.value.map(row => row.model_id))
    publish()
}

function compactTokens(tokens: number): string {
    const trim = (value: number) => String(Number(value.toFixed(1)))
    if (tokens >= 1_000_000) return `${trim(tokens / 1_000_000)}M`
    if (tokens >= 1_000) return `${trim(tokens / 1_000)}k`
    return String(tokens)
}

const priceFormat = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 3 })

function origin(row: DiscoveredRow): string {
    return [(row.providers || []).join(', '), row.underlying_model].filter(Boolean).join(' · ')
}

function facts(row: DiscoveredRow): string {
    const context = row.context_window_tokens
        ? t('settings.llms.litellm.context', { tokens: compactTokens(row.context_window_tokens) })
        : t('settings.llms.litellm.defaultContext', { tokens: compactTokens(defaultContextTokens.value) })
    const input = row.input_cost_per_million_tokens_usd
    const output = row.output_cost_per_million_tokens_usd
    const price = input == null && output == null
        ? t('settings.llms.litellm.noPrice')
        : t('settings.llms.litellm.pricePerMillion', {
            input: input == null ? '—' : priceFormat.format(input),
            output: output == null ? '—' : priceFormat.format(output),
        })
    return [
        context,
        price,
        row.supports_vision ? t('settings.llms.litellm.vision') : '',
        row.reasoning?.supported ? t('settings.llms.litellm.effort') : '',
    ].filter(Boolean).join(' · ')
}

function reset() {
    rows.value = []
    source.value = ''
    loaded.value = false
    error.value = ''
    search.value = ''
    ticked.value = new Set()
    removed.value = new Set()
    emit('unloaded')
}

async function load() {
    props.beforeLoad?.()
    loading.value = true
    error.value = ''
    const body: Record<string, any> = { name: props.providerName || null, credentials: props.credentials || {} }
    if (props.providerId) body.provider_id = props.providerId
    const response = await useMyFetch('/api/llm/litellm/discover', { method: 'POST', body })
    loading.value = false
    if (response.status.value !== 'success') {
        const failure = (response.error as any)?.value || response.error
        reset()
        error.value = getErrorMessage(failure, t('errors.generic'))
        publish()
        return
    }
    const data = (response.data.value || {}) as { source?: string; models?: DiscoveredRow[]; default_context_window_tokens?: number }
    rows.value = data.models || []
    source.value = data.source || ''
    defaultContextTokens.value = data.default_context_window_tokens || 0
    // A new provider starts with everything ticked; a refresh adds only what the admin ticks.
    ticked.value = new Set(props.providerId ? [] : rows.value.map(row => row.model_id))
    removed.value = new Set()
    loaded.value = true
    emit('loaded', { source: source.value, count: rows.value.length })
    publish()
}

watch(() => props.providerId, () => {
    reset()
    publish()
})

defineExpose({ load })
</script>
