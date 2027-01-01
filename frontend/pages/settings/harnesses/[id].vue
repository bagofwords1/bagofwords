<template>
    <div>
        <NuxtLink to="/settings/harnesses" class="inline-flex items-center gap-1 text-xs text-ink-muted hover:text-ink">
            <UIcon name="i-heroicons-chevron-left" class="w-3.5 h-3.5 rtl:rotate-180" />
            {{ $t('harnesses.backToList') }}
        </NuxtLink>

        <SettingsLoading v-if="loading" />

        <div v-else-if="notFound" class="mt-6 rounded-lg border border-dashed border-line">
            <SettingsEmpty icon="i-heroicons-adjustments-vertical" :title="$t('harnesses.notFound')" compact>
                <UButton to="/settings/harnesses" size="sm" color="gray">{{ $t('harnesses.backToList') }}</UButton>
            </SettingsEmpty>
        </div>

        <div v-else class="mt-4" data-testid="harness-editor">
            <h2 class="text-base font-semibold text-ink" data-testid="harness-title">
                {{ isBase ? $t('harnesses.orgDefault.name') : (isNew ? $t('harnesses.newTitle') : (form.name || $t('harnesses.untitled'))) }}
            </h2>
            <p v-if="isBase" class="mt-1 text-sm text-ink-muted leading-relaxed">{{ $t('harnesses.orgDefault.description') }}</p>

            <template v-if="!isBase">
                <!-- Name -->
                <SettingsSection class="mt-6">
                    <SettingsRow :label="$t('harnesses.fields.name')" stacked for-id="harness-name">
                        <UInput id="harness-name" v-model="form.name" :disabled="readOnly" maxlength="120"
                                :placeholder="$t('harnesses.fields.namePlaceholder')" data-testid="harness-name" />
                    </SettingsRow>
                    <SettingsRow :label="$t('harnesses.fields.description')" stacked optional for-id="harness-description">
                        <UInput id="harness-description" v-model="form.description" :disabled="readOnly" maxlength="2000"
                                :placeholder="$t('harnesses.fields.descriptionPlaceholder')" data-testid="harness-description" />
                    </SettingsRow>
                </SettingsSection>

                <!-- Where it applies -->
                <SettingsSection :title="$t('harnesses.scope.title')" :description="$t('harnesses.scope.description')">
                    <div class="grid grid-cols-1 sm:grid-cols-2 gap-3" role="radiogroup" :aria-label="$t('harnesses.scope.title')">
                        <button
                            v-for="option in scopeOptions"
                            :key="option.value"
                            type="button"
                            role="radio"
                            :aria-checked="scope === option.value"
                            :disabled="readOnly"
                            :data-testid="`harness-scope-${option.value}`"
                            class="text-start rounded-lg border px-4 py-3 transition-colors"
                            :class="scope === option.value ? 'border-ink bg-surface-subtle' : 'border-line hover:bg-surface-subtle'"
                            @click="setScope(option.value)"
                        >
                            <span class="flex items-center gap-2 text-sm font-medium text-ink">
                                <UIcon :name="option.icon" class="w-4 h-4" />
                                {{ option.label }}
                            </span>
                            <span class="mt-1 block text-xs text-ink-muted leading-relaxed">{{ option.hint }}</span>
                        </button>
                    </div>

                    <div class="mt-5">
                        <SettingsRow
                            v-if="scope === 'global'"
                            :label="$t('harnesses.scope.public')"
                            :description="canPublish ? $t('harnesses.scope.publicHint') : $t('harnesses.scope.publicNeedsManager')"
                        >
                            <!-- Offering it to everyone takes manage_harnesses; taking it back does not. -->
                            <UToggle v-model="form.is_public" :disabled="readOnly || (!canPublish && !form.is_public)" data-testid="harness-public" />
                        </SettingsRow>
                        <SettingsRow v-else :label="$t('harnesses.scope.agents')" :description="$t('harnesses.scope.agentsHint')" stacked>
                            <USelectMenu
                                v-model="form.data_source_ids"
                                :options="agents"
                                value-attribute="id"
                                option-attribute="name"
                                multiple
                                searchable
                                :disabled="readOnly"
                                :placeholder="$t('harnesses.scope.agentsPlaceholder')"
                                data-testid="harness-agents"
                            >
                                <template #label>
                                    <span v-if="selectedAgentNames.length" class="truncate">{{ selectedAgentNames.join(', ') }}</span>
                                    <span v-else class="text-ink-muted">{{ $t('harnesses.scope.agentsPlaceholder') }}</span>
                                </template>
                            </USelectMenu>
                        </SettingsRow>
                    </div>
                </SettingsSection>
            </template>

            <!-- Custom decisions: the organization's own on the default, a
                 harness's own plus the organization's on a harness. -->
            <HarnessDecisions v-if="!isNew" :harness-id="harnessId" :class="isBase ? 'mt-6' : ''" />

            <!-- What the judge asks about answers given with this harness. -->
            <SettingsSection v-if="!isNew" flush>
                <JudgeQuestions :harness-id="harnessId" section />
            </SettingsSection>

            <!-- Settings -->
            <SettingsSection
                :class="isBase ? 'mt-6' : ''"
                :title="isBase ? '' : $t('harnesses.settings.title')"
                :description="isBase ? '' : $t('harnesses.settings.description')"
            >
                <!-- One card of groups; a group opens to its settings. Groups
                     with a change (or a lock, on the default) start open. -->
                <div class="bow-table-card divide-y divide-line-subtle">
                    <div v-for="group in groups" :key="group.key" :data-testid="`harness-group-${group.key}`">
                        <button
                            type="button"
                            class="w-full flex items-center justify-between gap-4 px-4 py-3 text-start hover:bg-surface-subtle transition-colors"
                            :aria-expanded="isOpen(group.key)"
                            :data-testid="`harness-group-toggle-${group.key}`"
                            @click="toggleGroup(group.key)"
                        >
                            <span class="min-w-0">
                                <span class="block text-sm font-medium text-ink">{{ $t(`harnesses.groups.${group.key}`) }}</span>
                                <span class="block text-xs text-ink-muted truncate">{{ $t(`harnesses.groupHints.${group.key}`) }}</span>
                            </span>
                            <span class="flex items-center gap-3 shrink-0 text-xs text-ink-muted">
                                <span v-if="groupCount(group.settings)" class="nums text-ink" :data-testid="`harness-group-count-${group.key}`">
                                    {{ isBase
                                        ? $t('harnesses.orgDefault.lockedCount', { n: groupCount(group.settings) }, groupCount(group.settings))
                                        : $t('harnesses.settings.changedInGroup', { n: groupCount(group.settings) }) }}
                                </span>
                                <UIcon name="i-heroicons-chevron-down" class="w-4 h-4 transition-transform" :class="{ 'rotate-180': isOpen(group.key) }" />
                            </span>
                        </button>
                        <div v-if="isOpen(group.key)" class="border-t border-line-subtle divide-y divide-line-subtle bg-surface-subtle/40">
                            <div
                                v-for="setting in group.settings"
                                :key="setting.key"
                                :data-testid="`harness-setting-${setting.key}`"
                                class="flex items-center justify-between gap-4 px-4 py-3"
                            >
                                <div class="min-w-0">
                                    <div class="flex items-center gap-1.5 text-sm font-medium text-ink">
                                        <span class="truncate">{{ settingLabel(setting) }}</span>
                                        <UTooltip v-if="!isBase && setting.locked" :text="lockHint(setting)">
                                            <UIcon name="i-heroicons-lock-closed" class="w-3.5 h-3.5 text-ink-muted" :data-testid="`harness-locked-${setting.key}`" />
                                        </UTooltip>
                                        <UTooltip v-else-if="!isBase && setting.strict && !isAdmin" :text="$t('harnesses.settings.tightenOnly')">
                                            <UIcon name="i-heroicons-shield-check" class="w-3.5 h-3.5 text-ink-muted" />
                                        </UTooltip>
                                    </div>
                                    <p v-if="settingDescription(setting)" class="mt-0.5 text-xs text-ink-muted leading-relaxed line-clamp-2">{{ settingDescription(setting) }}</p>
                                </div>

                                <!-- The organization default: every value is set here, and can be locked. -->
                                <div v-if="isBase" class="shrink-0 flex items-center gap-1.5">
                                    <HarnessSettingControl
                                        v-model="base[setting.key]"
                                        :setting="setting"
                                        :label="settingLabel(setting)"
                                        :disabled="readOnly || setting.lock === 'system'"
                                    />
                                    <UTooltip :text="setting.lock === 'system' ? lockHint(setting) : (isLocked(setting.key) ? $t('harnesses.orgDefault.unlock') : $t('harnesses.orgDefault.lock'))">
                                        <UButton
                                            size="xs" color="gray" :variant="isLocked(setting.key) ? 'soft' : 'ghost'"
                                            :icon="isLocked(setting.key) || setting.lock === 'system' ? 'i-heroicons-lock-closed' : 'i-heroicons-lock-open'"
                                            :disabled="readOnly || setting.lock === 'system'"
                                            :aria-pressed="isLocked(setting.key)"
                                            :aria-label="isLocked(setting.key) ? $t('harnesses.orgDefault.unlock') : $t('harnesses.orgDefault.lock')"
                                            :data-testid="`harness-lock-${setting.key}`"
                                            @click="toggleLock(setting.key)"
                                        />
                                    </UTooltip>
                                </div>

                                <!-- A harness, not changed: the organization's value, and a way to change it -->
                                <div v-else-if="!isChanged(setting.key)" class="shrink-0 flex items-center gap-2">
                                    <span class="text-xs text-ink-muted nums">{{ $t('harnesses.settings.organizationValue', { value: formatValue(setting, setting.organization_value) }) }}</span>
                                    <UButton
                                        v-if="!readOnly && !setting.locked"
                                        size="xs" color="gray" variant="ghost"
                                        :data-testid="`harness-change-${setting.key}`"
                                        @click="form.config[setting.key] = startValue(setting)"
                                    >{{ $t('harnesses.settings.change') }}</UButton>
                                </div>

                                <!-- A harness, changed: its own control, and a way back -->
                                <div v-else class="shrink-0 flex items-center gap-1.5">
                                    <HarnessSettingControl
                                        v-model="form.config[setting.key]"
                                        :setting="setting"
                                        :label="settingLabel(setting)"
                                        :disabled="readOnly || setting.locked"
                                    />
                                    <UTooltip v-if="!readOnly" :text="$t('harnesses.settings.reset')">
                                        <UButton
                                            size="xs" color="gray" variant="ghost" icon="i-heroicons-arrow-uturn-left"
                                            :aria-label="$t('harnesses.settings.reset')"
                                            :data-testid="`harness-reset-${setting.key}`"
                                            @click="delete form.config[setting.key]"
                                        />
                                    </UTooltip>
                                </div>
                            </div>
                        </div>
                    </div>
                </div>
            </SettingsSection>

            <!-- Access: who may pick or edit it -->
            <SettingsSection v-if="!isBase && !isNew" :title="$t('harnesses.access.title')" :description="accessDescription">
                <div class="bow-table-card divide-y divide-line-subtle" data-testid="harness-access">
                    <div v-for="grant in grants" :key="grant.principal_type + grant.principal_id"
                         class="flex items-center justify-between gap-4 px-4 py-2.5">
                        <div class="flex items-center gap-2 min-w-0">
                            <UIcon :name="principalIcon(grant.principal_type)" class="w-4 h-4 text-ink-muted shrink-0" />
                            <span class="text-sm text-ink truncate">{{ grant.name || grant.principal_id }}</span>
                            <span v-if="isOwner(grant)" class="text-xs text-ink-muted">{{ $t('harnesses.access.owner') }}</span>
                            <span v-else-if="grant.principal_type !== 'user'" class="text-xs text-ink-muted">{{ $t(`harnesses.access.kinds.${grant.principal_type}`) }}</span>
                        </div>
                        <div class="flex items-center gap-1.5 shrink-0">
                            <USelect
                                :model-value="grant.permission"
                                :options="permissionOptions"
                                option-attribute="label"
                                value-attribute="value"
                                size="sm" class="w-32"
                                :disabled="readOnly || isOwner(grant) || savingAccess"
                                :aria-label="$t('harnesses.access.levelFor', { name: grant.name || '' })"
                                @update:model-value="setGrantPermission(grant, $event)"
                            />
                            <UButton
                                size="xs" color="gray" variant="ghost" icon="i-heroicons-x-mark"
                                :disabled="readOnly || isOwner(grant) || savingAccess"
                                :aria-label="$t('harnesses.access.remove', { name: grant.name || '' })"
                                @click="removeGrant(grant)"
                            />
                        </div>
                    </div>
                    <div v-if="!readOnly" class="flex items-center gap-2 px-4 py-2.5">
                        <USelectMenu
                            v-model="candidate"
                            :options="candidateOptions"
                            option-attribute="name"
                            searchable
                            class="flex-1 min-w-0"
                            size="sm"
                            :placeholder="$t('harnesses.access.addPlaceholder')"
                            data-testid="harness-access-add"
                        >
                            <template #label>
                                <span v-if="candidate" class="truncate">{{ candidate.name }}</span>
                                <span v-else class="text-ink-muted">{{ $t('harnesses.access.addPlaceholder') }}</span>
                            </template>
                            <template #option="{ option }">
                                <UIcon :name="principalIcon(option.principal_type)" class="w-4 h-4 text-ink-muted shrink-0" />
                                <span class="truncate">{{ option.name }}</span>
                                <span v-if="option.principal_type !== 'user'" class="text-xs text-ink-muted">{{ $t(`harnesses.access.kinds.${option.principal_type}`) }}</span>
                            </template>
                        </USelectMenu>
                        <UButton size="sm" color="gray" :disabled="!candidate || savingAccess" data-testid="harness-access-add-button" @click="addGrant">
                            {{ $t('harnesses.access.add') }}
                        </UButton>
                    </div>
                </div>
            </SettingsSection>

            <SettingsFooter>
                <template #note>
                    <UButton v-if="!isBase && !isNew && !readOnly" color="red" variant="ghost" size="sm" data-testid="harness-delete" @click="showDelete = true">
                        {{ $t('harnesses.delete') }}
                    </UButton>
                    <span v-else-if="isBase && readOnly">{{ $t('harnesses.orgDefault.adminOnly') }}</span>
                </template>
                <UButton to="/settings/harnesses" color="gray" variant="ghost" size="sm">{{ $t('common.cancel') }}</UButton>
                <UButton v-if="!readOnly" size="sm" :loading="saving" :disabled="!canSave" data-testid="harness-save" @click="save">
                    {{ isNew ? $t('harnesses.create') : $t('common.saveChanges') }}
                </UButton>
            </SettingsFooter>
        </div>

        <UModal v-model="showDelete" :ui="{ width: 'sm:max-w-md' }">
            <div class="p-6" data-testid="harness-delete-modal">
                <h3 class="text-base font-semibold text-ink">{{ $t('harnesses.delete') }}</h3>
                <p class="mt-2 text-sm text-ink-muted leading-relaxed">{{ $t('harnesses.deleteConfirm', { name: form.name }) }}</p>
                <p v-if="appCount" class="mt-2 text-sm text-amber-700 dark:text-amber-400 leading-relaxed" data-testid="harness-delete-apps">
                    {{ $t('harnesses.deleteApps', { n: appCount }, appCount) }}
                </p>
                <div class="mt-6 flex justify-end gap-2">
                    <UButton color="gray" variant="ghost" @click="showDelete = false">{{ $t('common.cancel') }}</UButton>
                    <UButton color="red" :loading="deleting" data-testid="harness-confirm-delete" @click="confirmDelete">{{ $t('common.delete') }}</UButton>
                </div>
            </div>
        </UModal>
    </div>
</template>

<script setup lang="ts">
import HarnessSettingControl from '~/components/harness/HarnessSettingControl.vue'
import JudgeQuestions from '~/components/settings/JudgeQuestions.vue'
import SettingsEmpty from '~/components/settings/SettingsEmpty.vue'
import SettingsFooter from '~/components/settings/SettingsFooter.vue'
import SettingsLoading from '~/components/settings/SettingsLoading.vue'
import SettingsRow from '~/components/settings/SettingsRow.vue'
import SettingsSection from '~/components/settings/SettingsSection.vue'
import type { HarnessSetting } from '~/composables/useHarnessSettings'

// Same gate as the list. What the caller may do with THIS harness is the
// server's answer (`can_manage`, `can_edit`); the page only mirrors it, and
// the server checks every save again.
definePageMeta({
    auth: true,
    anyOf: ['create_harnesses', { permission: 'manage', resourceType: 'harness' }],
})

type PrincipalType = 'user' | 'group' | 'role'
interface Grant { principal_type: PrincipalType; principal_id: string; permission: 'use' | 'manage'; name?: string | null }
interface Principal { principal_type: PrincipalType; principal_id: string; name: string }

const { t } = useI18n()
const toast = useToast()
const route = useRoute()
const router = useRouter()
const { getErrorMessage } = useErrorMessage()
const { settingLabel, settingDescription, formatValue, startValue, cleanConfig, lockHint, isOffered } = useHarnessSettings()

const harnessId = computed(() => String(route.params.id || ''))
const isNew = computed(() => harnessId.value === 'new')
// The organization default: the organization's own AI settings and the locks.
const isBase = computed(() => harnessId.value === 'default')

const loading = ref(true)
const notFound = ref(false)
const saving = ref(false)
const deleting = ref(false)
const showDelete = ref(false)
const canManage = ref(true)
const ownerId = ref<string | null>(null)
// Apps whose chat runs with it: deleting it takes its checks off them.
const appCount = ref(0)

const form = reactive({
    name: '',
    description: '',
    config: {} as Record<string, any>,
    data_source_ids: [] as string[],
    is_public: false,
})
const scope = ref<'global' | 'agents'>('global')
const catalog = ref<HarnessSetting[]>([])
const groupOrder = ref<string[]>([])
const agents = ref<{ id: string; name: string }[]>([])

// The organization default's own state.
const base = reactive<Record<string, any>>({})
const baseOriginal = ref<Record<string, any>>({})
const locked = ref<string[]>([])
const canEditBase = ref(false)

const isAdmin = computed(() => useCan('manage_settings'))
const canPublish = computed(() => useCan('manage_harnesses'))
const readOnly = computed(() => (isBase.value ? !canEditBase.value : (!isNew.value && !canManage.value)))
const canSave = computed(() => {
    if (saving.value) return false
    if (isBase.value) return true
    return !!form.name.trim() && (scope.value === 'global' || form.data_source_ids.length > 0)
})

const scopeOptions = computed(() => [
    { value: 'global' as const, icon: 'i-heroicons-globe-alt', label: t('harnesses.scope.global'), hint: t('harnesses.scope.globalHint') },
    { value: 'agents' as const, icon: 'i-heroicons-cube', label: t('harnesses.scope.forAgents'), hint: t('harnesses.scope.forAgentsHint') },
])

function setScope(value: 'global' | 'agents') {
    scope.value = value
    // An agent harness has no pick list of its own: it comes with the agent.
    if (value === 'agents') form.is_public = false
    else form.data_source_ids = []
}

const selectedAgentNames = computed(() =>
    form.data_source_ids.map(id => agents.value.find(a => a.id === id)?.name).filter(Boolean) as string[])

// ── settings ────────────────────────────────────────────────────────────────
const groups = computed(() =>
    groupOrder.value
        .map(key => ({ key, settings: catalog.value.filter(s => s.group === key && isOffered(s, form.config)) }))
        .filter(g => g.settings.length))

const isChanged = (key: string) => key in form.config
const isLocked = (key: string) => locked.value.includes(key)
function toggleLock(key: string) {
    locked.value = isLocked(key) ? locked.value.filter(k => k !== key) : [...locked.value, key]
}
// What a group's header counts: locks on the default, changes on a harness.
const groupCount = (settings: HarnessSetting[]) =>
    settings.filter(s => (isBase.value ? isLocked(s.key) : isChanged(s.key))).length

const openGroups = ref<string[]>([])
const isOpen = (key: string) => openGroups.value.includes(key)
function toggleGroup(key: string) {
    openGroups.value = isOpen(key) ? openGroups.value.filter(k => k !== key) : [...openGroups.value, key]
}

// ── load / save ─────────────────────────────────────────────────────────────
function apply(h: any) {
    form.name = h.name || ''
    form.description = h.description || ''
    form.config = { ...(h.config || {}) }
    form.data_source_ids = (h.agents || []).map((a: any) => String(a.id))
    form.is_public = !!h.is_public
    scope.value = h.scope === 'agents' ? 'agents' : 'global'
    canManage.value = !!h.can_manage
    ownerId.value = h.owner_user_id || null
    // Attached agents this person does not manage still show in the picker.
    for (const a of h.agents || []) {
        if (!agents.value.some(x => x.id === String(a.id))) agents.value.push({ id: String(a.id), name: a.name })
    }
}

function applyBase(payload: any) {
    catalog.value = payload.settings || []
    groupOrder.value = payload.groups || []
    locked.value = [...(payload.locked || [])]
    canEditBase.value = !!payload.can_edit
    for (const key of Object.keys(base)) delete base[key]
    for (const s of catalog.value) base[s.key] = s.organization_value
    baseOriginal.value = { ...base }
}

async function load() {
    loading.value = true
    try {
        const { data: def, error: defError } = await useMyFetch('/harnesses/default', { method: 'GET' })
        if (defError.value || !def.value) { notFound.value = true; return }
        applyBase(def.value)
        if (isBase.value) {
            openGroups.value = groups.value.filter(g => groupCount(g.settings)).map(g => g.key)
            return
        }
        const ds = await useMyFetch('/data_sources', { method: 'GET' })
        // Agents this person may attach: the ones they manage.
        agents.value = ((ds.data.value || []) as any[])
            .filter(a => useCan('manage', { type: 'data_source', id: a.id }))
            .map(a => ({ id: String(a.id), name: a.name }))
        if (!isNew.value) {
            const { data, error } = await useMyFetch(`/harnesses/${harnessId.value}`, { method: 'GET' })
            if (error.value || !data.value) { notFound.value = true; return }
            apply(data.value)
            appCount.value = (data.value as any).app_count || 0
            openGroups.value = groups.value.filter(g => groupCount(g.settings)).map(g => g.key)
            if (canManage.value) await loadAccess()
        }
    } finally {
        loading.value = false
    }
}

async function saveBase() {
    const changed: Record<string, any> = {}
    for (const [key, value] of Object.entries(cleanConfig(base))) {
        if (value !== baseOriginal.value[key]) changed[key] = value
    }
    const { data, error } = await useMyFetch('/harnesses/default', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ config: changed, locked: locked.value }),
    })
    if (error.value) throw error.value
    applyBase(data.value)
}

async function save() {
    if (!canSave.value) return
    saving.value = true
    try {
        if (isBase.value) {
            await saveBase()
            toast.add({ title: t('harnesses.orgDefault.saved'), color: 'green' })
            return
        }
        const body = {
            name: form.name.trim(),
            description: form.description.trim() || null,
            config: cleanConfig(form.config),
            data_source_ids: scope.value === 'agents' ? form.data_source_ids : [],
            is_public: scope.value === 'global' && form.is_public,
        }
        const { data, error } = await useMyFetch(isNew.value ? '/harnesses' : `/harnesses/${harnessId.value}`, {
            method: isNew.value ? 'POST' : 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        })
        if (error.value) throw error.value
        toast.add({ title: t('harnesses.saved'), color: 'green' })
        const saved = data.value as any
        if (isNew.value && saved?.id) await router.replace(`/settings/harnesses/${saved.id}`)
        else if (saved) apply(saved)
    } catch (e) {
        toast.add({ title: t('harnesses.saveFailed'), description: getErrorMessage(e), color: 'red' })
    } finally {
        saving.value = false
    }
}

async function confirmDelete() {
    deleting.value = true
    try {
        const { error } = await useMyFetch(`/harnesses/${harnessId.value}`, { method: 'DELETE' })
        if (error.value) throw error.value
        showDelete.value = false
        toast.add({ title: t('harnesses.deleted'), color: 'green' })
        await router.push('/settings/harnesses')
    } catch (e) {
        toast.add({ title: t('harnesses.deleteFailed'), description: getErrorMessage(e), color: 'red' })
    } finally {
        deleting.value = false
    }
}

// ── access ──────────────────────────────────────────────────────────────────
// Sharing saves as you change it, like every share dialog: it is about people,
// not about the harness's settings, so it does not wait for "Save changes".
const grants = ref<Grant[]>([])
const candidates = ref<Principal[]>([])
const candidate = ref<Principal | null>(null)
const savingAccess = ref(false)

const principalIcon = (type: PrincipalType) =>
    type === 'group' ? 'i-heroicons-user-group' : type === 'role' ? 'i-heroicons-identification' : 'i-heroicons-user'
const permissionOptions = computed(() => [
    { value: 'use', label: t('harnesses.access.canUse') },
    { value: 'manage', label: t('harnesses.access.canManage') },
])
const candidateOptions = computed(() => {
    const taken = new Set(grants.value.map(g => g.principal_type + ':' + g.principal_id))
    return candidates.value.filter(c => !taken.has(c.principal_type + ':' + c.principal_id))
})
const isOwner = (grant: Grant) => grant.principal_type === 'user' && grant.principal_id === ownerId.value
const accessDescription = computed(() => {
    if (scope.value === 'agents') return t('harnesses.access.descriptionAgents')
    return form.is_public ? t('harnesses.access.descriptionPublic') : t('harnesses.access.descriptionPrivate')
})

async function loadAccess() {
    const [access, people] = await Promise.all([
        useMyFetch(`/harnesses/${harnessId.value}/access`, { method: 'GET' }),
        useMyFetch(`/harnesses/${harnessId.value}/access/candidates`, { method: 'GET' }),
    ])
    grants.value = ((access.data.value as any)?.grants || []) as Grant[]
    candidates.value = (people.data.value || []) as Principal[]
}

async function saveAccess(next: Grant[]) {
    savingAccess.value = true
    try {
        const { data, error } = await useMyFetch(`/harnesses/${harnessId.value}/access`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ grants: next.map(g => ({ principal_type: g.principal_type, principal_id: g.principal_id, permission: g.permission })) }),
        })
        if (error.value) throw error.value
        grants.value = ((data.value as any)?.grants || []) as Grant[]
    } catch (e) {
        toast.add({ title: t('harnesses.access.saveFailed'), description: getErrorMessage(e), color: 'red' })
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

onMounted(load)
</script>
