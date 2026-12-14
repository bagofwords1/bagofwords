<template>
    <div>
    <UModal v-model="isOpen" :ui="{ width: 'sm:max-w-3xl' }">
        <UCard>
            <!-- Header -->
            <template #header>
                <div class="flex items-center justify-between">
                    <div class="flex items-center gap-3">
                        <McpIcon class="w-6 h-6" />
                        <h3 class="text-lg font-semibold text-gray-900 dark:text-white">{{ $t('mcpServerModal.title') }}</h3>
                    </div>
                    <UButton
                        color="gray"
                        variant="ghost"
                        icon="i-heroicons-x-mark-20-solid"
                        @click="isOpen = false"
                    />
                </div>
                <p class="text-sm text-gray-500 dark:text-gray-400 mt-2">
                    {{ $t('mcpServerModal.subtitle') }}
                </p>
            </template>

            <!-- Content -->
            <div v-if="loading" class="py-12 flex items-center justify-center">
                <div class="text-center">
                    <Spinner class="w-8 h-8 mx-auto mb-4 text-ink-muted" />
                    <p class="text-sm text-gray-500 dark:text-gray-400">{{ $t('mcpServerModal.loading') }}</p>
                </div>
            </div>

            <!-- Org turned off personal API keys: OAuth sign-in only -->
            <McpKeysDisabledPanel v-else-if="!personalKeysAllowed" :server-url="mcpServerUrl" />

            <div v-else class="space-y-5">
                <!-- Top bar: Server status left, Generate/Regenerate right -->
                <div class="flex items-center justify-between">
                    <div class="flex items-center gap-2 text-xs text-gray-500 dark:text-gray-400">
                        <div class="w-1.5 h-1.5 rounded-full bg-green-500"></div>
                        <code class="font-mono text-gray-700 dark:text-gray-300">{{ mcpServerUrl }}</code>
                    </div>
                    <UButton
                        size="xs"
                        color="blue"
                        @click="regenerateToken"
                        :loading="creating"
                    >
                        <UIcon :name="apiKeys.length === 0 ? 'heroicons-plus' : 'heroicons-arrow-path'" class="w-3.5 h-3.5 mr-1" />
                        {{ apiKeys.length === 0 ? $t('mcpServerModal.generateToken') : $t('mcpServerModal.regenerateToken') }}
                    </UButton>
                </div>

                <!-- Configuration -->
                <div>
                    <div class="text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-2">{{ $t('mcpServerModal.configuration') }}</div>
                    <div class="relative bg-gray-50 dark:bg-gray-900 rounded-lg border border-gray-200 dark:border-gray-700">
                        <pre class="px-3 py-2.5 pr-20 font-mono text-xs text-gray-700 dark:text-gray-300 overflow-x-auto">{{ mcpConfig }}</pre>
                        <div class="absolute top-2 right-2">
                            <UTooltip
                                :text="currentToken ? '' : (apiKeys.length === 0 ? $t('mcpServerModal.generateTokenToCopy') : $t('mcpServerModal.regenerateTokenToCopy'))"
                                :popper="{ placement: 'top' }"
                            >
                                <button
                                    @click="currentToken && copy(mcpConfig)"
                                    :class="[
                                        'flex items-center gap-1 px-2 py-1 rounded text-xs transition-colors',
                                        currentToken
                                            ? 'text-ink-muted hover:text-ink-2 hover:bg-gray-200 dark:hover:bg-gray-600'
                                            : 'text-gray-300 dark:text-gray-600 cursor-not-allowed'
                                    ]"
                                    :disabled="!currentToken"
                                >
                                    <UIcon name="heroicons-clipboard-document" class="w-3.5 h-3.5" />
                                    {{ $t('mcpServerModal.copy') }}
                                </button>
                            </UTooltip>
                        </div>
                    </div>
                </div>

                <!-- Token display -->
                <div>
                    <div class="text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-2">{{ $t('mcpServerModal.accessToken') }}</div>
                    <!-- No tokens exist yet -->
                    <div v-if="apiKeys.length === 0 && !currentToken" class="bg-gray-50 dark:bg-gray-900 rounded-lg border border-gray-200 dark:border-gray-700 border-dashed px-4 py-6 text-center">
                        <p class="text-sm text-gray-500 dark:text-gray-400 mb-3">{{ $t('mcpServerModal.noTokenYet') }}</p>
                        <UButton
                            size="sm"
                            color="blue"
                            @click="regenerateToken"
                            :loading="creating"
                        >
                            <UIcon name="heroicons-plus" class="w-4 h-4 mr-1" />
                            {{ $t('mcpServerModal.generateToken') }}
                        </UButton>
                    </div>
                    <!-- Token exists -->
                    <div v-else class="relative bg-gray-50 dark:bg-gray-900 rounded-lg border border-gray-200 dark:border-gray-700">
                        <div class="px-3 py-2 pr-20 flex items-center gap-3">
                            <code class="font-mono text-xs text-gray-700 dark:text-gray-300">{{ currentToken || '••••••••••••••••••••••••••••••••' }}</code>
                            <span v-if="!currentToken && apiKeys.length > 0" class="text-2xs text-ink-muted">{{ formatDate(apiKeys[0].created_at) }}</span>
                        </div>
                        <div class="absolute top-1/2 -translate-y-1/2 right-2">
                            <UTooltip
                                :text="currentToken ? '' : $t('mcpServerModal.regenerateTokenToCopy')"
                                :popper="{ placement: 'top' }"
                            >
                                <button
                                    @click="currentToken && copy(currentToken)"
                                    :class="[
                                        'flex items-center gap-1 px-2 py-1 rounded text-xs transition-colors',
                                        currentToken
                                            ? 'text-ink-muted hover:text-ink-2 hover:bg-gray-200 dark:hover:bg-gray-600'
                                            : 'text-gray-300 dark:text-gray-600 cursor-not-allowed'
                                    ]"
                                    :disabled="!currentToken"
                                >
                                    <UIcon name="heroicons-clipboard-document" class="w-3.5 h-3.5" />
                                    {{ $t('mcpServerModal.copy') }}
                                </button>
                            </UTooltip>
                        </div>
                    </div>
                </div>

                <!-- Manage tokens (collapsed) -->
                <div v-if="apiKeys.length > 0" class="pt-2 border-t border-gray-100 dark:border-gray-800">
                    <button
                        @click="showTokens = !showTokens"
                        class="flex items-center gap-2 text-xs text-ink-muted hover:text-ink-2 transition-colors"
                    >
                        <UIcon
                            :name="showTokens ? 'heroicons-chevron-down' : 'heroicons-chevron-right'"
                            class="w-3 h-3"
                        />
                        {{ $t('mcpServerModal.manageTokens', { n: apiKeys.length }) }}
                    </button>

                    <div v-if="showTokens" class="mt-3 border border-gray-200 dark:border-gray-700 rounded-lg divide-y divide-gray-200 dark:divide-gray-700">
                        <div
                            v-for="key in apiKeys"
                            :key="key.id"
                            class="flex items-center justify-between px-3 py-2 hover:bg-gray-50 dark:hover:bg-gray-800 transition-colors group"
                        >
                            <div class="flex items-center gap-3 min-w-0">
                                <code class="font-mono text-xs text-gray-700 dark:text-gray-300">{{ key.key_prefix }}•••••••••</code>
                                <span class="text-2xs text-ink-muted">{{ formatDate(key.created_at) }}</span>
                            </div>
                            <button
                                @click="deleteApiKey(key)"
                                class="text-ink-muted hover:text-red-500 p-1 opacity-0 group-hover:opacity-100 transition-opacity flex-shrink-0"
                                :title="$t('mcpServerModal.deleteTokenTitle')"
                            >
                                <UIcon name="heroicons-trash" class="w-3.5 h-3.5" />
                            </button>
                        </div>
                    </div>
                </div>
            </div>
        </UCard>
    </UModal>
    </div>
</template>

<script setup lang="ts">
import { copyText } from '~/utils/clipboard'
import McpIcon from '~/components/icons/McpIcon.vue'
import Spinner from '~/components/Spinner.vue'
import McpKeysDisabledPanel from '~/components/McpKeysDisabledPanel.vue'

const props = defineProps<{
    modelValue: boolean
}>()

const emit = defineEmits<{
    'update:modelValue': [value: boolean]
}>()

const isOpen = computed({
    get: () => props.modelValue,
    set: (value) => emit('update:modelValue', value)
})

const toast = useToast()
const { t } = useI18n()
const { personalKeysAllowed, loadPolicy } = useApiKeyPolicy()

interface ApiKey {
    id: string
    name: string
    key_prefix: string
    key?: string
    created_at: string
}

const loading = ref(false)
const baseUrl = ref('')

const apiKeys = ref<ApiKey[]>([])
const creating = ref(false)
const currentToken = ref<string | null>(null)
const showTokens = ref(false)

const mcpServerUrl = computed(() => {
    const base = baseUrl.value || window.location.origin
    return `${base}/api/mcp`
})

const mcpConfig = computed(() => {
    const token = currentToken.value || "<YOUR_API_KEY>"
    return JSON.stringify({
        "mcpServers": {
            "bagofwords": {
                "url": mcpServerUrl.value,
                "headers": {
                    "Authorization": `Bearer ${token}`
                }
            }
        }
    }, null, 2)
})

async function copy(text: string | undefined) {
    if (!text) return
    await copyText(text)
    toast.add({ title: t('mcpServerModal.toastCopied'), icon: 'i-heroicons-check-circle', color: 'green' })
}

const _df = useFormatDate()
function formatDate(dateStr: string) {
    return _df.format(dateStr, {
        month: 'short',
        day: 'numeric',
        hour: '2-digit',
        minute: '2-digit'
    })
}

async function regenerateToken() {
    await createApiKey()
}

async function loadApiKeys() {
    try {
        const res = await useMyFetch('/api/api_keys')
        if (res.data.value) {
            apiKeys.value = res.data.value as ApiKey[]
        }
    } catch (e) {
        // API might not exist yet
    }
}

async function createApiKey() {
    creating.value = true
    try {
        const res = await useMyFetch('/api/api_keys', {
            method: 'POST',
            body: { name: 'MCP' }
        })
        if (res.data.value) {
            const newKey = res.data.value as ApiKey
            apiKeys.value = [newKey, ...apiKeys.value]
            if (newKey.key) {
                currentToken.value = newKey.key
                toast.add({ title: t('mcpServerModal.toastTokenGenerated'), icon: 'i-heroicons-check-circle', color: 'green' })
            }
        }
    } catch (e) {
        toast.add({ title: t('mcpServerModal.toastTokenFailed'), icon: 'i-heroicons-x-circle', color: 'red' })
    } finally {
        creating.value = false
    }
}

async function deleteApiKey(key: ApiKey) {
    if (!confirm(t('mcpServerModal.confirmDeleteKey'))) return
    try {
        await useMyFetch(`/api/api_keys/${key.id}`, { method: 'DELETE' })
        apiKeys.value = apiKeys.value.filter(k => k.id !== key.id)
        toast.add({ title: t('mcpServerModal.toastKeyDeleted'), icon: 'i-heroicons-check-circle', color: 'green' })
    } catch (e) {
        toast.add({ title: t('mcpServerModal.toastKeyDeleteFailed'), icon: 'i-heroicons-x-circle', color: 'red' })
    }
}

async function loadSettings() {
    try {
        const res = await useMyFetch('/settings')
        if (res.data.value) {
            baseUrl.value = (res.data.value as any).base_url || ''
        }
    } catch (e) {
        // Use window.location.origin as fallback
    }
}

// Load data when the modal opens. In the global layout the modal is mounted
// with `v-if="showMcpModal"` (default.vue), so it mounts already-open and
// `isOpen` is true on the very first render. A non-immediate watch never sees a
// false->true transition in that case, so loadApiKeys()/loadSettings() would
// never run and the modal would always show "0 tokens" (existing keys hidden).
// `immediate: true` makes the initial already-open mount load too. (Same fix as
// UserProfileModal.)
watch(isOpen, async (open) => {
    if (open) {
        loading.value = true
        currentToken.value = null
        showTokens.value = false
        await Promise.all([
            loadSettings(),
            loadApiKeys(),
            loadPolicy()
        ])
        loading.value = false
    }
}, { immediate: true })
</script>
