<template>
    <div>
        <NuxtLink to="/settings/secrets" class="inline-flex items-center gap-1 text-xs text-ink-muted hover:text-ink">
            <UIcon name="i-heroicons-chevron-left" class="w-3.5 h-3.5 rtl:rotate-180" />
            {{ $t('secrets.backToList') }}
        </NuxtLink>

        <SettingsLoading v-if="loading" />

        <div v-else-if="notFound" class="mt-6 rounded-lg border border-dashed border-line">
            <SettingsEmpty icon="i-heroicons-key" :title="$t('secrets.notFound')" compact>
                <UButton to="/settings/secrets" size="sm" color="gray">{{ $t('secrets.backToList') }}</UButton>
            </SettingsEmpty>
        </div>

        <div v-else class="mt-4" data-testid="secret-editor">
            <h2 class="text-base font-semibold text-ink" :class="isNew ? '' : 'font-mono'" data-testid="secret-title">
                {{ isNew ? $t('secrets.newTitle') : form.name }}
            </h2>

            <SettingsSection class="mt-6">
                <SettingsRow :label="$t('secrets.fields.name')" :description="$t('secrets.fields.nameHint')" stacked for-id="secret-name">
                    <UInput id="secret-name" v-model="form.name" maxlength="64" class="font-mono" autocomplete="off"
                            :placeholder="$t('secrets.fields.namePlaceholder')" data-testid="secret-name" @blur="normalizeName" />
                </SettingsRow>
                <SettingsRow :label="$t('secrets.fields.description')" :description="$t('secrets.fields.descriptionHint')" stacked for-id="secret-description">
                    <UInput id="secret-description" v-model="form.description" maxlength="500"
                            :placeholder="$t('secrets.fields.descriptionPlaceholder')" data-testid="secret-description" />
                </SettingsRow>
                <SettingsRow :label="$t('secrets.fields.value')" :description="$t('secrets.fields.valueHint')" stacked for-id="secret-value">
                    <div v-if="!isNew && !replacing" class="flex items-center justify-between gap-3 rounded-md border border-line bg-surface-subtle px-3 py-2" data-testid="secret-value-set">
                        <div class="flex items-center gap-3 min-w-0">
                            <span class="font-mono text-sm text-ink-muted tracking-widest" aria-hidden="true">••••••••••••</span>
                            <span class="text-xs text-ink-muted truncate">{{ valueSetLine }}</span>
                        </div>
                        <UButton size="xs" color="gray" data-testid="secret-replace" @click="replacing = true">{{ $t('secrets.replaceValue') }}</UButton>
                    </div>
                    <div v-else class="flex items-center gap-2">
                        <UInput id="secret-value" v-model="form.value" type="password" autocomplete="new-password" class="flex-1"
                                :placeholder="$t('secrets.fields.valuePlaceholder')" data-testid="secret-value" />
                        <UButton v-if="!isNew" size="sm" color="gray" variant="ghost" @click="cancelReplace">{{ $t('common.cancel') }}</UButton>
                    </div>
                </SettingsRow>
            </SettingsSection>

            <!-- Access: who may use or edit it -->
            <SettingsSection :title="$t('secrets.access.title')" :description="$t('secrets.access.description')">
                <SettingsRow :label="$t('secrets.access.everyone')" :description="$t('secrets.access.everyoneHint')">
                    <UToggle v-model="form.is_org_wide" :aria-label="$t('secrets.access.everyone')" data-testid="secret-org-wide" />
                </SettingsRow>

                <div v-if="!isNew" class="mt-5 bow-table-card divide-y divide-line-subtle" data-testid="secret-access">
                    <div v-for="grant in grants" :key="grant.principal_type + grant.principal_id"
                         class="flex items-center justify-between gap-4 px-4 py-2.5"
                         :data-testid="`secret-grant-${grant.name}`">
                        <div class="flex items-center gap-2 min-w-0">
                            <UIcon :name="principalIcon(grant.principal_type)" class="w-4 h-4 text-ink-muted shrink-0" />
                            <span class="text-sm text-ink truncate">{{ grant.name || grant.principal_id }}</span>
                            <span v-if="isOwner(grant)" class="text-xs text-ink-muted">{{ $t('secrets.access.owner') }}</span>
                            <span v-else-if="grant.principal_type !== 'user'" class="text-xs text-ink-muted">{{ $t(`secrets.access.kinds.${grant.principal_type}`) }}</span>
                        </div>
                        <div class="flex items-center gap-1.5 shrink-0">
                            <USelect
                                :model-value="grant.permission"
                                :options="permissionOptions"
                                option-attribute="label"
                                value-attribute="value"
                                size="sm" class="w-32"
                                :disabled="isOwner(grant) || savingAccess"
                                :aria-label="$t('secrets.access.levelFor', { name: grant.name || '' })"
                                @update:model-value="setGrantPermission(grant, $event)"
                            />
                            <UButton
                                size="xs" color="gray" variant="ghost" icon="i-heroicons-x-mark"
                                :disabled="isOwner(grant) || savingAccess"
                                :aria-label="$t('secrets.access.remove', { name: grant.name || '' })"
                                @click="removeGrant(grant)"
                            />
                        </div>
                    </div>
                    <div class="flex items-center gap-2 px-4 py-2.5">
                        <USelectMenu
                            v-model="candidate"
                            :options="candidateOptions"
                            option-attribute="name"
                            searchable
                            class="flex-1 min-w-0"
                            size="sm"
                            :placeholder="$t('secrets.access.addPlaceholder')"
                            data-testid="secret-access-add"
                        >
                            <template #label>
                                <span v-if="candidate" class="truncate">{{ candidate.name }}</span>
                                <span v-else class="text-ink-muted">{{ $t('secrets.access.addPlaceholder') }}</span>
                            </template>
                            <template #option="{ option }">
                                <UIcon :name="principalIcon(option.principal_type)" class="w-4 h-4 text-ink-muted shrink-0" />
                                <span class="truncate">{{ option.name }}</span>
                                <span v-if="option.principal_type !== 'user'" class="text-xs text-ink-muted">{{ $t(`secrets.access.kinds.${option.principal_type}`) }}</span>
                            </template>
                        </USelectMenu>
                        <UButton size="sm" color="gray" :disabled="!candidate || savingAccess" data-testid="secret-access-add-button" @click="addGrant">
                            {{ $t('secrets.access.add') }}
                        </UButton>
                    </div>
                </div>
                <p v-else class="mt-4 text-xs text-ink-muted leading-relaxed">{{ $t('secrets.access.afterCreate') }}</p>
            </SettingsSection>

            <!-- Recent use -->
            <SettingsSection v-if="!isNew" :title="$t('secrets.uses.title')" :description="$t('secrets.uses.description')">
                <div v-if="uses.length" class="bow-table-card divide-y divide-line-subtle" data-testid="secret-uses">
                    <div v-for="use in uses" :key="use.id" class="flex items-center justify-between gap-4 px-4 py-2.5 text-sm">
                        <span class="w-40 shrink-0 text-ink truncate">{{ use.user_name || $t('secrets.uses.unknownUser') }}</span>
                        <span class="flex-1 min-w-0 text-ink-2 truncate">{{ channelLabel(use.channel) }}</span>
                        <span v-if="use.target" class="font-mono text-xs text-ink-muted truncate max-w-[14rem]">{{ use.target }}</span>
                        <span class="w-20 shrink-0 text-end text-xs text-ink-muted nums">{{ relativeTime(use.created_at) }}</span>
                    </div>
                </div>
                <p v-else class="text-sm text-ink-muted" data-testid="secret-uses-empty">{{ $t('secrets.uses.empty') }}</p>
            </SettingsSection>

            <SettingsFooter>
                <template #note>
                    <UButton v-if="!isNew" color="red" variant="ghost" size="sm" data-testid="secret-delete" @click="showDelete = true">
                        {{ $t('secrets.delete') }}
                    </UButton>
                </template>
                <UButton to="/settings/secrets" color="gray" variant="ghost" size="sm">{{ $t('common.cancel') }}</UButton>
                <UButton size="sm" :loading="saving" :disabled="!canSave" data-testid="secret-save" @click="save">
                    {{ isNew ? $t('secrets.create') : $t('common.saveChanges') }}
                </UButton>
            </SettingsFooter>
        </div>

        <UModal v-model="showDelete" :ui="{ width: 'sm:max-w-md' }">
            <div class="p-6" data-testid="secret-delete-modal">
                <h3 class="text-base font-semibold text-ink">{{ $t('secrets.delete') }}</h3>
                <p class="mt-2 text-sm text-ink-muted leading-relaxed">{{ $t('secrets.deleteConfirm', { name: form.name }) }}</p>
                <div class="mt-6 flex justify-end gap-2">
                    <UButton color="gray" variant="ghost" @click="showDelete = false">{{ $t('common.cancel') }}</UButton>
                    <UButton color="red" :loading="deleting" data-testid="secret-confirm-delete" @click="confirmDelete">{{ $t('common.delete') }}</UButton>
                </div>
            </div>
        </UModal>
    </div>
</template>

<script setup lang="ts">
import SettingsEmpty from '~/components/settings/SettingsEmpty.vue'
import SettingsFooter from '~/components/settings/SettingsFooter.vue'
import SettingsLoading from '~/components/settings/SettingsLoading.vue'
import SettingsRow from '~/components/settings/SettingsRow.vue'
import SettingsSection from '~/components/settings/SettingsSection.vue'
import { useRelativeTime } from '~/composables/useRelativeTime'
import { normalizeSecretName } from '~/utils/secretName'

// Same gate as the list. What the caller may do with THIS secret is the
// server's answer; it checks every save again. No request returns the value.
definePageMeta({
    auth: true,
    anyOf: ['create_secrets', { permission: 'manage', resourceType: 'secret' }],
})

type PrincipalType = 'user' | 'group' | 'role'
interface Grant { principal_type: PrincipalType; principal_id: string; permission: 'use' | 'manage'; name?: string | null }
interface Principal { principal_type: PrincipalType; principal_id: string; name: string }
interface SecretUse { id: string; user_name?: string | null; tool_name?: string | null; channel: string; target?: string | null; created_at: string }

const { t } = useI18n()
const toast = useToast()
const route = useRoute()
const router = useRouter()
const { getErrorMessage } = useErrorMessage()
const { relativeTime } = useRelativeTime()
const { formatDate } = useFormatDate()

const secretId = computed(() => String(route.params.id || ''))
const isNew = computed(() => secretId.value === 'new')

const loading = ref(true)
const notFound = ref(false)
const saving = ref(false)
const deleting = ref(false)
const showDelete = ref(false)
const replacing = ref(false)
const ownerId = ref<string | null>(null)
const valueUpdatedAt = ref<string | null>(null)
const valueUpdatedBy = ref<string | null>(null)
const original = reactive({ name: '', description: '', is_org_wide: false })

const form = reactive({ name: '', description: '', value: '', is_org_wide: false })

const valueSetLine = computed(() => {
    if (!valueUpdatedAt.value) return ''
    const date = formatDate(valueUpdatedAt.value)
    return valueUpdatedBy.value
        ? t('secrets.valueSetBy', { date, name: valueUpdatedBy.value })
        : t('secrets.valueSet', { date })
})

const dirty = computed(() =>
    form.name !== original.name || form.description !== original.description
    || form.is_org_wide !== original.is_org_wide || !!form.value)
const canSave = computed(() => {
    if (saving.value || !form.name.trim()) return false
    if (isNew.value) return !!form.value
    return dirty.value && (!replacing.value || !!form.value)
})

function normalizeName() {
    form.name = normalizeSecretName(form.name)
}
function cancelReplace() {
    replacing.value = false
    form.value = ''
}

function apply(s: any) {
    form.name = s.name || ''
    form.description = s.description || ''
    form.is_org_wide = !!s.is_org_wide
    form.value = ''
    replacing.value = false
    original.name = form.name
    original.description = form.description
    original.is_org_wide = form.is_org_wide
    ownerId.value = s.owner_user_id || null
    valueUpdatedAt.value = s.value_updated_at || null
    valueUpdatedBy.value = s.value_updated_by_name || null
}

async function load() {
    loading.value = true
    notFound.value = false
    try {
        if (isNew.value) return
        const { data, error } = await useMyFetch(`/secrets/${secretId.value}`, { method: 'GET' })
        if (error.value || !data.value || (data.value as any).scope !== 'org') {
            notFound.value = true
            return
        }
        apply(data.value)
        await Promise.all([loadAccess(), loadUses()])
    } finally {
        loading.value = false
    }
}

async function save() {
    if (!canSave.value) return
    normalizeName()
    saving.value = true
    try {
        const body: Record<string, any> = {
            name: form.name.trim(),
            description: form.description.trim() || null,
            is_org_wide: form.is_org_wide,
        }
        if (form.value) body.value = form.value
        if (isNew.value) body.scope = 'org'
        const { data, error } = await useMyFetch(isNew.value ? '/secrets' : `/secrets/${secretId.value}`, {
            method: isNew.value ? 'POST' : 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        })
        if (error.value) throw error.value
        toast.add({ title: t('secrets.saved'), color: 'green' })
        const saved = data.value as any
        if (isNew.value && saved?.id) await router.replace(`/settings/secrets/${saved.id}`)
        else if (saved) apply(saved)
    } catch (e) {
        toast.add({ title: t('secrets.saveFailed'), description: getErrorMessage(e), color: 'red' })
    } finally {
        saving.value = false
    }
}

async function confirmDelete() {
    deleting.value = true
    try {
        const { error } = await useMyFetch(`/secrets/${secretId.value}`, { method: 'DELETE' })
        if (error.value) throw error.value
        showDelete.value = false
        toast.add({ title: t('secrets.deleted'), color: 'green' })
        await router.push('/settings/secrets')
    } catch (e) {
        toast.add({ title: t('secrets.deleteFailed'), description: getErrorMessage(e), color: 'red' })
    } finally {
        deleting.value = false
    }
}

// ── access ──────────────────────────────────────────────────────────────────
// Sharing saves as you change it, like every share dialog: it is about people,
// not about the secret itself, so it does not wait for "Save changes".
const grants = ref<Grant[]>([])
const candidates = ref<Principal[]>([])
const candidate = ref<Principal | null>(null)
const savingAccess = ref(false)

const principalIcon = (type: PrincipalType) =>
    type === 'group' ? 'i-heroicons-user-group' : type === 'role' ? 'i-heroicons-identification' : 'i-heroicons-user'
const permissionOptions = computed(() => [
    { value: 'use', label: t('secrets.access.canUse') },
    { value: 'manage', label: t('secrets.access.canManage') },
])
const candidateOptions = computed(() => {
    const taken = new Set(grants.value.map(g => g.principal_type + ':' + g.principal_id))
    return candidates.value.filter(c => !taken.has(c.principal_type + ':' + c.principal_id))
})
const isOwner = (grant: Grant) => grant.principal_type === 'user' && grant.principal_id === ownerId.value

async function loadAccess() {
    const [access, people] = await Promise.all([
        useMyFetch(`/secrets/${secretId.value}/access`, { method: 'GET' }),
        useMyFetch(`/secrets/${secretId.value}/access/candidates`, { method: 'GET' }),
    ])
    grants.value = ((access.data.value as any)?.grants || []) as Grant[]
    candidates.value = (people.data.value || []) as Principal[]
}

async function saveAccess(next: Grant[]) {
    savingAccess.value = true
    try {
        const { data, error } = await useMyFetch(`/secrets/${secretId.value}/access`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ grants: next.map(g => ({ principal_type: g.principal_type, principal_id: g.principal_id, permission: g.permission })) }),
        })
        if (error.value) throw error.value
        grants.value = ((data.value as any)?.grants || []) as Grant[]
    } catch (e) {
        toast.add({ title: t('secrets.access.saveFailed'), description: getErrorMessage(e), color: 'red' })
    } finally {
        savingAccess.value = false
    }
}

function addGrant() {
    if (!candidate.value) return
    const added: Grant = { ...candidate.value, permission: 'use' }
    candidate.value = null
    saveAccess([...grants.value, added])
}
function removeGrant(grant: Grant) {
    saveAccess(grants.value.filter(g => g !== grant))
}
function setGrantPermission(grant: Grant, permission: 'use' | 'manage') {
    saveAccess(grants.value.map(g => (g === grant ? { ...g, permission } : g)))
}

// ── recent use ──────────────────────────────────────────────────────────────
const uses = ref<SecretUse[]>([])
const CHANNELS = ['browser', 'web_request', 'tool', 'code']
const channelLabel = (channel: string) =>
    CHANNELS.includes(channel) ? t(`secrets.uses.channels.${channel}`) : channel

async function loadUses() {
    const { data } = await useMyFetch(`/secrets/${secretId.value}/uses?limit=20`, { method: 'GET' })
    uses.value = (data.value || []) as SecretUse[]
}

onMounted(load)
watch(secretId, load)
</script>
