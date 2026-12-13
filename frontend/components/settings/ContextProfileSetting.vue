<template>
    <div class="flex flex-col gap-4" data-testid="ai-setting-context_profile">
        <div>
            <div class="text-sm font-medium text-ink flex items-center">
                <Icon name="heroicons:adjustments-horizontal" class="me-2 w-4 h-4 text-ink-muted" />
                {{ $t('settings.aiSettingsPage.contextProfile.title') }}
            </div>
            <p class="mt-1 text-sm text-ink-2 leading-relaxed">{{ $t('settings.aiSettingsPage.contextProfile.description') }}</p>
        </div>

        <!-- The organization's profile. A model's own setting (LLM page) wins. -->
        <div class="grid gap-2 sm:grid-cols-4" role="radiogroup" :aria-label="$t('settings.aiSettingsPage.contextProfile.title')">
            <button
                v-for="p in PROFILE_CHOICES"
                :key="p"
                type="button"
                role="radio"
                :aria-checked="profile === p"
                :disabled="disabled || saving"
                :data-testid="`context-profile-${p}`"
                class="text-start rounded-lg border p-3 transition-colors disabled:opacity-60 disabled:cursor-not-allowed"
                :class="profile === p
                    ? 'border-blue-500 bg-blue-50/70 dark:bg-blue-950/40 ring-1 ring-blue-500'
                    : 'border-gray-200 dark:border-gray-700 hover:border-gray-300 dark:hover:border-gray-600'"
                @click="saveProfile(p)"
            >
                <div class="flex items-center justify-between gap-2">
                    <span class="text-sm font-medium text-ink">{{ $t(`settings.llms.contextProfile.${p}`) }}</span>
                    <span v-if="p !== 'auto' && overview" class="text-xs text-ink-muted tabular-nums whitespace-nowrap" :data-testid="`context-profile-${p}-tokens`">
                        {{ $t('settings.aiSettingsPage.contextProfile.tokens', { n: formatTokens(overview.profiles[p]?.total) }) }}
                    </span>
                </div>
                <p class="mt-1 text-xs text-ink-muted leading-snug">
                    {{ p === 'auto' && overview
                        ? $t('settings.aiSettingsPage.contextProfile.hints.auto', { slim: formatTokens(overview.auto.slim_below), compact: formatTokens(overview.auto.compact_below) })
                        : $t(`settings.aiSettingsPage.contextProfile.hints.${p}`) }}
                </p>
            </button>
        </div>
        <p class="text-xs text-ink-muted">{{ $t('settings.aiSettingsPage.contextProfile.modelNote') }}</p>

        <!-- Per-tool availability on top of the profile. -->
        <div class="rounded-lg border border-gray-200 dark:border-gray-700">
            <button
                type="button"
                class="w-full flex items-center justify-between gap-3 px-3 py-2.5 text-start"
                data-testid="context-tools-toggle"
                @click="toolsOpen = !toolsOpen"
            >
                <span class="text-sm font-medium text-ink flex items-center gap-2">
                    <Icon :name="toolsOpen ? 'heroicons:chevron-down' : 'heroicons:chevron-right'" class="w-4 h-4 text-ink-muted rtl:-scale-x-100" />
                    {{ $t('settings.aiSettingsPage.contextProfile.toolsTitle') }}
                </span>
                <span class="text-xs text-ink-muted">
                    {{ overrideCount
                        ? $t('settings.aiSettingsPage.contextProfile.overrideCount', { n: overrideCount })
                        : $t('settings.aiSettingsPage.contextProfile.noOverrides') }}
                </span>
            </button>

            <div v-if="toolsOpen" class="border-t border-gray-200 dark:border-gray-700 px-3 py-3 space-y-3">
                <p class="text-xs text-ink-muted leading-relaxed">{{ $t('settings.aiSettingsPage.contextProfile.toolsDescription') }}</p>
                <div class="flex flex-wrap items-center gap-3">
                    <UInput
                        v-model="toolQuery"
                        size="xs"
                        icon="i-heroicons-magnifying-glass"
                        :placeholder="$t('settings.aiSettingsPage.contextProfile.searchTools')"
                        class="w-56"
                        data-testid="context-tools-search"
                    />
                    <div class="flex flex-wrap items-center gap-3 text-xs text-ink-muted">
                        <span v-for="s in STATES" :key="s" class="flex items-center gap-1">
                            <span class="inline-block w-2 h-2 rounded-full" :class="STATE_DOT[s]" />
                            {{ $t(`settings.aiSettingsPage.contextProfile.states.${s}`) }}
                        </span>
                    </div>
                </div>

                <div v-if="loadFailed" class="text-xs text-red-600 dark:text-red-400 flex items-center gap-2" data-testid="context-tools-load-error">
                    {{ $t('settings.aiSettingsPage.contextProfile.loadFailed') }}
                    <button type="button" class="underline" @click="load">{{ $t('settings.aiSettingsPage.permissionMode.judgeModelRetry') }}</button>
                </div>
                <div v-else-if="!overview" class="text-xs text-ink-muted">…</div>
                <div v-else class="overflow-auto max-h-[32rem]">
                    <table class="w-full text-sm" data-testid="context-tools-table">
                        <thead>
                            <tr class="text-xs text-ink-muted text-start sticky top-0 bg-white dark:bg-gray-900 z-10">
                                <th class="py-1.5 pe-3 font-normal text-start">{{ $t('settings.aiSettingsPage.contextProfile.colTool') }}</th>
                                <th v-for="p in SHAPED" :key="p" class="py-1.5 px-2 font-normal text-center">{{ $t(`settings.llms.contextProfile.${p}`) }}</th>
                                <th class="py-1.5 px-2 font-normal text-end">{{ $t('settings.aiSettingsPage.contextProfile.colSize') }}</th>
                                <th class="py-1.5 ps-2 font-normal text-end">{{ $t('settings.aiSettingsPage.contextProfile.colAvailability') }}</th>
                            </tr>
                        </thead>
                        <tbody>
                            <tr
                                v-for="tool in shownTools"
                                :key="tool.name"
                                class="border-t border-gray-100 dark:border-gray-800 align-top"
                                :data-testid="`context-tool-${tool.name}`"
                            >
                                <td class="py-2 pe-3 min-w-0">
                                    <div class="flex items-center gap-1.5">
                                        <code class="text-xs text-ink" dir="ltr">{{ tool.name }}</code>
                                        <UTooltip v-if="tool.locked" :text="$t('settings.aiSettingsPage.contextProfile.lockedTooltip')">
                                            <Icon name="heroicons:lock-closed" class="w-3 h-3 text-ink-muted" />
                                        </UTooltip>
                                        <span v-if="tool.tier === 'core'" class="text-2xs uppercase tracking-wide text-blue-700 dark:text-blue-300">{{ $t('settings.aiSettingsPage.contextProfile.core') }}</span>
                                    </div>
                                    <p class="text-xs text-ink-muted leading-snug line-clamp-1" :title="tool.summary">{{ tool.summary }}</p>
                                </td>
                                <td v-for="p in SHAPED" :key="p" class="py-2 px-2 text-center">
                                    <UTooltip :text="$t(`settings.aiSettingsPage.contextProfile.states.${tool.states[p]}`)">
                                        <span class="inline-block w-2.5 h-2.5 rounded-full" :class="STATE_DOT[tool.states[p]]" :data-state="tool.states[p]" />
                                    </UTooltip>
                                </td>
                                <td class="py-2 px-2 text-end text-xs text-ink-muted tabular-nums whitespace-nowrap">{{ formatTokens(tool.tokens) }}</td>
                                <td class="py-2 ps-2 text-end">
                                    <USelect
                                        :model-value="tool.override"
                                        :options="overrideOptions(tool)"
                                        :disabled="disabled || saving"
                                        size="2xs"
                                        class="w-32 ms-auto"
                                        :data-testid="`context-tool-override-${tool.name}`"
                                        @update:model-value="(v: string) => saveOverride(tool.name, v)"
                                    />
                                </td>
                            </tr>
                        </tbody>
                    </table>
                </div>
            </div>
        </div>
    </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

// See backend/app/ai/context_profiles.py (policy) and
// backend/app/services/context_profile_service.py (the overview).
type Profile = 'slim' | 'compact' | 'regular'
type State = 'native' | 'searchable' | 'conditional' | 'off'
interface ToolRow {
    name: string
    tier: 'core' | 'standard' | 'extended'
    conditional: boolean
    locked: boolean
    tokens: number
    summary: string
    override: 'default' | 'always' | 'off'
    states: Record<Profile, State>
}
interface Overview {
    organization_profile: string
    profiles: Record<Profile, { system: number, tools: number, total: number, native_tools: number }>
    auto: { slim_below: number, compact_below: number }
    tools: ToolRow[]
}

const PROFILE_CHOICES = ['auto', 'slim', 'compact', 'regular'] as const
const SHAPED: Profile[] = ['slim', 'compact', 'regular']
const STATES: State[] = ['native', 'searchable', 'conditional', 'off']
const STATE_DOT: Record<State, string> = {
    native: 'bg-green-500',
    searchable: 'bg-blue-400',
    conditional: 'bg-amber-400',
    off: 'bg-gray-300 dark:bg-gray-600',
}

const props = defineProps<{ feature: any, overridesFeature?: any, disabled?: boolean }>()
const emit = defineEmits<{
    (e: 'updated', key: 'context_profile' | 'context_tool_overrides', feature: any): void
}>()
const { t, locale } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()

const saving = ref(false)
const overview = ref<Overview | null>(null)
const loadFailed = ref(false)
const toolsOpen = ref(false)
const toolQuery = ref('')

const profile = computed(() => {
    const v = props.feature?.value
    return typeof v === 'string' && (PROFILE_CHOICES as readonly string[]).includes(v) ? v : 'auto'
})

const overrideCount = computed(() => {
    const v = props.overridesFeature?.value
    return v && typeof v === 'object' ? Object.keys(v).length : 0
})

// Tools with an override first, then core, then by name.
const TIER_ORDER = { core: 0, standard: 1, extended: 2 }
const shownTools = computed(() => {
    const q = toolQuery.value.trim().toLowerCase()
    const rows = (overview.value?.tools || []).filter(r =>
        !q || r.name.toLowerCase().includes(q) || (r.summary || '').toLowerCase().includes(q))
    return [...rows].sort((a, b) =>
        Number(b.override !== 'default') - Number(a.override !== 'default')
        || TIER_ORDER[a.tier] - TIER_ORDER[b.tier]
        || a.name.localeCompare(b.name))
})

const overrideOptions = (tool: ToolRow) => [
    { value: 'default', label: t('settings.aiSettingsPage.contextProfile.overrides.default') },
    { value: 'always', label: t('settings.aiSettingsPage.contextProfile.overrides.always') },
    ...(tool.locked ? [] : [{ value: 'off', label: t('settings.aiSettingsPage.contextProfile.overrides.off') }]),
]

const formatTokens = (n?: number) => {
    if (n == null) return '—'
    return new Intl.NumberFormat(locale.value, { notation: 'compact', maximumFractionDigits: 1 }).format(n)
}

async function load() {
    const { data, error } = await useMyFetch('/api/organization/context_profile', { method: 'GET' })
    if (error?.value || !data.value) {
        loadFailed.value = true
        return
    }
    loadFailed.value = false
    overview.value = data.value as Overview
}
onMounted(load)

async function put(key: 'context_profile' | 'context_tool_overrides', value: any) {
    saving.value = true
    try {
        const response = await useMyFetch('/api/organization/settings', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ config: { [key]: { value } } }),
        })
        if (response.status.value !== 'success') {
            toast.add({ title: getErrorMessage(response.error?.value, t('settings.aiSettingsPage.updateError')), color: 'red' })
            return
        }
        const updated = (response.data?.value as any)?.config?.[key]
        if (updated) emit('updated', key, updated)
        await load()
    } catch (e: any) {
        toast.add({ title: getErrorMessage(e, t('settings.aiSettingsPage.updateError')), color: 'red' })
    } finally {
        saving.value = false
    }
}

const saveProfile = (p: string) => { if (p !== profile.value) put('context_profile', p) }
// Partial update: the server merges it over the stored overrides; "default" removes one.
const saveOverride = (name: string, value: string) => put('context_tool_overrides', { [name]: value })
</script>
