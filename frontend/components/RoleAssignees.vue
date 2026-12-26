<template>
    <!-- Who has a role. Adding and removing apply at once: this is the role's
         assignments, not part of the role form's Save. -->
    <div class="py-4" data-testid="role-assignees">
        <div class="flex gap-2">
            <USelectMenu
                v-model="picked"
                :options="options"
                option-attribute="label"
                value-attribute="value"
                searchable
                :search-attributes="['label', 'email']"
                :searchable-placeholder="$t('rolesManager.assigned.search')"
                :placeholder="$t('rolesManager.assigned.addPlaceholder')"
                class="flex-1 min-w-0"
                data-testid="role-assign-picker"
            >
                <template #option="{ option }">
                    <UIcon :name="option.icon" class="w-4 h-4 text-ink-muted shrink-0" />
                    <span class="truncate">{{ option.label }}</span>
                    <span v-if="option.email && option.email !== option.label" class="truncate text-xs text-ink-muted">{{ option.email }}</span>
                </template>
            </USelectMenu>
            <UButton color="blue" :disabled="!picked" :loading="busy === 'add'" data-testid="role-assign-add" @click="add">
                {{ $t('groupsManager.add') }}
            </UButton>
        </div>
        <p class="mt-2 text-xs text-ink-muted">{{ $t('rolesManager.assigned.hint') }}</p>

        <p v-if="isEmpty" class="mt-10 text-sm text-ink-muted text-center" data-testid="role-assignees-empty">
            {{ $t('rolesManager.assigned.empty') }}
        </p>

        <template v-if="holders.groups.length">
            <h4 class="mt-5 mb-1 text-xs font-medium text-ink-muted">{{ $t('rolesManager.assigned.groups') }}</h4>
            <ul class="divide-y divide-line border-y border-line">
                <li v-for="{ group, assignment } in holders.groups" :key="group.id" class="py-2 flex items-center gap-3" data-testid="role-assignee-group">
                    <UIcon name="i-heroicons-user-group" class="w-4 h-4 text-ink-muted shrink-0" />
                    <div class="flex-1 min-w-0">
                        <div class="text-sm text-ink truncate" v-text-dir>{{ group.name }}</div>
                        <div class="text-xs text-ink-muted">
                            {{ group.member_count === 1 ? $t('groupsManager.memberSingular', { n: 1 }) : $t('groupsManager.memberPlural', { n: group.member_count }) }}
                        </div>
                    </div>
                    <UButton variant="ghost" color="gray" size="xs" :to="groupLink(group)">{{ $t('rolesManager.assigned.manageGroup') }}</UButton>
                    <UButton
                        variant="ghost" color="gray" size="xs" icon="i-heroicons-x-mark"
                        :aria-label="$t('rolesManager.assigned.removeFrom', { name: group.name })"
                        :title="$t('rolesManager.assigned.removeFrom', { name: group.name })"
                        :loading="busy === assignment.id"
                        @click="removeGroup(group, assignment)"
                    />
                </li>
            </ul>
        </template>

        <template v-if="holders.people.length">
            <div class="mt-5 mb-1 flex items-center justify-between gap-3">
                <h4 class="text-xs font-medium text-ink-muted">{{ $t('rolesManager.assigned.people') }}</h4>
                <UInput
                    v-if="holders.people.length > 10"
                    v-model="search"
                    size="xs"
                    icon="i-heroicons-magnifying-glass"
                    :placeholder="$t('rolesManager.assigned.search')"
                />
            </div>
            <ul class="divide-y divide-line border-y border-line">
                <li v-for="person in shownPeople" :key="person.key" class="py-2 flex items-center gap-3" data-testid="role-assignee-person">
                    <UIcon name="i-heroicons-user" class="w-4 h-4 text-ink-muted shrink-0" />
                    <div class="flex-1 min-w-0">
                        <div class="flex items-center gap-2 text-sm text-ink">
                            <span class="truncate" v-text-dir>{{ person.name || $t('groupsManager.unknown') }}</span>
                            <UBadge v-if="person.pending" size="xs" color="yellow" variant="subtle">{{ $t('settings.members.statusPending') }}</UBadge>
                        </div>
                        <div v-if="person.email && person.email !== person.name" class="text-xs text-ink-muted truncate">{{ person.email }}</div>
                    </div>
                    <!-- Both ways: removing the direct one leaves the group's. -->
                    <UBadge v-if="person.assignment && person.via.length" size="xs" color="gray" variant="subtle" class="shrink-0">{{ $t('rolesManager.assigned.direct') }}</UBadge>
                    <!-- Inherited: it can only be taken away in the group. -->
                    <UBadge v-for="group in person.via" :key="group.id" size="xs" color="blue" variant="subtle" class="shrink-0 max-w-[10rem]">
                        <NuxtLink :to="groupLink(group)" class="truncate hover:underline">{{ $t('rolesManager.assigned.via', { name: group.name }) }}</NuxtLink>
                    </UBadge>
                    <UButton
                        v-if="person.assignment"
                        variant="ghost" color="gray" size="xs" icon="i-heroicons-x-mark"
                        :aria-label="$t('rolesManager.assigned.removeFrom', { name: person.name })"
                        :title="$t('rolesManager.assigned.removeFrom', { name: person.name })"
                        :loading="busy === person.assignment.id"
                        @click="removePerson(person)"
                    />
                </li>
            </ul>
            <UButton v-if="matchingPeople.length > limit" class="mt-2" variant="ghost" color="gray" size="xs" @click="limit += PAGE">
                {{ $t('rolesManager.assigned.showMore') }}
            </UButton>
        </template>

        <template v-if="serviceAccounts.length">
            <h4 class="mt-5 mb-1 text-xs font-medium text-ink-muted">{{ $t('rolesManager.assigned.serviceAccounts') }}</h4>
            <ul class="divide-y divide-line border-y border-line">
                <li v-for="account in serviceAccounts" :key="account.id" class="py-2 flex items-center gap-3">
                    <UIcon name="i-heroicons-key" class="w-4 h-4 text-ink-muted shrink-0" />
                    <span class="flex-1 min-w-0 text-sm text-ink truncate" v-text-dir>{{ account.name }}</span>
                </li>
            </ul>
        </template>
    </div>
</template>

<script setup lang="ts">
import { useErrorMessage } from '~/composables/useErrorMessage'
import {
    countRoleOnlyThroughGroup, memberKey, resolveRoleHolders, useRoleAssignments,
    type RoleAssignmentRow, type RoleGroup, type RoleMember, type RolePerson, type RolePrincipalType,
} from '~/composables/useRoleAssignments'

const props = defineProps<{
    organizationId: string
    role: { id: string; name: string }
    // All of the organization's roles: the built-in ones replace each other.
    roles: { id: string; name: string }[]
    assignments: RoleAssignmentRow[]
    groups: RoleGroup[]
    members: RoleMember[]
    serviceAccounts: { id: string; name: string }[]
    // Re-reads the assignments after a change.
    reload: () => Promise<void>
}>()

const { t } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()
const { assignRole, unassignRole } = useRoleAssignments(props.organizationId)
const { data: authUser } = useAuth()

const PAGE = 50
const picked = ref<string | undefined>()
const busy = ref<string | null>(null)
const search = ref('')
const limit = ref(PAGE)
watch(search, () => { limit.value = PAGE })

const holders = computed(() => resolveRoleHolders(props.role.id, props.assignments, props.groups, props.members))
const isEmpty = computed(() => !holders.value.groups.length && !holders.value.people.length && !props.serviceAccounts.length)

const matchingPeople = computed(() => {
    const q = search.value.trim().toLowerCase()
    if (!q) return holders.value.people
    return holders.value.people.filter(p => p.name.toLowerCase().includes(q) || p.email.toLowerCase().includes(q))
})
const shownPeople = computed(() => matchingPeople.value.slice(0, limit.value))

const groupLink = (group: RoleGroup) => ({ path: '/settings/members', query: { tab: 'groups', group: group.id } })

const options = computed(() => {
    const assigned = new Set([
        ...holders.value.groups.map(g => `group:${g.group.id}`),
        ...holders.value.people.filter(p => p.assignment).map(p => p.key),
        // The server refuses changing your own roles.
        `user:${(authUser.value as any)?.id}`,
    ])
    return [
        ...props.groups.map(g => ({ value: `group:${g.id}`, label: g.name, email: '', icon: 'i-heroicons-user-group' })),
        ...props.members.map(m => {
            const email = m.user?.email || m.email || ''
            return { value: memberKey(m), label: m.user?.name || email || t('groupsManager.unknown'), email, icon: 'i-heroicons-user' }
        }),
    ].filter(o => !assigned.has(o.value))
})

async function change(key: string, action: () => Promise<void>) {
    busy.value = key
    try {
        await action()
        toast.add({ title: t('settings.members.rolesUpdated'), color: 'green' })
    } catch (e) {
        toast.add({ title: getErrorMessage(e, t('settings.members.failedToUpdateRoles')), color: 'red' })
    } finally {
        // Also after a failure: part of the change may have been applied.
        await props.reload()
        busy.value = null
    }
}

// Same rule as the Members page: "App user" is the role without the workspace,
// so for a person it and the built-in workspace roles replace each other.
function replacedBy(roleName: string): string[] {
    if (roleName === 'app_user') return ['member', 'admin']
    return roleName === 'member' || roleName === 'admin' ? ['app_user'] : []
}

async function add() {
    if (!picked.value) return
    const [type, id] = picked.value.split(':') as [RolePrincipalType, string]
    await change('add', async () => {
        await assignRole(props.role.id, type, id)
        picked.value = undefined
        if (type === 'group') return
        const names = replacedBy(props.role.name)
        const replaced = new Set(props.roles.filter(r => names.includes(r.name)).map(r => r.id))
        for (const a of props.assignments) {
            if (a.principal_type === type && a.principal_id === id && replaced.has(a.role_id)) await unassignRole(a.id)
        }
    })
}

const removePerson = (person: RolePerson) => change(person.assignment!.id, () => unassignRole(person.assignment!.id))

async function removeGroup(group: RoleGroup, assignment: RoleAssignmentRow) {
    const n = countRoleOnlyThroughGroup(props.role.id, group, props.assignments, props.groups)
    if (n && !confirm(t('groupsManager.confirmRemoveRole', { role: props.role.name, group: group.name, n }))) return
    await change(assignment.id, () => unassignRole(assignment.id))
}
</script>
