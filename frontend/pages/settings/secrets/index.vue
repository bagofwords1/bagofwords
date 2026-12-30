<template>
    <div>
        <Teleport to="#settings-page-actions" defer>
            <UButton v-if="canCreate" to="/settings/secrets/new" size="sm" icon="i-heroicons-plus" data-testid="secret-new">
                {{ $t('secrets.new') }}
            </UButton>
        </Teleport>

        <SettingsLoading v-if="loading" />

        <div v-else-if="loadFailed" class="rounded-lg border border-dashed border-line">
            <SettingsEmpty icon="i-heroicons-exclamation-triangle" :title="$t('secrets.loadFailed')" compact>
                <UButton size="sm" color="gray" @click="load">{{ $t('common.retry') }}</UButton>
            </SettingsEmpty>
        </div>

        <div v-else-if="!secrets.length" class="rounded-lg border border-dashed border-line" data-testid="secret-empty">
            <SettingsEmpty icon="i-heroicons-key" :title="$t('secrets.empty.title')" :description="$t('secrets.empty.description')" compact>
                <UButton v-if="canCreate" to="/settings/secrets/new" size="sm" icon="i-heroicons-plus">{{ $t('secrets.new') }}</UButton>
            </SettingsEmpty>
        </div>

        <div v-else class="bow-table-card divide-y divide-line-subtle" data-testid="secret-list">
            <NuxtLink
                v-for="s in secrets"
                :key="s.id"
                :to="`/settings/secrets/${s.id}`"
                :data-testid="`secret-row-${s.name}`"
                class="flex items-center justify-between gap-4 px-5 py-3 hover:bg-surface-subtle transition-colors"
            >
                <div class="min-w-0">
                    <div class="font-mono text-sm font-medium text-ink truncate">{{ s.name }}</div>
                    <div class="text-xs text-ink-muted truncate"><bdi>{{ s.description || $t('secrets.noDescription') }}</bdi></div>
                </div>
                <div class="flex items-center gap-4 shrink-0 text-xs text-ink-muted">
                    <span class="hidden sm:inline max-w-[16rem] truncate" :data-testid="`secret-shared-${s.name}`">{{ sharedWith(s) }}</span>
                    <span class="hidden md:inline nums w-28 text-end">{{ lastUsed(s) }}</span>
                    <UIcon name="i-heroicons-chevron-right" class="w-4 h-4 rtl:rotate-180" />
                </div>
            </NuxtLink>
        </div>

        <p v-if="!loading && !loadFailed" class="mt-4 text-xs text-ink-muted leading-relaxed">{{ $t('secrets.listNote') }}</p>
    </div>
</template>

<script setup lang="ts">
import SettingsEmpty from '~/components/settings/SettingsEmpty.vue'
import SettingsLoading from '~/components/settings/SettingsLoading.vue'
import { useRelativeTime } from '~/composables/useRelativeTime'

// Anyone who may create organization secrets or manages at least one.
// Organization admins hold both. Keep in step with composables/useAdminNav.ts.
// Personal secrets are not here: every member keeps their own in the profile.
definePageMeta({
    auth: true,
    anyOf: ['create_secrets', { permission: 'manage', resourceType: 'secret' }],
})

interface Secret {
    id: string
    name: string
    description?: string | null
    is_org_wide: boolean
    shared_with: string[]
    last_used_at?: string | null
}

const { t } = useI18n()
const { relativeTime } = useRelativeTime()
const secrets = ref<Secret[]>([])
const loading = ref(true)
const loadFailed = ref(false)
const canCreate = computed(() => useCan('create_secrets'))

function sharedWith(s: Secret): string {
    if (s.is_org_wide) return t('secrets.sharedEveryone')
    if (!s.shared_with?.length) return t('secrets.sharedNobody')
    return s.shared_with.join(', ')
}

function lastUsed(s: Secret): string {
    return s.last_used_at ? t('secrets.usedAgo', { when: relativeTime(s.last_used_at) }) : t('secrets.neverUsed')
}

async function load() {
    loading.value = true
    loadFailed.value = false
    try {
        const { data, error } = await useMyFetch('/secrets', { method: 'GET' })
        if (error.value) throw error.value
        secrets.value = (data.value || []) as Secret[]
    } catch {
        loadFailed.value = true
    } finally {
        loading.value = false
    }
}

onMounted(load)
</script>
