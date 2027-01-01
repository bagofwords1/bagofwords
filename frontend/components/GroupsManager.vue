<template>
    <div>
        <!-- Primary action lives in the page header (settings shell). -->
        <Teleport to="#settings-page-actions" defer>
            <UButton
                v-if="canManageAll"
                color="blue"
                icon="i-heroicons-plus"
                @click="openCreateModal"
            >
                {{ $t('groupsManager.newGroup') }}
            </UButton>
        </Teleport>

        <div class="mb-4">
            <UInput
                v-model="searchQuery"
                icon="i-heroicons-magnifying-glass"
                :placeholder="$t('groupsManager.searchPlaceholder')"
                class="w-full sm:max-w-xs"
            />
        </div>

        <!-- Table card -->
        <div class="bow-table-card">
            <div class="overflow-x-auto">
                <table class="bow-table">
                    <thead v-if="isLoading || filteredGroups.length">
                        <tr>
                            <th>{{ $t('groupsManager.colName') }}</th>
                            <th>{{ $t('groupsManager.colDescription') }}</th>
                            <th>{{ $t('groupsManager.colRoles') }}</th>
                            <th>{{ $t('groupsManager.colMembers') }}</th>
                            <th v-if="showQuotaColumn">{{ $t('quotaPolicies.colQuota') }}</th>
                            <th>{{ $t('groupsManager.colSource') }}</th>
                            <th v-if="canManageAll" class="text-end"><span class="sr-only">{{ $t('groupsManager.colActions') }}</span></th>
                        </tr>
                    </thead>
                    <tbody>
                        <!-- Loading state -->
                        <tr v-if="isLoading" class="bow-table-static">
                            <td :colspan="groupsColspan" class="text-center">
                                <div class="flex items-center justify-center text-ink-muted">
                                    <Spinner class="w-4 h-4 me-2" />
                                    <span class="text-sm">{{ $t('groupsManager.loading') }}</span>
                                </div>
                            </td>
                        </tr>
                        <template v-else>
                            <tr
                                v-for="group in filteredGroups"
                                :key="group.id"
                                class="cursor-pointer"
                                :data-testid="`group-row-${group.name}`"
                                @click="openGroup(group)"
                            >
                                <td class="whitespace-nowrap">
                                    <div class="flex items-center gap-2">
                                        <span class="flex items-center justify-center w-7 h-7 rounded-md bg-surface-muted text-ink-muted shrink-0">
                                            <Icon name="heroicons:user-group" class="h-4 w-4" />
                                        </span>
                                        <span class="bow-cell-primary">{{ group.name }}</span>
                                        <UBadge
                                            v-if="!canManageAll && isManagerOf(group)"
                                            size="xs"
                                            color="blue"
                                            variant="subtle"
                                        >
                                            {{ $t('groupsManager.youManage') }}
                                        </UBadge>
                                        <!-- A synced group whose directory name couldn't be read is
                                             shown by a truncated placeholder, so expose the full
                                             external id here — it's the only handle an admin has to
                                             match the row against the directory. -->
                                        <UBadge v-if="group.external_provider" size="xs" color="gray" :title="group.external_id || undefined">
                                            {{ group.external_provider }}
                                        </UBadge>
                                    </div>
                                </td>
                                <td class="text-ink-muted">
                                    <span v-if="group.description">{{ group.description }}</span>
                                    <span v-else class="bow-cell-empty">—</span>
                                </td>
                                <td @click.stop="openGroup(group, 'roles')">
                                    <button type="button" class="flex flex-wrap gap-1 items-center" :data-testid="`group-roles-${group.name}`">
                                        <UBadge v-for="r in getGroupRoles(group)" :key="r.id" size="xs" color="gray">
                                            {{ cap(r.name) }}
                                        </UBadge>
                                        <template v-if="getGroupRoles(group).length === 0">
                                            <span v-if="canManageAll" class="inline-flex items-center gap-1 text-xs text-blue-600 dark:text-blue-400 hover:underline">
                                                <Icon name="heroicons:plus" class="h-3.5 w-3.5" />{{ $t('groupsManager.addRole') }}
                                            </span>
                                            <span v-else class="bow-cell-empty">{{ $t('groupsManager.none') }}</span>
                                        </template>
                                    </button>
                                </td>
                                <td class="whitespace-nowrap">
                                    <button
                                        @click.stop="openGroup(group)"
                                        class="text-blue-600 hover:text-blue-700 dark:text-blue-400 dark:hover:text-blue-300 font-medium tabular-nums"
                                    >
                                        {{ group.member_count === 1 ? $t('groupsManager.memberSingular', { n: group.member_count }) : $t('groupsManager.memberPlural', { n: group.member_count }) }}
                                    </button>
                                </td>
                                <td v-if="showQuotaColumn" @click.stop>
                                    <USelectMenu
                                        :model-value="getDirectQuotaId('group', group.id)"
                                        :options="quotaSelectOptions"
                                        value-attribute="value"
                                        option-attribute="label"
                                        size="sm"
                                        variant="none"
                                        :ui="inlineSelectUi"
                                        :ui-menu="{ width: 'w-48' }"
                                        :popper="{ placement: 'bottom-start', strategy: 'fixed' }"
                                        @update:model-value="updatePrincipalQuota('group', group.id, $event)"
                                    >
                                        <template #label>
                                            <span class="flex gap-1 items-center">
                                                <UBadge
                                                    v-for="policy in getGroupQuotaPolicies(group).slice(0, 1)"
                                                    :key="policy.id"
                                                    size="xs"
                                                    class="whitespace-nowrap"
                                                    color="blue"
                                                    variant="subtle"
                                                >
                                                    {{ policy.name }}
                                                </UBadge>
                                                <span v-if="getGroupQuotaPolicies(group).length === 0" class="bow-cell-empty">{{ $t('quotaPolicies.unlimited') }}</span>
                                            </span>
                                        </template>
                                        <template #option="{ option }">
                                            <span class="text-sm">{{ option.label }}</span>
                                        </template>
                                    </USelectMenu>
                                </td>
                                <td class="whitespace-nowrap">
                                    <UBadge v-if="group.external_provider" size="xs" color="blue" variant="subtle">
                                        {{ group.external_provider }}
                                    </UBadge>
                                    <span v-else class="bow-cell-empty">{{ $t('groupsManager.manual') }}</span>
                                </td>
                                <td v-if="canManageAll" class="whitespace-nowrap text-end" @click.stop>
                                    <div class="bow-row-actions inline-flex gap-1">
                                        <UButton
                                            v-if="!isScimManaged(group)"
                                            color="gray"
                                            variant="ghost"
                                            size="xs"
                                            icon="i-heroicons-pencil-square"
                                            :aria-label="$t('common.edit')"
                                            @click="openGroup(group, 'details')"
                                        />
                                        <UButton
                                            v-if="!group.external_provider"
                                            variant="ghost"
                                            size="xs"
                                            color="red"
                                            icon="i-heroicons-trash"
                                            :aria-label="$t('common.delete')"
                                            @click="deleteGroup(group)"
                                        />
                                    </div>
                                </td>
                            </tr>
                            <!-- Empty state -->
                            <tr v-if="filteredGroups.length === 0" class="bow-table-static">
                                <td :colspan="groupsColspan">
                                    <SettingsEmpty
                                        icon="i-heroicons-user-group"
                                        :title="$t('groupsManager.noGroupsFound')"
                                        :description="canManageAll ? $t('groupsManager.noGroupsHint') : $t('groupsManager.noManagedGroupsHint')"
                                    />
                                </td>
                            </tr>
                        </template>
                    </tbody>
                </table>
            </div>
        </div>

        <!-- Create Modal -->
        <UModal v-model="showFormModal">
            <div class="p-6 relative">
                <button @click="showFormModal = false" class="absolute top-4 end-4 text-ink-muted hover:text-gray-700 dark:hover:text-gray-300 outline-none">
                    <Icon name="heroicons:x-mark" class="w-5 h-5" />
                </button>
                <h3 class="text-lg font-semibold">
                    {{ $t('groupsManager.createGroup') }}
                </h3>
                <p class="text-sm text-ink-muted">{{ $t('groupsManager.createNewGroupHint') }}</p>
                <hr class="my-4" />

                <form @submit.prevent="createGroup" class="space-y-4">
                    <div class="flex flex-col">
                        <label class="text-sm font-medium text-ink-2 mb-2">{{ $t('groupsManager.nameLabel') }}</label>
                        <UInput v-model="form.name" :placeholder="$t('groupsManager.namePlaceholder')" required />
                    </div>

                    <div class="flex flex-col">
                        <label class="text-sm font-medium text-ink-2 mb-2">{{ $t('groupsManager.descriptionLabel') }}</label>
                        <UInput v-model="form.description" :placeholder="$t('groupsManager.descriptionPlaceholder')" />
                    </div>

                    <div class="flex justify-end space-x-2 pt-4">
                        <UButton variant="ghost" type="button" @click="showFormModal = false">
                            {{ $t('groupsManager.cancel') }}
                        </UButton>
                        <UButton type="submit" color="blue" :loading="saving" :disabled="!form.name.trim()">
                            {{ $t('groupsManager.create') }}
                        </UButton>
                    </div>
                </form>
            </div>
        </UModal>

        <!-- One group: members, roles and details in one place -->
        <UModal v-model="showGroupModal" :ui="{ width: 'sm:max-w-xl' }">
            <div class="p-6 relative" data-testid="group-modal">
                <button @click="showGroupModal = false" :aria-label="$t('common.close')" class="absolute top-4 end-4 text-ink-muted hover:text-ink outline-none">
                    <Icon name="heroicons:x-mark" class="w-5 h-5" />
                </button>
                <div class="pe-8">
                    <h3 class="text-lg font-semibold" v-text-dir>{{ selectedGroup?.name }}</h3>
                </div>
                <p v-if="selectedGroup?.description" class="text-sm text-ink-muted" v-text-dir>{{ selectedGroup.description }}</p>

                <div class="flex gap-5 mt-4 mb-4 border-b border-line" role="tablist">
                    <button
                        v-for="tab in groupTabs"
                        :key="tab.key"
                        type="button"
                        role="tab"
                        :aria-selected="groupTab === tab.key"
                        class="-mb-px pb-2 text-sm border-b-2 transition-colors"
                        :class="groupTab === tab.key ? 'border-blue-500 text-ink font-medium' : 'border-transparent text-ink-muted hover:text-ink'"
                        :data-testid="`group-tab-${tab.key}`"
                        @click="groupTab = tab.key"
                    >
                        {{ tab.label }}
                        <span v-if="tab.count" class="ms-1 text-xs text-ink-muted">{{ tab.count }}</span>
                    </button>
                </div>

                <!-- Fixed height so switching tabs never jumps -->
                <div class="h-[26rem] overflow-y-auto">
                <!-- Roles -->
                <div v-if="groupTab === 'roles' && selectedGroup" data-testid="group-roles-panel">
                    <p class="text-sm text-ink-muted mb-4">{{ $t('groupsManager.rolesHint') }}</p>
                    <div v-if="canManageAll" class="flex gap-2 mb-4">
                        <USelectMenu
                            v-model="roleToAdd"
                            :options="addableRoles"
                            option-attribute="label"
                            value-attribute="id"
                            searchable
                            :placeholder="$t('groupsManager.addRolePlaceholder')"
                            class="flex-1 min-w-0"
                            size="sm"
                            data-testid="group-role-picker"
                        />
                        <UButton color="blue" size="sm" :disabled="!roleToAdd" :loading="roleBusy === 'add'" data-testid="group-role-add" @click="addRole">
                            {{ $t('groupsManager.add') }}
                        </UButton>
                    </div>
                    <p v-if="!selectedGroupRoles.length" class="mt-10 text-center text-sm text-ink-muted">{{ $t('groupsManager.noRoles') }}</p>
                    <ul v-else class="border border-line rounded-lg divide-y divide-line">
                        <li v-for="{ assignment, role } in selectedGroupRoles" :key="assignment.id" class="flex items-center gap-3 px-4 py-3" data-testid="group-role-row">
                            <div class="flex-1 min-w-0">
                                <div class="text-sm font-medium text-ink truncate" v-text-dir>{{ cap(role.name) }}</div>
                                <div class="text-xs text-ink-muted truncate">
                                    <span v-if="role.description" v-text-dir>{{ role.description }}</span>
                                    <span v-if="role.description && roleMeta(role)"> · </span>{{ roleMeta(role) }}
                                </div>
                            </div>
                            <UButton
                                v-if="canOpenRoles"
                                variant="ghost" color="gray" size="xs"
                                :to="{ path: '/settings/members', query: { tab: 'roles', role: role.id } }"
                            >
                                {{ $t('groupsManager.viewRole') }}
                            </UButton>
                            <UButton
                                v-if="canManageAll"
                                variant="ghost" color="red" size="xs" icon="i-heroicons-x-mark"
                                :aria-label="$t('groupsManager.removeRole', { role: role.name })"
                                :title="$t('groupsManager.removeRole', { role: role.name })"
                                :loading="roleBusy === assignment.id"
                                @click="removeRole(assignment, role)"
                            />
                        </li>
                    </ul>
                </div>

                <!-- Details -->
                <form v-else-if="groupTab === 'details'" class="space-y-4 px-px" @submit.prevent="saveDetails">
                    <div class="flex flex-col">
                        <label for="group-name" class="text-sm font-medium text-ink-2 mb-2">{{ $t('groupsManager.nameLabel') }}</label>
                        <UInput id="group-name" v-model="details.name" :placeholder="$t('groupsManager.namePlaceholder')" required />
                    </div>
                    <div class="flex flex-col">
                        <label for="group-description" class="text-sm font-medium text-ink-2 mb-2">{{ $t('groupsManager.descriptionLabel') }}</label>
                        <UInput id="group-description" v-model="details.description" :placeholder="$t('groupsManager.descriptionPlaceholder')" />
                    </div>
                    <div class="flex justify-end">
                        <UButton type="submit" color="blue" :loading="saving" :disabled="!detailsChanged || !details.name.trim()">{{ $t('groupsManager.save') }}</UButton>
                    </div>
                </form>

                <!-- Members -->
                <template v-else>
                <p class="text-sm text-ink-muted mb-4">
                    {{ membersHint }}
                </p>

                <!-- The group's default models: an LLM admin, or this group's manager -->
                <GroupModelDefaults v-if="selectedGroup && canSetGroupModels" :group-id="selectedGroup.id" />

                <!-- Add member -->
                <div v-if="canEditMembers" class="flex gap-2 mb-4">
                    <USelectMenu
                        v-model="memberToAdd"
                        :options="addableMemberOptions"
                        option-attribute="label"
                        value-attribute="value"
                        searchable
                        :placeholder="$t('groupsManager.addMemberPlaceholder')"
                        class="flex-1"
                        size="sm"
                    />
                    <UButton
                        color="blue"
                        size="sm"
                        :disabled="!memberToAdd"
                        @click="addMember"
                    >
                        {{ $t('groupsManager.add') }}
                    </UButton>
                </div>

                <!-- Member list -->
                <div class="border rounded-lg divide-y divide-line">
                    <div v-if="groupMembersLoading" class="px-4 py-8 text-center text-ink-muted text-sm">
                        <Spinner class="w-4 h-4 me-2 inline" />
                        {{ $t('groupsManager.loading') }}
                    </div>
                    <div
                        v-else-if="groupMembers.length === 0"
                        class="px-4 py-8 text-center text-ink-muted text-sm"
                    >
                        {{ $t('groupsManager.noMembers') }}
                    </div>
                    <div
                        v-for="member in groupMembers"
                        :key="member.user_id || member.membership_id"
                        data-testid="group-member-row"
                        class="flex items-center justify-between px-4 py-3"
                    >
                        <div class="flex items-center gap-3">
                            <div class="h-8 w-8 rounded-full bg-gray-200 dark:bg-gray-700 flex items-center justify-center">
                                <span class="text-ink-muted text-sm font-medium">
                                    {{ (member.user_name || member.user_email || '?')[0].toUpperCase() }}
                                </span>
                            </div>
                            <div>
                                <div class="text-sm font-medium text-ink flex items-center gap-2">
                                    {{ member.user_name || member.user_email || $t('groupsManager.unknown') }}
                                    <UBadge v-if="member.pending" size="xs" color="yellow" variant="subtle">{{ $t('settings.members.statusPending') }}</UBadge>
                                    <UBadge v-if="member.is_manager" size="xs" color="blue" variant="subtle">{{ $t('groupsManager.managerBadge') }}</UBadge>
                                </div>
                                <div class="text-xs text-ink-muted">{{ member.user_email }}</div>
                            </div>
                        </div>
                        <div class="flex items-center gap-1 shrink-0">
                            <UButton
                                v-if="canPromote(member)"
                                variant="ghost"
                                size="xs"
                                color="gray"
                                icon="i-heroicons-shield-check"
                                :label="$t('groupsManager.makeManager')"
                                @click="setManager(member, true)"
                            />
                            <UButton
                                v-if="canDemote(member)"
                                variant="ghost"
                                size="xs"
                                color="gray"
                                :label="$t('groupsManager.removeManager')"
                                @click="setManager(member, false)"
                            />
                            <UButton
                                v-if="canRemove(member)"
                                variant="ghost"
                                size="xs"
                                color="red"
                                icon="i-heroicons-x-mark"
                                :aria-label="$t('groupsManager.removeMember')"
                                :title="$t('groupsManager.removeMember')"
                                @click="removeMember(member.user_id || member.membership_id || '')"
                            />
                        </div>
                    </div>
                </div>
                </template>
                </div>
            </div>
        </UModal>
    </div>
</template>

<script setup lang="ts">
import SettingsEmpty from '~/components/settings/SettingsEmpty.vue'
import Spinner from '@/components/Spinner.vue'
import { useCan } from '~/composables/usePermissions'
import { useI18n } from 'vue-i18n'
import { useEnterprise } from '~/ee/composables/useEnterprise'
import { useErrorMessage } from '~/composables/useErrorMessage'
import { countRoleOnlyThroughGroup, useRoleAssignments, type RoleAssignmentRow } from '~/composables/useRoleAssignments'
import { roleSummary } from '~/utils/roleSummary'

const { t } = useI18n()
const { getErrorMessage } = useErrorMessage()

interface GroupData {
    id: string
    name: string
    description?: string
    external_id?: string
    external_provider?: string
    member_count: number
    manager_user_ids?: string[]
    member_user_ids?: string[]
    member_membership_ids?: string[]
}

interface GroupMember {
    user_id?: string
    membership_id?: string
    user_name?: string
    user_email?: string
    pending?: boolean
    is_manager?: boolean
}

interface OrgMember {
    id: string
    user_id?: string
    user?: { id: string; name?: string; email: string }
    email?: string
}

const props = defineProps<{
    organization: { id: string; name?: string }
}>()

const organizationId = props.organization.id
const toast = useToast()

interface RoleInfo {
    id: string
    name: string
    label?: string
    description?: string
    permissions?: string[]
    resource_grants?: { resource_type: string }[]
}

// Capitalize role names for display so they read consistently (Admin/Member).
function cap(name?: string): string {
    if (!name) return ''
    return name.charAt(0).toUpperCase() + name.slice(1)
}

// In-table selects render as plain badges, not form fields: borderless, a
// subtle hover background, content width, and a muted chevron.
const inlineSelectUi = {
    // -ms-1.5 cancels the start padding so the value lines up with its column
    // header; the hover fill still extends past it.
    base: 'group relative inline-flex w-fit items-center gap-1 -ms-1.5 text-left cursor-pointer rounded-md transition-colors hover:bg-surface-muted focus:outline-none',
    padding: { sm: 'ps-1.5 pe-5 py-1' },
    trailing: { padding: { sm: 'pe-1' } },
    icon: { base: 'text-ink-subtle opacity-0 group-hover:opacity-100 transition-opacity', size: { sm: 'h-3.5 w-3.5' } },
}

interface UsagePolicySummary {
    id: string
    name: string
    enabled: boolean
    assignments: UsagePolicyAssignment[]
}

interface UsagePolicyAssignment {
    principal_type: 'user' | 'group' | 'role'
    principal_id: string
}

// State
const groups = ref<GroupData[]>([])
const usagePolicies = ref<UsagePolicySummary[]>([])
const isLoading = ref(true)
const searchQuery = ref('')
const showFormModal = ref(false)
const saving = ref(false)
const form = reactive({ name: '', description: '' })
const availableRoles = ref<RoleInfo[]>([])
const groupRoleAssignments = ref<Record<string, RoleAssignmentRow[]>>({})
const { hasFeature } = useEnterprise()
const showQuotaColumn = computed(() => hasFeature('usage_limits') && useCan('manage_settings'))
const groupsColspan = computed(() => 5 + (showQuotaColumn.value ? 1 : 0) + (canManageAll.value ? 1 : 0))

// Two ways to administer a group's membership: org-wide `manage_members`
// (every group, plus create/edit/delete, roles), or being a manager of that
// one group (members only). The backend enforces both; this only decides what
// to offer.
const { data: authUser, getSession } = useAuth()
// fetchPermissions.client.ts re-resolves permissions whenever the session changes.
const refreshPermissions = () => getSession({ force: true } as any).catch(() => {})
const myUserId = computed(() => (authUser.value as any)?.id as string | undefined)
const canManageAll = computed(() => useCan('manage_members'))
function isManagerOf(group: GroupData | null): boolean {
    return !!group && useCan('manage_members', { type: 'group', id: group.id })
}
function canAdminister(group: GroupData | null): boolean {
    return canManageAll.value || isManagerOf(group)
}

// Group modal state
const showGroupModal = ref(false)
const selectedGroup = ref<GroupData | null>(null)

// Who may pick this group's default models: an org LLM admin, or a manager of
// this group (the backend limits a manager to models the group can already use).
const canSetGroupModels = computed(() =>
    hasFeature('llm_access_control') && (useCan('manage_llm') || isManagerOf(selectedGroup.value))
)

// A SCIM-pushed group's name and members belong to the identity provider; the
// API refuses hand edits (409 group.managed_by_scim), so don't offer them.
// Roles and quotas on the group stay editable here.
function isScimManaged(group: GroupData | null): boolean {
    return group?.external_provider === 'scim'
}
// Org admins keep today's rule (only SCIM groups are locked). Group managers
// never touch an imported group — it has no managers.
const canEditMembers = computed(() => {
    const g = selectedGroup.value
    if (!g) return false
    if (canManageAll.value) return !isScimManaged(g)
    return isManagerOf(g) && !g.external_provider
})
const membersHint = computed(() => {
    const g = selectedGroup.value
    if (isScimManaged(g)) return t('groupsManager.managedByScimHint')
    if (!canManageAll.value && g?.external_provider) return t('groupsManager.managedExternallyHint')
    if (!canManageAll.value && isManagerOf(g)) return t('groupsManager.managerHint')
    return t('groupsManager.manageMembersHint')
})
function canPromote(member: GroupMember): boolean {
    const g = selectedGroup.value
    return !!g && !g.external_provider && canAdminister(g) && !!member.user_id && !member.pending && !member.is_manager
}
function canDemote(member: GroupMember): boolean {
    return canManageAll.value && !!member.is_manager
}
function canRemove(member: GroupMember): boolean {
    if (!canEditMembers.value) return false
    // Managers can leave, but only an org admin removes another manager.
    return canManageAll.value || !member.is_manager || member.user_id === myUserId.value
}
const groupMembers = ref<GroupMember[]>([])

type GroupTab = 'members' | 'roles' | 'details'
const groupTab = ref<GroupTab>('members')
const { fetchAssignments, assignRole, unassignRole } = useRoleAssignments(organizationId)
const knownPermissions = ref<Set<string>>(new Set())
const roleToAdd = ref<string | undefined>()
const roleBusy = ref<string | null>(null)
const canOpenRoles = computed(() => useCan('manage_roles'))
const canEditDetails = computed(() => canManageAll.value && !isScimManaged(selectedGroup.value))

const selectedGroupRoles = computed(() => (groupRoleAssignments.value[selectedGroup.value?.id || ''] || [])
    .map(assignment => ({
        assignment,
        role: (availableRoles.value.find(r => r.id === assignment.role_id) || assignment.role) as RoleInfo,
    }))
    .filter(r => r.role))
const addableRoles = computed(() => {
    const held = new Set(selectedGroupRoles.value.map(r => r.role.id))
    return availableRoles.value.filter(r => !held.has(r.id))
})
const groupTabs = computed(() => [
    { key: 'members' as const, label: t('groupsManager.colMembers'), count: groupMembers.value.length },
    { key: 'roles' as const, label: t('groupsManager.colRoles'), count: selectedGroupRoles.value.length },
    ...(canEditDetails.value ? [{ key: 'details' as const, label: t('groupsManager.details'), count: 0 }] : []),
])

const details = reactive({ name: '', description: '' })
const detailsChanged = computed(() => !!details.name.trim() && (
    details.name !== selectedGroup.value?.name || details.description !== (selectedGroup.value?.description || '')))
const groupMembersLoading = ref(false)
const memberToAdd = ref<string | null>(null)
const orgMembers = ref<OrgMember[]>([])

const visibleGroups = computed(() =>
    canManageAll.value ? groups.value : groups.value.filter(g => isManagerOf(g))
)
const filteredGroups = computed(() => {
    const query = searchQuery.value.toLowerCase()
    if (!query) return visibleGroups.value
    return visibleGroups.value.filter(g =>
        g.name.toLowerCase().includes(query) ||
        (g.description || '').toLowerCase().includes(query)
    )
})

const addableMemberOptions = computed(() => {
    // Already-in-group principals, by composite "user:<id>" / "membership:<id>".
    const existing = new Set(
        groupMembers.value.map(m => m.user_id ? `user:${m.user_id}` : `membership:${m.membership_id}`)
    )
    return orgMembers.value
        .map(m => {
            const userId = m.user_id || m.user?.id
            // Registered members → user principal; pending invites → membership principal.
            const value = userId ? `user:${userId}` : `membership:${m.id}`
            return {
                value,
                label: m.user?.name || m.user?.email || m.email || t('groupsManager.unknown'),
                pending: !userId,
            }
        })
        .filter(opt => !existing.has(opt.value))
})

const quotaSelectOptions = computed(() => [
    { value: null, label: t('quotaPolicies.noDirectQuota') },
    ...usagePolicies.value
        .filter(policy => policy.enabled)
        .map(policy => ({ value: policy.id, label: policy.name })),
])

function getGroupRoles(group: GroupData): RoleInfo[] {
    return (groupRoleAssignments.value[group.id] || [])
        .map(a => availableRoles.value.find(r => r.id === a.role_id) || a.role)
        .filter(Boolean) as RoleInfo[]
}

function getGroupQuotaPolicies(group: GroupData): UsagePolicySummary[] {
    if (!showQuotaColumn.value) return []
    return getPrincipalQuotaPolicies('group', group.id)
}

function getPrincipalQuotaPolicies(principalType: UsagePolicyAssignment['principal_type'], principalId: string): UsagePolicySummary[] {
    return usagePolicies.value.filter(policy =>
        policy.enabled &&
        policy.assignments?.some(assignment =>
            assignment.principal_type === principalType &&
            assignment.principal_id === principalId
        )
    )
}

function getDirectQuotaId(principalType: UsagePolicyAssignment['principal_type'], principalId: string): string | null {
    return getPrincipalQuotaPolicies(principalType, principalId)[0]?.id || null
}

function applyLocalQuotaAssignment(principalType: UsagePolicyAssignment['principal_type'], principalId: string, policyId: string | null) {
    usagePolicies.value = usagePolicies.value.map(policy => {
        const assignments = (policy.assignments || []).filter(
            assignment => assignment.principal_type !== principalType || assignment.principal_id !== principalId
        )
        if (policyId && policy.id === policyId) {
            assignments.push({ principal_type: principalType, principal_id: principalId })
        }
        return { ...policy, assignments }
    })
}

async function updatePrincipalQuota(principalType: UsagePolicyAssignment['principal_type'], principalId: string, policyId: string | null) {
    try {
        const { error } = await useMyFetch(`/organizations/${organizationId}/usage-policy-assignments/principal`, {
            method: 'PUT',
            body: {
                principal_type: principalType,
                principal_id: principalId,
                policy_id: policyId,
            },
        })
        if (error.value) {
            toast.add({ title: error.value.data?.detail || t('quotaPolicies.failedToSave'), color: 'red' })
            return
        }
        applyLocalQuotaAssignment(principalType, principalId, policyId)
        toast.add({ title: t('quotaPolicies.toastAssignmentUpdated'), color: 'green' })
    } catch (e: any) {
        const detail = e?.data?.detail || e?.message || t('quotaPolicies.failedToSave')
        toast.add({ title: detail, color: 'red' })
    }
}

async function loadAvailableRoles() {
    try {
        const { data } = await useMyFetch(`/organizations/${organizationId}/roles`)
        if (data.value) {
            availableRoles.value = (data.value as any[]).map(r => ({ ...r, label: cap(r.name) }))
        }
    } catch (e) {
        // Roles endpoint may not be available
    }
}

async function loadGroupRoleAssignments() {
    try {
        const map: Record<string, RoleAssignmentRow[]> = {}
        for (const assignment of await fetchAssignments({ principal_type: 'group' })) {
            (map[assignment.principal_id] ||= []).push(assignment)
        }
        groupRoleAssignments.value = map
    } catch (e) {
        // Non-fatal
    }
}

// The permissions the role editor lists, for the roles' one-line summaries.
async function loadKnownPermissions() {
    const { data } = await useMyFetch('/permissions/registry')
    knownPermissions.value = new Set(Object.values((data.value as any)?.categories || {}).flat() as string[])
}
const roleMeta = (role: RoleInfo) => (knownPermissions.value.size ? roleSummary(role, knownPermissions.value, t) : '')

async function loadUsagePolicies() {
    if (!showQuotaColumn.value) return
    try {
        const { data } = await useMyFetch(`/organizations/${organizationId}/usage-policies`)
        usagePolicies.value = (data.value || []) as UsagePolicySummary[]
    } catch (e) {
        usagePolicies.value = []
    }
}

// Runs one role change and always re-reads the real state after it.
async function changeRoles(key: string, action: () => Promise<void>) {
    roleBusy.value = key
    try {
        await action()
        toast.add({ title: t('groupsManager.toastRolesUpdated'), color: 'green' })
    } catch (e) {
        // e.g. a role carrying permissions the caller doesn't hold
        toast.add({ title: getErrorMessage(e, t('groupsManager.failedToUpdateRoles')), color: 'red' })
    } finally {
        await loadGroupRoleAssignments()
        roleBusy.value = null
    }
}

async function addRole() {
    const group = selectedGroup.value
    const roleId = roleToAdd.value
    if (!group || !roleId) return
    await changeRoles('add', async () => {
        await assignRole(roleId, 'group', group.id)
        roleToAdd.value = undefined
    })
}

async function removeRole(assignment: RoleAssignmentRow, role: RoleInfo) {
    const group = selectedGroup.value
    if (!group) return
    await loadGroups()
    let n = group.member_count
    try {
        // Members who hold the role themselves or through another group keep it.
        const current = groups.value.find(g => g.id === group.id) || group
        n = countRoleOnlyThroughGroup(role.id, current, await fetchAssignments(), groups.value)
    } catch {
        // Fall back to the whole group: better to over-warn than not to ask.
    }
    if (n && !confirm(t('groupsManager.confirmRemoveRole', { role: cap(role.name), group: group.name, n }))) return
    await changeRoles(assignment.id, () => unassignRole(assignment.id))
}

async function loadGroups() {
    try {
        const { data } = await useMyFetch(`/organizations/${organizationId}/groups`)
        if (data.value) {
            groups.value = data.value as GroupData[]
        }
    } catch (e) {
        // Groups endpoint may not be available
    } finally {
        isLoading.value = false
    }
}

async function loadOrgMembers() {
    try {
        const { data } = await useMyFetch(`/organizations/${organizationId}/members`)
        if (data.value) {
            orgMembers.value = data.value as OrgMember[]
        }
    } catch (e) {
        // Non-fatal
    }
}

function openCreateModal() {
    form.name = ''
    form.description = ''
    showFormModal.value = true
}

async function createGroup() {
    saving.value = true
    try {
        const { data, error } = await useMyFetch(`/organizations/${organizationId}/groups`, {
            method: 'POST',
            body: { name: form.name, description: form.description || null },
        })
        if (error.value) {
            toast.add({ title: getErrorMessage(error.value, t('groupsManager.failedToCreate')), color: 'red' })
            return
        }
        toast.add({ title: t('groupsManager.toastCreated'), color: 'green' })
        showFormModal.value = false
        await loadGroups()
        // An empty group does nothing yet: go on to its members and roles.
        const created = groups.value.find(g => g.id === (data.value as any)?.id)
        if (created) openGroup(created)
    } finally {
        saving.value = false
    }
}

async function saveDetails() {
    const group = selectedGroup.value
    if (!group || !detailsChanged.value) return
    saving.value = true
    try {
        const { error } = await useMyFetch(`/organizations/${organizationId}/groups/${group.id}`, {
            method: 'PUT',
            body: { name: details.name, description: details.description || null },
        })
        if (error.value) {
            toast.add({ title: getErrorMessage(error.value, t('groupsManager.failedToUpdate')), color: 'red' })
            return
        }
        toast.add({ title: t('groupsManager.toastUpdated'), color: 'green' })
        await loadGroups()
        selectedGroup.value = groups.value.find(g => g.id === group.id) || group
    } finally {
        saving.value = false
    }
}

async function deleteGroup(group: GroupData) {
    if (!confirm(t('groupsManager.confirmDelete', { name: group.name }))) return
    try {
        const { error } = await useMyFetch(`/organizations/${organizationId}/groups/${group.id}`, {
            method: 'DELETE',
        })
        if (error.value) {
            toast.add({ title: error.value.data?.detail || t('groupsManager.failedToDelete'), color: 'red' })
            return
        }
        toast.add({ title: t('groupsManager.toastDeleted'), color: 'green' })
        await loadGroups()
    } catch (e: any) {
        const detail = e?.data?.detail || e?.message || t('groupsManager.failedToDelete')
        toast.add({ title: detail, color: 'red' })
    }
}

function openGroup(group: GroupData, tab: GroupTab = 'members') {
    groupTab.value = tab
    roleToAdd.value = undefined
    details.name = group.name
    details.description = group.description || ''
    groupMembers.value = []
    showGroupModal.value = true
    return loadMembers(group)
}

async function loadMembers(group: GroupData) {
    selectedGroup.value = group
    groupMembersLoading.value = true
    memberToAdd.value = null

    try {
        const [membersResult] = await Promise.all([
            useMyFetch(`/organizations/${organizationId}/groups/${group.id}/members`),
            orgMembers.value.length === 0 ? loadOrgMembers() : Promise.resolve(),
        ])
        if (selectedGroup.value?.id !== group.id) return // another group was opened meanwhile
        if (membersResult.data.value) {
            groupMembers.value = membersResult.data.value as GroupMember[]
        }
    } catch (e) {
        groupMembers.value = []
    } finally {
        groupMembersLoading.value = false
    }
}

async function addMember() {
    if (!memberToAdd.value || !selectedGroup.value) return
    try {
        // memberToAdd is a composite "user:<id>" / "membership:<id>" value.
        const [kind, id] = memberToAdd.value.split(':')
        const body = kind === 'membership' ? { membership_id: id } : { user_id: id }
        const { error } = await useMyFetch(`/organizations/${organizationId}/groups/${selectedGroup.value.id}/members`, {
            method: 'POST',
            body,
        })
        if (error.value) {
            toast.add({ title: getErrorMessage(error.value, t('groupsManager.failedToAddMember')), color: 'red' })
            return
        }
        toast.add({ title: t('groupsManager.toastMemberAdded'), color: 'green' })
        memberToAdd.value = null
        // Reload group members and group list (for count update)
        await Promise.all([
            loadMembers(selectedGroup.value),
            loadGroups(),
        ])
    } catch (e: any) {
        const detail = e?.data?.detail || e?.message || t('groupsManager.failedToAddMember')
        toast.add({ title: detail, color: 'red' })
    }
}

async function removeMember(userId: string) {
    if (!selectedGroup.value) return
    try {
        const group = selectedGroup.value
        const { error } = await useMyFetch(`/organizations/${organizationId}/groups/${group.id}/members/${userId}`, {
            method: 'DELETE',
        })
        if (error.value) {
            toast.add({ title: getErrorMessage(error.value, t('groupsManager.failedToRemoveMember')), color: 'red' })
            return
        }
        toast.add({ title: t('groupsManager.toastMemberRemoved'), color: 'green' })
        if (userId === myUserId.value && !canManageAll.value) {
            // Leaving a group you managed ends the role: refresh what this
            // session may do, and close a dialog that no longer applies.
            showGroupModal.value = false
            await refreshPermissions()
            await loadGroups()
            return
        }
        await Promise.all([
            loadMembers(group),
            loadGroups(),
        ])
    } catch (e: any) {
        const detail = e?.data?.detail || e?.message || t('groupsManager.failedToRemoveMember')
        toast.add({ title: detail, color: 'red' })
    }
}

async function setManager(member: GroupMember, makeManager: boolean) {
    const group = selectedGroup.value
    if (!group || !member.user_id) return
    const { error } = await useMyFetch(`/organizations/${organizationId}/groups/${group.id}/managers/${member.user_id}`, {
        method: makeManager ? 'PUT' : 'DELETE',
    })
    if (error.value) {
        toast.add({ title: getErrorMessage(error.value, t('groupsManager.failedToUpdateManager')), color: 'red' })
        return
    }
    toast.add({
        title: makeManager ? t('groupsManager.toastManagerAdded') : t('groupsManager.toastManagerRemoved'),
        color: 'green',
    })
    await Promise.all([loadMembers(group), loadGroups()])
}

const route = useRoute()

onMounted(async () => {
    await Promise.all([loadGroups(), loadAvailableRoles(), loadGroupRoleAssignments(), loadUsagePolicies(), loadKnownPermissions()])
    // ?group=<id>: linked from a role's "Assigned to".
    const linked = visibleGroups.value.find(g => g.id === route.query.group)
    if (linked) openGroup(linked, 'members')
})

watch(showQuotaColumn, (enabled) => {
    if (enabled && usagePolicies.value.length === 0) {
        loadUsagePolicies()
    }
})
</script>
