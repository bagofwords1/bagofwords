<template>
    <div>
        <Teleport to="#settings-page-actions" defer>
            <UButton v-if="canCreate" to="/settings/harnesses/new" size="sm" icon="i-heroicons-plus" data-testid="harness-new">
                {{ $t('harnesses.new') }}
            </UButton>
        </Teleport>

        <SettingsLoading v-if="loading" />

        <div v-else-if="loadFailed" class="rounded-lg border border-dashed border-line">
            <SettingsEmpty icon="i-heroicons-exclamation-triangle" :title="$t('harnesses.loadFailed')" compact>
                <UButton size="sm" color="gray" @click="load">{{ $t('common.retry') }}</UButton>
            </SettingsEmpty>
        </div>

        <div v-else class="bow-table-card divide-y divide-line-subtle" data-testid="harness-list">
            <!-- The organization default is always first: every other harness
                 is these values plus its own changes. -->
            <NuxtLink
                to="/settings/harnesses/default"
                data-testid="harness-row-default"
                class="flex items-center justify-between gap-4 px-5 py-3 hover:bg-surface-subtle transition-colors"
            >
                <div class="min-w-0">
                    <div class="flex items-center gap-2">
                        <span class="text-sm font-medium text-ink truncate">{{ $t('harnesses.orgDefault.name') }}</span>
                        <UBadge color="gray" variant="subtle" size="xs">{{ $t('harnesses.defaultBadge') }}</UBadge>
                    </div>
                    <div class="text-xs text-ink-muted truncate">{{ $t('harnesses.orgDefault.appliesTo') }}</div>
                </div>
                <div class="flex items-center gap-3 shrink-0 text-xs text-ink-muted">
                    <span v-if="lockedCount" class="nums">{{ $t('harnesses.orgDefault.lockedCount', { n: lockedCount }, lockedCount) }}</span>
                    <UIcon name="i-heroicons-chevron-right" class="w-4 h-4 rtl:rotate-180" />
                </div>
            </NuxtLink>
            <NuxtLink
                v-for="h in harnesses"
                :key="h.id"
                :to="`/settings/harnesses/${h.id}`"
                :data-testid="`harness-row-${h.id}`"
                class="flex items-center justify-between gap-4 px-5 py-3 hover:bg-surface-subtle transition-colors"
            >
                <div class="min-w-0">
                    <div class="text-sm font-medium text-ink truncate">{{ h.name }}</div>
                    <div class="text-xs text-ink-muted truncate">{{ appliesTo(h) }}</div>
                </div>
                <div class="flex items-center gap-3 shrink-0 text-xs text-ink-muted">
                    <span class="nums">{{ $t('harnesses.changedCount', { n: changedCount(h) }, changedCount(h)) }}</span>
                    <UIcon name="i-heroicons-chevron-right" class="w-4 h-4 rtl:rotate-180" />
                </div>
            </NuxtLink>
        </div>
    </div>
</template>

<script setup lang="ts">
import SettingsEmpty from '~/components/settings/SettingsEmpty.vue'
import SettingsLoading from '~/components/settings/SettingsLoading.vue'

// Anyone who may create harnesses or manages at least one. Organization
// admins hold both. Keep in step with the entry in composables/useAdminNav.ts.
definePageMeta({
    auth: true,
    anyOf: ['create_harnesses', { permission: 'manage', resourceType: 'harness' }],
})

interface Harness {
    id: string
    name: string
    config: Record<string, any>
    scope: 'global' | 'agents'
    agents: { id: string; name: string }[]
    is_default: boolean
    is_public: boolean
}

const { t } = useI18n()
const harnesses = ref<Harness[]>([])
const lockedCount = ref(0)
const loading = ref(true)
const loadFailed = ref(false)
const canCreate = computed(() => useCan('create_harnesses'))

const changedCount = (h: Harness) => Object.keys(h.config || {}).length

function appliesTo(h: Harness): string {
    if (h.scope === 'agents') return t('harnesses.appliesAgents', { names: h.agents.map(a => a.name).join(', ') })
    return h.is_public ? t('harnesses.appliesPublic') : t('harnesses.appliesShared')
}

async function load() {
    loading.value = true
    loadFailed.value = false
    try {
        const [list, base] = await Promise.all([
            useMyFetch('/harnesses', { method: 'GET' }),
            useMyFetch('/harnesses/default', { method: 'GET' }),
        ])
        if (list.error.value) throw list.error.value
        harnesses.value = (list.data.value || []) as Harness[]
        lockedCount.value = ((base.data.value as any)?.locked || []).length
    } catch {
        loadFailed.value = true
    } finally {
        loading.value = false
    }
}

onMounted(load)
</script>
