<template>
    <div class="py-6">
        <div class="max-w-3xl mx-auto px-4">
            <div class="flex items-start justify-between gap-4">
                <div class="min-w-0">
                    <h1 class="text-lg font-semibold text-ink">{{ $t('harnesses.title') }}</h1>
                    <p class="mt-1 text-sm text-ink-muted leading-relaxed">{{ $t('harnesses.subtitle') }}</p>
                </div>
                <UButton
                    v-if="canCreate"
                    to="/harnesses/new"
                    size="sm"
                    icon="i-heroicons-plus"
                    class="shrink-0"
                    data-testid="harness-new"
                >{{ $t('harnesses.new') }}</UButton>
            </div>

            <div class="mt-6">
                <SettingsLoading v-if="loading" />

                <div v-else-if="loadFailed" class="rounded-lg border border-dashed border-line">
                    <SettingsEmpty icon="i-heroicons-exclamation-triangle" :title="$t('harnesses.loadFailed')" compact>
                        <UButton size="sm" color="gray" @click="load">{{ $t('common.retry') }}</UButton>
                    </SettingsEmpty>
                </div>

                <div v-else-if="harnesses.length === 0" class="rounded-lg border border-dashed border-line">
                    <SettingsEmpty
                        icon="i-heroicons-adjustments-horizontal"
                        :title="$t('harnesses.emptyTitle')"
                        :description="$t('harnesses.emptyHint')"
                    >
                        <UButton v-if="canCreate" to="/harnesses/new" size="sm" icon="i-heroicons-plus">{{ $t('harnesses.new') }}</UButton>
                    </SettingsEmpty>
                </div>

                <div v-else class="bow-table-card divide-y divide-line-subtle" data-testid="harness-list">
                    <NuxtLink
                        v-for="h in harnesses"
                        :key="h.id"
                        :to="`/harnesses/${h.id}`"
                        :data-testid="`harness-row-${h.id}`"
                        class="flex items-center justify-between gap-4 px-5 py-3 hover:bg-surface-subtle transition-colors"
                    >
                        <div class="min-w-0">
                            <div class="flex items-center gap-2">
                                <span class="text-sm font-medium text-ink truncate">{{ h.name }}</span>
                                <UBadge v-if="h.is_default" color="gray" variant="subtle" size="xs">{{ $t('harnesses.defaultBadge') }}</UBadge>
                            </div>
                            <div class="text-xs text-ink-muted truncate">{{ appliesTo(h) }}</div>
                        </div>
                        <div class="flex items-center gap-3 shrink-0 text-xs text-ink-muted">
                            <span class="nums">{{ $t('harnesses.changedCount', { n: changedCount(h) }, changedCount(h)) }}</span>
                            <UIcon name="i-heroicons-chevron-right" class="w-4 h-4 rtl:rotate-180" />
                        </div>
                    </NuxtLink>
                </div>
            </div>
        </div>
    </div>
</template>

<script setup lang="ts">
import SettingsEmpty from '~/components/settings/SettingsEmpty.vue'
import SettingsLoading from '~/components/settings/SettingsLoading.vue'

// Open to anyone who may create harnesses or manages at least one. Keep in
// step with useCanAccessHarnesses() (the sidebar entry uses it).
definePageMeta({
    auth: true,
    anyOf: ['create_harnesses', { permission: 'manage', resourceType: 'harness' }],
})

interface Harness {
    id: string
    name: string
    description?: string | null
    config: Record<string, any>
    scope: 'global' | 'agents'
    agents: { id: string; name: string }[]
    is_default: boolean
    is_public: boolean
}

const { t } = useI18n()
const harnesses = ref<Harness[]>([])
const loading = ref(true)
const loadFailed = ref(false)
const canCreate = computed(() => useCan('create_harnesses'))

const changedCount = (h: Harness) => Object.keys(h.config || {}).length

function appliesTo(h: Harness): string {
    if (h.scope === 'agents') return t('harnesses.appliesAgents', { names: h.agents.map(a => a.name).join(', ') })
    if (h.is_default) return t('harnesses.appliesDefault')
    return h.is_public ? t('harnesses.appliesPublic') : t('harnesses.appliesShared')
}

async function load() {
    loading.value = true
    loadFailed.value = false
    try {
        const { data, error } = await useMyFetch('/harnesses', { method: 'GET' })
        if (error.value) throw error.value
        harnesses.value = (data.value || []) as Harness[]
    } catch {
        loadFailed.value = true
    } finally {
        loading.value = false
    }
}

onMounted(load)
</script>
