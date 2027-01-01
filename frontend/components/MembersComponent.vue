<template>
    <div>
        <!-- Primary actions live in the page header (settings shell). -->
        <Teleport to="#settings-page-actions" defer>
            <UButton
                v-if="useCan('add_organization_members')"
                color="gray"
                icon="i-heroicons-arrow-up-tray"
                @click="openImportModal"
            >
                {{ $t('settings.members.importButton') }}
            </UButton>
            <UButton
                v-if="useCan('add_organization_members')"
                color="blue"
                icon="i-heroicons-plus"
                @click="inviteModalOpen = true"
            >
                {{ $t('settings.members.addMember') }}
            </UButton>
        </Teleport>

        <!-- Toolbar: search + filters on the start side, the org-wide default
             role on the end. -->
        <div class="flex flex-wrap items-center gap-2 mb-4">
            <UInput
                v-model="searchQuery"
                icon="i-heroicons-magnifying-glass"
                :placeholder="$t('settings.members.searchPlaceholder')"
                class="w-full sm:w-72"
            />
            <USelectMenu
                :model-value="statusFilter"
                @update:model-value="statusFilter = $event"
                :options="statusFilterOptions"
                value-attribute="value"
                option-attribute="label"
                class="w-36"
            >
                <template #label>
                    <span class="truncate">{{ selectedStatusLabel }}</span>
                </template>
            </USelectMenu>
            <USelectMenu
                v-if="groups.length > 0"
                :model-value="groupFilter"
                @update:model-value="groupFilter = $event"
                :options="groupFilterOptions"
                value-attribute="value"
                option-attribute="label"
                class="w-44"
            >
                <template #label>
                    <span class="flex items-center gap-1.5 truncate">
                        <Icon name="heroicons:user-group" class="h-4 w-4 text-ink-muted shrink-0" />
                        {{ selectedGroupLabel }}
                    </span>
                </template>
            </USelectMenu>

            <div
                v-if="useCan('full_admin_access') && availableRoles.length"
                class="flex items-center gap-2 ms-auto"
            >
                <span class="text-sm text-ink-muted whitespace-nowrap">{{ $t('settings.members.defaultRoleShort') }}</span>
                <!-- Says which join paths the default covers (all of them). -->
                <UTooltip :text="$t('settings.members.defaultRoleHint')" :popper="{ placement: 'bottom' }" :ui="{ width: 'max-w-xs', base: 'h-auto whitespace-normal' }">
                    <Icon name="heroicons:information-circle" class="h-4 w-4 text-ink-muted" data-testid="default-role-info" />
                </UTooltip>
                <USelectMenu
                    v-model="defaultMemberRole"
                    :options="availableRoles.map(r => r.name)"
                    class="w-36"
                    :loading="defaultRoleSaving"
                    @update:model-value="saveDefaultRole"
                />
            </div>
        </div>

        <!-- Bulk actions bar -->
        <div
            v-if="canBulkActions && selectedIds.length"
            class="flex flex-wrap items-center gap-2 mb-4 px-4 py-2 rounded-lg border border-blue-200 bg-blue-50/60 dark:border-blue-900/60 dark:bg-blue-950/30"
        >
            <span class="text-sm font-medium text-ink">
                {{ selectedIds.length }} {{ $t('settings.members.selected') }}
            </span>
            <div class="flex items-center gap-2 ms-auto">
                <UDropdown
                    v-if="useCan('update_organization_members') && availableRoles.length"
                    :items="[availableRoles.map(r => ({ label: r.label, click: () => askBulkAdd('role', r) }))]"
                    :popper="{ placement: 'bottom-start' }"
                >
                    <UButton color="gray" variant="outline" size="xs" icon="i-heroicons-shield-check" trailing-icon="i-heroicons-chevron-down-20-solid" :loading="bulkBusy">
                        {{ $t('settings.members.bulkAddRole') }}
                    </UButton>
                </UDropdown>
                <UDropdown
                    v-if="canManageGroups && groups.length"
                    :items="[groups.map(g => ({ label: g.name, click: () => askBulkAdd('group', g) }))]"
                    :popper="{ placement: 'bottom-start' }"
                >
                    <UButton color="gray" variant="outline" size="xs" icon="i-heroicons-user-group" trailing-icon="i-heroicons-chevron-down-20-solid" :loading="bulkBusy">
                        {{ $t('settings.members.bulkAddGroup') }}
                    </UButton>
                </UDropdown>
                <UButton
                    v-if="useCan('remove_organization_members')"
                    color="red"
                    variant="outline"
                    size="xs"
                    icon="i-heroicons-trash"
                    :loading="bulkBusy"
                    @click="bulkRemove"
                >
                    {{ $t('settings.members.remove') }}
                </UButton>
                <UButton color="gray" variant="ghost" size="xs" :disabled="bulkBusy" @click="clearSelection">
                    {{ $t('settings.members.bulkClear') }}
                </UButton>
            </div>
        </div>

        <!-- Table card -->
        <div class="bow-table-card">
            <div class="overflow-x-auto">
                <table class="bow-table">
                    <thead v-if="isLoading || filteredMembers.length">
                        <tr>
                            <th v-if="canBulkActions" class="w-8">
                                <UCheckbox
                                    :model-value="headerChecked"
                                    :indeterminate="headerIndeterminate"
                                    @change="toggleSelectAll"
                                />
                            </th>
                            <th>{{ $t('settings.members.colUser') }}</th>
                            <th>{{ $t('settings.members.colRole') }}</th>
                            <th>{{ $t('settings.members.colSeat') }}</th>
                            <th>{{ $t('settings.members.colGroups') }}</th>
                            <th v-if="showQuotaColumn">{{ $t('quotaPolicies.colQuota') }}</th>
                            <th>{{ $t('settings.members.colStatus') }}</th>
                            <th v-if="canManageAttributes">
                                <UTooltip :text="$t('settings.members.colAttributesHint')">
                                    <span>{{ $t('settings.members.colAttributes') }}</span>
                                </UTooltip>
                            </th>
                            <th>{{ $t('settings.members.colNote') }}</th>
                            <th>{{ $t('settings.members.colExternalPlatforms') }}</th>
                            <th>{{ $t('settings.members.colLastLogin') }}</th>
                            <th>{{ $t('settings.members.colLastSeen') }}</th>
                            <th v-if="canMemberActions" class="bow-sticky-end text-end"><span class="sr-only">{{ $t('settings.members.colActions') }}</span></th>
                        </tr>
                    </thead>
                    <tbody>
                        <!-- Loading state -->
                        <tr v-if="isLoading" class="bow-table-static">
                            <td :colspan="membersColspan" class="text-center">
                                <div class="flex items-center justify-center text-ink-muted">
                                    <Spinner class="w-4 h-4 me-2" />
                                    <span class="text-sm">{{ $t('common.loading') }}</span>
                                </div>
                            </td>
                        </tr>
                        <!-- Data rows -->
                        <template v-else>
                            <tr v-for="member in paginatedMembers" :key="member.id" class="group" :class="{ 'bow-row-selected': isSelected(member.id) }">
                                <td v-if="canBulkActions">
                                    <UCheckbox :model-value="isSelected(member.id)" @change="toggleSelect(member.id)" />
                                </td>
                                <td class="whitespace-nowrap">
                                    <div v-if="member.user" class="flex items-center">
                                        <div class="flex-shrink-0 h-8 w-8 rounded-full bg-surface-muted text-ink-2 flex items-center justify-center text-xs font-semibold">
                                            {{ member.user.name?.[0]?.toUpperCase() || member.user.email[0].toUpperCase() }}
                                        </div>
                                        <div class="ms-3 leading-tight">
                                            <div class="bow-cell-primary">{{ member.user.name }}</div>
                                            <div class="bow-cell-secondary">{{ member.user.email }}</div>
                                            <!-- An account created by signing in through a host application. -->
                                            <div v-if="member.created_via_host_application" class="bow-cell-secondary" data-testid="member-joined-via">
                                                {{ $t('settings.members.joinedVia', { app: member.created_via_host_application }) }}
                                            </div>
                                        </div>
                                    </div>
                                    <div v-else class="flex items-center">
                                        <div class="flex-shrink-0 h-8 w-8 rounded-full text-ink-subtle flex items-center justify-center text-xs font-semibold ring-1 ring-inset ring-line border-dashed">
                                            {{ member.email?.[0]?.toUpperCase() || '?' }}
                                        </div>
                                        <div class="ms-3 text-ink-2">{{ member.email }}</div>
                                    </div>
                                </td>
                                <td>
                                    <USelectMenu
                                        v-if="useCan('update_organization_members') && availableRoles.length"
                                        :model-value="getDirectRoleIds(member)"
                                        :options="availableRoles"
                                        multiple
                                        option-attribute="label"
                                        value-attribute="id"
                                        size="sm"
                                        variant="none"
                                        :ui="inlineSelectUi"
                                        :ui-menu="{ width: 'w-48' }"
                                        :popper="{ placement: 'bottom-start', strategy: 'fixed' }"
                                        @update:model-value="updateMemberRoles(member, $event)"
                                    >
                                        <template #label>
                                            <div class="flex gap-1 items-center">
                                                <UBadge v-for="r in member.roles" :key="r.id" size="xs" :color="r.source === 'direct' ? 'gray' : 'blue'" variant="subtle" class="whitespace-nowrap">
                                                    {{ cap(r.name) }}
                                                    <span v-if="r.source && r.source !== 'direct'" class="ms-1 opacity-70 text-2xs">via {{ r.source.replace('group:', '') }}</span>
                                                </UBadge>
                                                <UBadge v-if="!member.roles?.length" size="xs" color="gray" variant="subtle">
                                                    {{ member.role ? cap(member.role) : '—' }}
                                                </UBadge>
                                            </div>
                                        </template>
                                    </USelectMenu>
                                    <template v-else-if="member.roles?.length">
                                        <div class="flex gap-1 items-center">
                                            <UBadge v-for="r in member.roles" :key="r.id" size="xs" :color="r.source === 'direct' ? 'gray' : 'blue'" variant="subtle" class="whitespace-nowrap">
                                                {{ cap(r.name) }}
                                                <span v-if="r.source && r.source !== 'direct'" class="ms-1 opacity-70 text-2xs">via {{ r.source.replace('group:', '') }}</span>
                                            </UBadge>
                                        </div>
                                    </template>
                                    <template v-else>
                                        <UBadge size="xs" color="gray">
                                            {{ cap(member.role) }}
                                        </UBadge>
                                    </template>
                                </td>
                                <td class="whitespace-nowrap">
                                    <UTooltip
                                        v-if="member.seat_type"
                                        :text="member.seat_type === 'builder' ? $t('settings.members.seatBuilderHint') : $t('settings.members.seatRegularHint')"
                                    >
                                        <UBadge
                                            size="xs"
                                            :color="member.seat_type === 'builder' ? 'purple' : 'gray'"
                                            variant="subtle"
                                            :data-testid="`member-seat-${member.seat_type}`"
                                        >
                                            {{ member.seat_type === 'builder' ? $t('settings.members.seatBuilder') : $t('settings.members.seatRegular') }}
                                        </UBadge>
                                    </UTooltip>
                                    <span v-else class="text-ink-subtle">—</span>
                                </td>
                                <td class="whitespace-nowrap">
                                    <div class="flex gap-1 items-center">
                                        <UBadge
                                            v-for="group in getMemberGroups(member).slice(0, 1)"
                                            :key="group.id"
                                            size="xs"
                                            color="blue"
                                            variant="subtle"
                                            class="whitespace-nowrap"
                                        >
                                            {{ group.name }}
                                        </UBadge>
                                        <UPopover
                                            v-if="getMemberGroups(member).length > 1"
                                            mode="hover"
                                            :popper="{ placement: 'bottom-start' }"
                                        >
                                            <UBadge size="xs" color="gray" variant="subtle" class="cursor-default">
                                                +{{ getMemberGroups(member).length - 1 }}
                                            </UBadge>
                                            <template #panel>
                                                <div class="p-2 max-h-48 overflow-y-auto flex flex-col gap-1 min-w-32">
                                                    <UBadge
                                                        v-for="group in getMemberGroups(member).slice(1)"
                                                        :key="group.id"
                                                        size="xs"
                                                        color="blue"
                                                        variant="subtle"
                                                    >
                                                        {{ group.name }}
                                                    </UBadge>
                                                </div>
                                            </template>
                                        </UPopover>
                                        <span v-if="getMemberGroups(member).length === 0" class="bow-cell-empty">—</span>
                                    </div>
                                </td>
                                <td v-if="showQuotaColumn">
                                    <USelectMenu
                                        :model-value="getDirectQuotaId(memberQuotaPrincipal(member).type, memberQuotaPrincipal(member).id)"
                                        :options="quotaSelectOptions"
                                        value-attribute="value"
                                        option-attribute="label"
                                        size="sm"
                                        variant="none"
                                        :ui="inlineSelectUi"
                                        :ui-menu="{ width: 'w-48' }"
                                        :popper="{ placement: 'bottom-start', strategy: 'fixed' }"
                                        @update:model-value="updatePrincipalQuota(memberQuotaPrincipal(member).type, memberQuotaPrincipal(member).id, $event)"
                                    >
                                        <template #label>
                                            <span class="flex gap-1 items-center">
                                                <UBadge
                                                    v-for="quota in getMemberQuotaPolicies(member).slice(0, 2)"
                                                    :key="quota.id"
                                                    size="xs"
                                                    class="whitespace-nowrap"
                                                    :color="quota.source === 'direct' ? 'gray' : 'blue'"
                                                    variant="subtle"
                                                >
                                                    <span v-if="quota.source === 'inherited'" class="me-1 opacity-70">{{ $t('quotaPolicies.inherited') }}</span>
                                                    {{ quota.name }}
                                                </UBadge>
                                                <span v-if="getMemberQuotaPolicies(member).length === 0" class="bow-cell-empty">{{ $t('quotaPolicies.unlimited') }}</span>
                                            </span>
                                        </template>
                                        <template #option="{ option }">
                                            <span class="text-sm">{{ option.label }}</span>
                                        </template>
                                    </USelectMenu>
                                </td>
                                <td class="whitespace-nowrap">
                                    <span v-if="member.user" class="inline-flex items-center gap-2 text-ink-2">
                                        <span class="h-1.5 w-1.5 rounded-full bg-green-500"></span>
                                        {{ $t('settings.members.statusActive') }}
                                    </span>
                                    <span v-else-if="isInviteExpired(member)" class="inline-flex items-center gap-2 text-red-600 dark:text-red-400">
                                        <span class="h-1.5 w-1.5 rounded-full bg-red-500"></span>
                                        {{ $t('settings.members.statusExpired') }}
                                    </span>
                                    <span v-else class="inline-flex items-center gap-2 text-ink-2">
                                        <span class="h-1.5 w-1.5 rounded-full bg-amber-400"></span>
                                        {{ $t('settings.members.statusPending') }}
                                    </span>
                                </td>
                                <td v-if="canManageAttributes" class="whitespace-nowrap" :data-testid="`member-attributes-${member.id}`">
                                    <div class="flex items-center gap-1 flex-wrap min-w-[14rem] max-w-[22rem]">
                                        <UBadge
                                            v-for="[key, value] in attributeEntries(member).slice(0, 2)"
                                            :key="key"
                                            color="gray"
                                            variant="subtle"
                                            size="xs"
                                            class="font-mono"
                                        >{{ key }}: {{ value }}</UBadge>
                                        <UTooltip v-if="attributeEntries(member).length > 2" :text="attributeEntries(member).slice(2).map(([k, v]) => `${k}: ${v}`).join(', ')">
                                            <UBadge color="gray" variant="subtle" size="xs">+{{ attributeEntries(member).length - 2 }}</UBadge>
                                        </UTooltip>
                                        <button
                                            type="button"
                                            class="inline-flex items-center gap-0.5 text-xs text-ink-muted hover:text-blue-600"
                                            :aria-label="$t('settings.members.editAttributes')"
                                            :data-testid="`edit-attributes-${member.id}`"
                                            @click="openAttributesModal(member)"
                                        >
                                            <UIcon :name="attributeEntries(member).length ? 'heroicons-pencil-square' : 'heroicons-plus'" class="w-3.5 h-3.5" />
                                            <span v-if="!attributeEntries(member).length">{{ $t('settings.members.attributeAdd') }}</span>
                                        </button>
                                    </div>
                                </td>
                                <td class="min-w-[18rem]">
                                    <input v-text-dir
                                        v-if="useCan('update_organization_members')"
                                        :value="member.note || ''"
                                        :title="member.note || ''"
                                        @change="onNoteChange(member, ($event.target as HTMLInputElement).value)"
                                        type="text"
                                        maxlength="500"
                                        placeholder="—"
                                        class="w-full -ms-2 text-sm text-ink-2 placeholder:text-ink-subtle border border-transparent hover:bg-surface-muted focus:bg-surface-elevated focus:border-blue-500 focus:ring-1 focus:ring-blue-500 rounded-md px-2 py-1 outline-none bg-transparent transition-colors"
                                    />
                                    <UTooltip v-else-if="member.note" :text="member.note">
                                        <span v-text-dir class="text-ink-2 truncate block max-w-[16rem]">{{ member.note }}</span>
                                    </UTooltip>
                                    <span v-else class="bow-cell-empty">—</span>
                                </td>
                                <td class="whitespace-nowrap">
                                    <div v-if="member.user?.external_user_mappings.length > 0">
                                        <div v-for="mapping in member.user?.external_user_mappings" :key="mapping.id">
                                            <UTooltip :text="mapping.is_verified ? $t('settings.members.verified') : $t('settings.members.unverified')">
                                                <img :src="`/icons/${mapping.platform_type}.png`" class="h-4 inline me-2" />
                                            </UTooltip>
                                        </div>
                                    </div>
                                    <div v-else>
                                        <span class="bow-cell-empty">{{ $t('settings.members.emptyNone') }}</span>
                                    </div>
                                </td>
                                <td class="whitespace-nowrap">
                                    {{ fmtMemberDate(member.user?.last_login) }}
                                </td>
                                <td class="whitespace-nowrap">
                                    {{ fmtMemberDate(member.user?.last_seen) }}
                                </td>
                                <td v-if="canMemberActions" class="bow-sticky-end text-end whitespace-nowrap">
                                    <UDropdown
                                        v-if="memberActions(member).length"
                                        :items="memberActions(member)"
                                        :popper="{ placement: 'bottom-end', strategy: 'fixed' }"
                                        class="bow-row-actions"
                                    >
                                        <UButton
                                            color="gray"
                                            variant="ghost"
                                            size="xs"
                                            icon="i-heroicons-ellipsis-horizontal"
                                            :loading="resendingId === member.id || copyingId === member.id"
                                            :aria-label="$t('settings.members.colActions')"
                                            :data-testid="`member-actions-${member.id}`"
                                        />
                                    </UDropdown>
                                </td>
                            </tr>
                            <!-- Empty state -->
                            <tr v-if="filteredMembers.length === 0" class="bow-table-static">
                                <td :colspan="membersColspan">
                                    <SettingsEmpty
                                        icon="i-heroicons-users"
                                        :title="$t('settings.members.noMembers')"
                                        :description="$t('settings.members.noMembersHint')"
                                    />
                                </td>
                            </tr>
                        </template>
                    </tbody>
                </table>
            </div>
            <!-- Pagination -->
            <div
                v-if="!isLoading && filteredMembers.length > pageSize"
                class="flex items-center justify-between px-5 py-3 border-t border-line text-sm text-ink-muted tabular-nums"
            >
                <span>
                    {{ pageRangeStart }}–{{ pageRangeEnd }} {{ $t('settings.members.paginationOf') }} {{ filteredMembers.length }}
                </span>
                <UPagination
                    v-model="page"
                    :page-count="pageSize"
                    :total="filteredMembers.length"
                    :max="7"
                    size="xs"
                />
            </div>
        </div>
    </div>

    <!-- Bulk add: a role or group changes what every selected person can
         reach, so it names them and asks first. -->
    <UModal :model-value="!!bulkAdd" :prevent-close="bulkBusy" @update:model-value="(open: boolean) => { if (!open) bulkAdd = null }">
        <UCard v-if="bulkAdd" data-testid="bulk-add-confirm">
            <template #header>
                <h3 class="text-lg font-semibold">
                    {{ $t(bulkAdd.kind === 'role' ? 'settings.members.bulkConfirmRoleTitle' : 'settings.members.bulkConfirmGroupTitle', { name: bulkAdd.label }) }}
                </h3>
            </template>
            <div class="space-y-3 text-sm text-ink-2">
                <p
                    v-if="bulkAdd.fullAccess"
                    class="px-3 py-2 rounded-md border border-amber-300 bg-amber-50 text-amber-800 dark:border-amber-500/40 dark:bg-amber-950 dark:text-amber-300"
                    data-testid="bulk-add-admin-warning"
                >
                    {{ $t('settings.members.bulkConfirmAdminWarning') }}
                </p>
                <div>
                    <div class="font-medium text-ink" data-testid="bulk-add-count">{{ $t('settings.members.bulkConfirmPeople', { n: bulkAdd.targets.length }) }}</div>
                    <ul class="mt-1">
                        <li v-for="m in bulkAdd.targets.slice(0, 8)" :key="m.id" class="truncate"><bdi>{{ memberLabel(m) }}</bdi></li>
                        <li v-if="bulkAdd.targets.length > 8" class="text-ink-muted">{{ $t('settings.members.bulkConfirmMore', { n: bulkAdd.targets.length - 8 }) }}</li>
                    </ul>
                </div>
                <p v-if="bulkAdd.already" class="text-ink-muted" data-testid="bulk-add-already">{{ $t('settings.members.bulkConfirmAlready', { n: bulkAdd.already }) }}</p>
            </div>
            <template #footer>
                <div class="flex justify-end gap-3">
                    <UButton color="gray" variant="ghost" :disabled="bulkBusy" @click="bulkAdd = null">{{ $t('common.cancel') }}</UButton>
                    <UButton :color="bulkAdd.fullAccess ? 'red' : 'blue'" :loading="bulkBusy" data-testid="bulk-add-confirm-button" @click="confirmBulkAdd">
                        {{ $t(bulkAdd.kind === 'role' ? 'settings.members.bulkAddRole' : 'settings.members.bulkAddGroup') }}
                    </UButton>
                </div>
            </template>
        </UCard>
    </UModal>

    <!-- Invite Modal -->
    <UModal v-model="revokeModalOpen" :prevent-close="revokingSessions">
        <UCard>
            <template #header>
                <h3 class="text-lg font-semibold">{{ $t('settings.members.revokeSessions') }}</h3>
            </template>
            <p class="text-sm text-ink-2">
                {{ $t('settings.members.confirmRevokeSessions', { name: revokeTarget?.user?.name || revokeTarget?.user?.email || '' }) }}
            </p>
            <template #footer>
                <div class="flex justify-end gap-3">
                    <UButton color="gray" variant="ghost" :disabled="revokingSessions" @click="revokeModalOpen = false">{{ $t('common.cancel') }}</UButton>
                    <UButton color="red" :loading="revokingSessions" @click="revokeMemberSessions">{{ $t('settings.members.revokeSessions') }}</UButton>
                </div>
            </template>
        </UCard>
    </UModal>

    <UModal v-model="inviteModalOpen" :prevent-close="inviteLoading">
        <div class="p-4 relative">
            <button :disabled="inviteLoading" @click="inviteModalOpen = false" class="absolute top-2 end-2 text-ink-muted hover:text-gray-700 dark:hover:text-gray-200 outline-none disabled:opacity-50 disabled:cursor-not-allowed">
                <Icon name="heroicons:x-mark" class="w-5 h-5" />
            </button>
            <h1 class="text-lg font-semibold">{{ $t('settings.members.inviteTitle') }}</h1>
            <p class="text-sm text-ink-muted">{{ $t('settings.members.inviteSubtitle') }}</p>
            <hr class="my-4" />

            <form @submit.prevent="inviteMember" class="space-y-4">
                <div class="flex flex-col">
                    <label class="text-sm font-medium text-ink-2 mb-2">{{ $t('settings.members.emailsLabel') }}</label>
                    <InviteEmailsInput
                        ref="inviteEmailsRef"
                        v-model="inviteForm.emails"
                        v-model:has-draft="inviteHasDraft"
                        :issues="inviteIssues"
                        :disabled="inviteLoading"
                        :placeholder="$t('settings.members.emailsPlaceholder')"
                    />
                    <p class="mt-1.5 text-xs text-ink-muted">
                        <template v-if="inviteBlocked.length">
                            <span class="text-red-600 dark:text-red-400" data-testid="invite-blocked-reason">{{ inviteBlockedMessage }}</span>
                            <button
                                type="button"
                                class="ms-1 text-blue-600 hover:underline dark:text-blue-400 disabled:opacity-50"
                                :disabled="inviteLoading"
                                data-testid="invite-remove-blocked"
                                @click="removeBlockedInvites"
                            >{{ $t('settings.members.inviteRemoveBlocked') }}</button>
                        </template>
                        <span v-else-if="inviteForm.emails.length > MAX_INVITE_EMAILS" class="text-red-600 dark:text-red-400">
                            {{ $t('settings.members.inviteTooMany', { max: MAX_INVITE_EMAILS }) }}
                        </span>
                        <template v-else>{{ $t('settings.members.emailsHint') }}</template>
                    </p>
                </div>

                <!-- Roles: any mix of built-in and custom roles, sent as role_ids
                     and applied in the same request as the invite. -->
                <div v-if="availableRoles.length" class="flex flex-col">
                    <label class="text-sm font-medium text-ink-2 mb-2">{{ $t('settings.members.rolesLabel') }}</label>
                    <USelectMenu
                        v-model="inviteForm.role_ids"
                        :options="availableRoles"
                        multiple
                        option-attribute="label"
                        value-attribute="id"
                        size="sm"
                        :placeholder="$t('settings.members.emptyNone')"
                    >
                        <template #label>
                            <span v-if="inviteForm.role_ids.length" class="flex gap-1 flex-wrap">
                                <UBadge v-for="rid in inviteForm.role_ids" :key="rid" size="xs" color="gray" variant="outline">
                                    {{ availableRoles.find(r => r.id === rid)?.label }}
                                </UBadge>
                            </span>
                            <span v-else class="text-ink-muted">{{ $t('settings.members.emptyNone') }}</span>
                        </template>
                    </USelectMenu>
                </div>
                <!-- Fallback when the roles list can't be read: legacy single role. -->
                <div v-else class="flex flex-col">
                    <label class="text-sm font-medium text-ink-2 mb-2">{{ $t('settings.members.roleLabel') }}</label>
                    <USelectMenu
                        v-model="inviteForm.role"
                        :options="inviteRoleOptions"
                        value-attribute="value"
                        option-attribute="label"
                        size="sm"
                    />
                </div>

                <div v-if="canManageGroups && groups.length" class="flex flex-col">
                    <label class="text-sm font-medium text-ink-2 mb-2">{{ $t('settings.members.colGroups') }}</label>
                    <USelectMenu
                        v-model="inviteForm.group_ids"
                        :options="groups"
                        multiple
                        option-attribute="name"
                        value-attribute="id"
                        size="sm"
                        :placeholder="$t('settings.members.emptyNone')"
                    >
                        <template #label>
                            <span v-if="inviteForm.group_ids.length" class="flex gap-1 flex-wrap">
                                <UBadge v-for="gid in inviteForm.group_ids" :key="gid" size="xs" color="blue" variant="subtle">
                                    {{ groups.find(g => g.id === gid)?.name }}
                                </UBadge>
                            </span>
                            <span v-else class="text-ink-muted">{{ $t('settings.members.emptyNone') }}</span>
                        </template>
                    </USelectMenu>
                </div>

                <div v-if="showQuotaColumn && usagePolicies.length" class="flex flex-col">
                    <label class="text-sm font-medium text-ink-2 mb-2">{{ $t('quotaPolicies.colQuota') }}</label>
                    <USelectMenu
                        v-model="inviteForm.quota_policy_id"
                        :options="quotaSelectOptions"
                        value-attribute="value"
                        option-attribute="label"
                        size="sm"
                    />
                </div>

                <!-- Attributes identify one person, so they're offered only for a single invite. -->
                <div v-if="canManageAttributes" class="flex flex-col">
                    <label class="text-sm font-medium text-ink-2 mb-1">{{ $t('settings.members.colAttributes') }}</label>
                    <p v-if="inviteForm.emails.length > 1" class="text-xs text-ink-muted" data-testid="invite-attributes-single-only">
                        {{ $t('settings.members.attributesInviteManyHint') }}
                    </p>
                    <p v-else class="text-xs text-ink-muted mb-2">{{ $t('settings.members.attributesInviteHint') }}</p>
                    <MemberAttributesEditor
                        v-show="inviteForm.emails.length <= 1"
                        :key="inviteEditorKey"
                        v-model="inviteForm.custom_attributes"
                        :suggestions="knownAttributeKeys"
                        @valid="inviteAttributesValid = $event"
                    />
                </div>

                <!-- Light progress for a batch; a single invite just spins the button. -->
                <div v-if="inviteLoading && inviteProgress.total > 1" class="pt-2" data-testid="invite-progress">
                    <div class="flex justify-between text-xs text-ink-muted mb-1">
                        <span>{{ $t('settings.members.inviteSendingProgress', { done: inviteProgress.done, total: inviteProgress.total }) }}</span>
                        <span class="nums">{{ Math.round((inviteProgress.done / inviteProgress.total) * 100) }}%</span>
                    </div>
                    <div
                        class="h-1 w-full rounded-full bg-surface-muted overflow-hidden"
                        role="progressbar"
                        :aria-valuenow="inviteProgress.done"
                        aria-valuemin="0"
                        :aria-valuemax="inviteProgress.total"
                    >
                        <div
                            class="h-full rounded-full bg-blue-500 transition-[width]"
                            :style="{ width: `${(inviteProgress.done / inviteProgress.total) * 100}%` }"
                        />
                    </div>
                </div>

                <div class="flex justify-end space-x-2 pt-4">
                    <UButton
                        type="button"
                        variant="ghost"
                        :disabled="inviteLoading"
                        @click="inviteModalOpen = false"
                    >
                        {{ $t('settings.members.cancel') }}
                    </UButton>
                    <UButton
                        type="submit"
                        color="blue"
                        data-testid="invite-submit"
                        :disabled="!canSendInvites"
                    >
                        <Spinner v-if="inviteLoading" class="w-4 h-4" />
                        {{ inviteSendableCount > 1
                            ? $t('settings.members.sendInvitations', { count: inviteSendableCount }, inviteSendableCount)
                            : $t('settings.members.sendInvitation') }}
                    </UButton>
                </div>
            </form>
        </div>
    </UModal>

    <!-- Member attributes modal (admin-only) -->
    <UModal v-model="attributesModalOpen" :prevent-close="savingAttributes">
        <div class="p-4 relative" data-testid="member-attributes-modal">
            <button :disabled="savingAttributes" @click="attributesModalOpen = false" class="absolute top-2 end-2 text-ink-muted hover:text-gray-700 dark:hover:text-gray-200 outline-none disabled:opacity-50">
                <Icon name="heroicons:x-mark" class="w-5 h-5" />
            </button>
            <h1 class="text-lg font-semibold">{{ $t('settings.members.attributesTitle') }}</h1>
            <p class="text-sm text-ink-muted">
                {{ attributesTarget?.user?.email || attributesTarget?.email }}
            </p>
            <p class="text-xs text-ink-muted mt-2">{{ $t('settings.members.attributesHint') }}</p>
            <hr class="my-4" />
            <MemberAttributesEditor
                v-if="attributesModalOpen"
                v-model="attributesDraft"
                :suggestions="knownAttributeKeys"
                @valid="attributesDraftValid = $event"
            />
            <div class="flex justify-end space-x-2 pt-6">
                <UButton type="button" variant="ghost" :disabled="savingAttributes" @click="attributesModalOpen = false">
                    {{ $t('settings.members.cancel') }}
                </UButton>
                <UButton type="button" color="blue" :loading="savingAttributes" :disabled="!attributesDraftValid" data-testid="save-attributes" @click="saveAttributes">
                    {{ $t('common.save') }}
                </UButton>
            </div>
        </div>
    </UModal>

    <!-- Import Modal -->
    <UModal v-model="importModalOpen" :ui="{ width: 'sm:max-w-2xl' }">
        <div class="p-4 relative">
            <button @click="closeImportModal" class="absolute top-2 end-2 text-ink-muted hover:text-gray-700 dark:hover:text-gray-200 outline-none">
                <Icon name="heroicons:x-mark" class="w-5 h-5" />
            </button>
            <h1 class="text-lg font-semibold">Import members</h1>
            <p class="text-sm text-ink-muted mt-1">
                Upload an Excel (.xlsx) or CSV file with columns <code class="text-xs bg-surface-muted px-1 rounded">email</code> (required) and <code class="text-xs bg-surface-muted px-1 rounded">note</code> (optional).
                Re-importing the same file is safe — existing roles and group memberships are never touched; only the note and attributes are updated.
            </p>
            <i18n-t keypath="settings.members.importAttributesHint" tag="p" class="text-sm text-ink-muted mt-1" data-testid="import-attributes-hint">
                <template #column><code class="text-xs bg-surface-muted px-1 rounded">attr.&lt;name&gt;</code></template>
                <template #example><code class="text-xs bg-surface-muted px-1 rounded">attr.qlik_user_id</code></template>
            </i18n-t>
            <hr class="my-4" />

            <div v-if="!importReport" class="space-y-3">
                <input
                    ref="importFileInput"
                    type="file"
                    accept=".xlsx,.csv"
                    @change="onImportFileSelected"
                    class="block w-full text-sm text-ink-2 file:mr-3 file:py-1.5 file:px-3 file:rounded file:border-0 file:text-sm file:font-medium file:bg-blue-50 file:text-blue-700 hover:file:bg-blue-100"
                />
                <button
                    type="button"
                    @click="downloadImportTemplate"
                    class="text-xs text-blue-600 hover:underline"
                >
                    Download CSV template
                </button>
                <div v-if="importError" class="text-sm text-red-600 dark:text-red-300 bg-red-50 dark:bg-red-950 border border-red-200 dark:border-red-800 rounded px-3 py-2">
                    {{ importError }}
                </div>
                <div v-if="importLoading" class="flex items-center gap-2 text-sm text-ink-muted">
                    <Spinner class="w-4 h-4" />
                    <span>Validating file…</span>
                </div>
            </div>

            <div v-else class="space-y-3">
                <div class="flex flex-wrap gap-2 text-sm">
                    <UBadge color="blue" variant="subtle">{{ importReport.summary.created }} to create</UBadge>
                    <UBadge color="green" variant="subtle">{{ importReport.summary.updated }} to update</UBadge>
                    <UBadge color="gray" variant="subtle">{{ importReport.summary.unchanged }} unchanged</UBadge>
                    <UBadge v-if="importReport.summary.errors > 0" color="red" variant="subtle">{{ importReport.summary.errors }} error(s)</UBadge>
                    <UBadge v-if="importReport.dry_run" color="yellow" variant="solid">Preview — not applied</UBadge>
                    <UBadge v-else color="green" variant="solid">Applied</UBadge>
                </div>
                <div class="max-h-80 overflow-auto border border-line rounded">
                    <table class="bow-table text-sm">
                        <thead class="sticky top-0">
                            <tr>
                                <th>Row</th>
                                <th>Email</th>
                                <th>Note</th>
                                <th>{{ $t('settings.members.colAttributes') }}</th>
                                <th>Status</th>
                            </tr>
                        </thead>
                        <tbody>
                            <tr v-for="row in importReport.rows" :key="row.row">
                                <td>{{ row.row }}</td>
                                <td>{{ row.email || '—' }}</td>
                                <td class="truncate max-w-[16rem]">{{ row.note || '—' }}</td>
                                <td class="font-mono truncate max-w-[16rem]">{{ Object.entries(row.custom_attributes || {}).map(([k, v]) => `${k}: ${v}`).join(', ') || '—' }}</td>
                                <td>
                                    <UBadge v-if="row.status === 'error'" color="red" variant="subtle" size="xs">{{ row.error }}</UBadge>
                                    <UBadge v-else-if="row.status === 'created'" color="blue" variant="subtle" size="xs">created</UBadge>
                                    <UBadge v-else-if="row.status === 'updated'" color="green" variant="subtle" size="xs">updated</UBadge>
                                    <UBadge v-else color="gray" variant="subtle" size="xs">unchanged</UBadge>
                                </td>
                            </tr>
                        </tbody>
                    </table>
                </div>
            </div>

            <div class="flex justify-end space-x-2 pt-4">
                <UButton type="button" variant="ghost" @click="closeImportModal">
                    {{ importReport && !importReport.dry_run ? 'Close' : $t('settings.members.cancel') }}
                </UButton>
                <UButton
                    v-if="importReport && importReport.dry_run && (importReport.summary.created + importReport.summary.updated) > 0"
                    color="blue"
                    :loading="importLoading"
                    @click="commitImport"
                >
                    Import {{ importReport.summary.created + importReport.summary.updated }} row(s)
                </UButton>
            </div>
        </div>
    </UModal>
</template>

<script setup lang="ts">
import { copyText } from '~/utils/clipboard'
import SettingsEmpty from '~/components/settings/SettingsEmpty.vue'
import Spinner from '@/components/Spinner.vue'
import MemberAttributesEditor from '~/components/MemberAttributesEditor.vue'
import InviteEmailsInput from '~/components/InviteEmailsInput.vue'
import { INVITE_CONCURRENCY, MAX_INVITE_EMAILS, isValidEmail, runPool } from '~/utils/inviteEmails'
import { useCan } from '~/composables/usePermissions'
import { useEnterprise } from '~/ee/composables/useEnterprise'

const { t } = useI18n()
const _df = useFormatDate()
const fmtMemberDate = (s?: string | null) => (s ? _df.formatDate(s) : '-')

interface MemberUser {
    id: string
    name?: string
    email: string
    last_login?: string
    last_seen?: string
    external_user_mappings: { id: string; platform_type: string; is_verified: boolean }[]
}

interface Member {
    id: string
    user_id?: string
    user?: MemberUser
    email?: string
    role?: string
    roles?: { id: string; name: string; source?: string }[]
    created_via_host_application?: string | null
    // License seat: 'builder' | 'regular' (backend app/core/seats.py)
    seat_type?: 'builder' | 'regular' | null
    note?: string | null
    custom_attributes?: Record<string, string> | null
    created_at: string
    invite_expires_at?: string | null
}

function isInviteExpired(member: Member): boolean {
    if (member.user_id || member.user) return false
    if (!member.invite_expires_at) return false
    return new Date(member.invite_expires_at).getTime() < Date.now()
}

interface MembershipImportRow {
    row: number
    email?: string | null
    note?: string | null
    custom_attributes?: Record<string, string> | null
    status: 'created' | 'updated' | 'unchanged' | 'error'
    error?: string | null
}

interface MembershipImportSummary {
    created: number
    updated: number
    unchanged: number
    errors: number
}

interface MembershipImportReport {
    dry_run: boolean
    summary: MembershipImportSummary
    rows: MembershipImportRow[]
}

interface GroupData {
    id: string
    name: string
    description?: string
    member_user_ids?: string[]
    member_membership_ids?: string[]
}

interface UsagePolicyAssignment {
    principal_type: 'user' | 'group' | 'role' | 'membership'
    principal_id: string
}

type UsagePrincipalType = UsagePolicyAssignment['principal_type']

interface UsagePolicySummary {
    id: string
    name: string
    enabled: boolean
    assignments: UsagePolicyAssignment[]
}

const props = defineProps<{
    organization: { id: string; name?: string }
}>()

const organizationId = props.organization.id
const members = ref<Member[]>([])
const searchQuery = ref('')
const toast = useToast()
const isLoading = ref(true)
const availableRoles = ref<{ id: string; name: string; label: string; fullAccess: boolean }[]>([])
const groups = ref<GroupData[]>([])
const groupMemberships = ref<Record<string, string[]>>({}) // groupId -> userIds
const groupPendingMemberships = ref<Record<string, string[]>>({}) // groupId -> membershipIds
const usagePolicies = ref<UsagePolicySummary[]>([])
const { hasFeature } = useEnterprise()
const { settings: appSettings } = useAppSettings()
// Single-organization installs deactivate an account when its last membership
// goes (backend: app/core/user_lifecycle). Pending invites have no account yet,
// so nothing is deactivated for them.
const singleOrgInstall = computed(
    () => appSettings.value?.features?.allow_multiple_organizations === false,
)
const deactivatesAccountOnRemoval = (member: Member) =>
    singleOrgInstall.value && !!member.user_id
const showQuotaColumn = computed(() => hasFeature('usage_limits') && useCan('manage_settings'))
const canBulkActions = computed(() => useCan('update_organization_members') || useCan('remove_organization_members'))
const canMemberActions = computed(() => useCan('manage_members') || useCan('remove_organization_members'))
// Attributes are readable only by full admins, who alone may edit them (the API
// returns them to no one else), so the column is theirs alone.
const canManageAttributes = computed(() => useCan('full_admin_access'))
const membersColspan = computed(() => 9 + (canManageAttributes.value ? 1 : 0) + (showQuotaColumn.value ? 1 : 0) + (canMemberActions.value ? 1 : 0) + (canBulkActions.value ? 1 : 0))

// Filters
const statusFilter = ref<'all' | 'active' | 'pending'>('all')
const groupFilter = ref<string | null>(null)

// Filter/role options are computed so their labels re-render when locale flips.
const statusFilterOptions = computed(() => [
    { value: 'all', label: t('settings.members.allStatus') },
    { value: 'active', label: t('settings.members.statusActive') },
    { value: 'pending', label: t('settings.members.statusPending') },
])

const selectedStatusLabel = computed(() => {
    const option = statusFilterOptions.value.find(o => o.value === statusFilter.value)
    return option?.label || t('settings.members.colStatus')
})

const groupFilterOptions = computed(() => {
    const options: { value: string | null; label: string }[] = [
        { value: null, label: t('settings.members.allGroups') },
    ]
    for (const group of groups.value) {
        options.push({ value: group.id, label: group.name })
    }
    return options
})

const selectedGroupLabel = computed(() => {
    if (!groupFilter.value) return t('settings.members.allGroups')
    const group = groups.value.find(g => g.id === groupFilter.value)
    return group?.name || t('settings.members.allGroups')
})

// Legacy single-role options, only used when the roles list can't be loaded
// (the invite modal otherwise multi-selects from availableRoles by id).
const inviteRoleOptions = computed(() => {
    return [
        { value: 'member', label: t('settings.members.roleLabel') },
        { value: 'admin', label: 'Admin' },
    ]
})

const quotaSelectOptions = computed(() => [
    { value: null, label: t('quotaPolicies.noDirectQuota') },
    ...usagePolicies.value
        .filter(policy => policy.enabled)
        .map(policy => ({ value: policy.id, label: policy.name })),
])

function getDirectRoleIds(member: Member): string[] {
    return (member.roles || []).filter(r => !r.source || r.source === 'direct').map(r => r.id)
}

// Display role names with a leading capital so direct role names (stored
// lowercase, e.g. "admin") match the capitalized fallback ("Member").
function cap(name?: string): string {
    if (!name) return ''
    // The built-in role of a member who has only the apps shared with them.
    if (name === 'app_user') return t('settings.members.appUser')
    return name.charAt(0).toUpperCase() + name.slice(1)
}

// In-table selects read as plain badges, not form fields: borderless, a
// subtle hover background, content-width, and a muted chevron that firms up
// on hover. Keeps the table minimal while staying inline-editable.
const inlineSelectUi = {
    // -ms-1.5 cancels the start padding so the value lines up with its column
    // header; the hover fill still extends past it.
    base: 'group relative inline-flex w-fit items-center gap-1 -ms-1.5 text-left cursor-pointer rounded-md transition-colors hover:bg-surface-muted focus:outline-none',
    padding: { sm: 'ps-1.5 pe-5 py-1' },
    trailing: { padding: { sm: 'pe-1' } },
    icon: { base: 'text-ink-subtle opacity-0 group-hover:opacity-100 transition-opacity', size: { sm: 'h-3.5 w-3.5' } },
}

function getMemberGroups(member: Member): GroupData[] {
    const userId = member.user_id || member.user?.id
    return groups.value.filter(group => {
        if (userId && groupMemberships.value[group.id]?.includes(userId)) return true
        // Pending invite — matched by its membership id.
        if (!userId && groupPendingMemberships.value[group.id]?.includes(member.id)) return true
        return false
    })
}

// Registered members are addressed as a 'user' quota principal; pending invites
// (no user yet) as a 'membership' principal, materialized on registration.
function memberQuotaPrincipal(member: Member): { type: UsagePrincipalType; id: string } {
    const userId = member.user_id || member.user?.id
    return userId ? { type: 'user', id: userId } : { type: 'membership', id: member.id }
}

function getMemberQuotaPolicies(member: Member): { id: string; name: string; source: 'direct' | 'inherited' }[] {
    if (!showQuotaColumn.value) return []
    const principal = memberQuotaPrincipal(member)
    const direct = getPrincipalQuotaPolicies(principal.type, principal.id)
    if (direct.length) {
        return direct.map(policy => ({ id: policy.id, name: policy.name, source: 'direct' }))
    }

    const groupIds = getMemberGroups(member).map(group => group.id)
    const roleIds = (member.roles || []).map(role => role.id)
    const inherited = usagePolicies.value.filter(policy =>
        policy.enabled &&
        policy.assignments?.some(assignment =>
            (assignment.principal_type === 'group' && groupIds.includes(assignment.principal_id)) ||
            (assignment.principal_type === 'role' && roleIds.includes(assignment.principal_id))
        )
    )
    return inherited.map(policy => ({ id: policy.id, name: policy.name, source: 'inherited' }))
}

function getPrincipalQuotaPolicies(principalType: UsagePrincipalType, principalId: string): UsagePolicySummary[] {
    return usagePolicies.value.filter(policy =>
        policy.enabled &&
        policy.assignments?.some(assignment =>
            assignment.principal_type === principalType &&
            assignment.principal_id === principalId
        )
    )
}

function getDirectQuotaId(principalType: UsagePrincipalType, principalId: string): string | null {
    return getPrincipalQuotaPolicies(principalType, principalId)[0]?.id || null
}

function applyLocalQuotaAssignment(principalType: UsagePrincipalType, principalId: string, policyId: string | null) {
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

async function updatePrincipalQuota(principalType: UsagePrincipalType, principalId: string, policyId: string | null) {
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

const filteredMembers = computed(() => {
    let result = members.value as Member[]

    // Search filter
    const query = searchQuery.value.toLowerCase()
    if (query) {
        result = result.filter(member => {
            const name = member.user?.name?.toLowerCase() || ''
            const email = (member.user?.email || member.email || '').toLowerCase()
            return name.includes(query) || email.includes(query)
        })
    }

    // Status filter
    if (statusFilter.value === 'active') {
        result = result.filter(member => !!member.user)
    } else if (statusFilter.value === 'pending') {
        result = result.filter(member => !member.user)
    }

    // Group filter (matches registered users and pending invites)
    if (groupFilter.value) {
        const userIds = groupMemberships.value[groupFilter.value] || []
        const pendingIds = groupPendingMemberships.value[groupFilter.value] || []
        result = result.filter(member => {
            const userId = member.user_id || member.user?.id
            return (userId && userIds.includes(userId)) || pendingIds.includes(member.id)
        })
    }

    return result
})

// ── Pagination ────────────────────────────────────────────────────────
const pageSize = 10
const page = ref(1)
const paginatedMembers = computed(() => {
    const start = (page.value - 1) * pageSize
    return filteredMembers.value.slice(start, start + pageSize)
})
const pageRangeStart = computed(() => filteredMembers.value.length === 0 ? 0 : (page.value - 1) * pageSize + 1)
const pageRangeEnd = computed(() => Math.min(page.value * pageSize, filteredMembers.value.length))

// Reset to page 1 (and drop selections that fell out of the filter) whenever
// the filtered set changes.
watch(filteredMembers, (rows) => {
    const maxPage = Math.max(1, Math.ceil(rows.length / pageSize))
    if (page.value > maxPage) page.value = maxPage
    const visible = new Set(rows.map(m => m.id))
    selectedIds.value = selectedIds.value.filter(id => visible.has(id))
})
watch([searchQuery, statusFilter, groupFilter], () => { page.value = 1 })

// ── Selection + bulk actions ──────────────────────────────────────────
const selectedIds = ref<string[]>([])
const bulkBusy = ref(false)

function isSelected(id: string): boolean {
    return selectedIds.value.includes(id)
}
function toggleSelect(id: string) {
    selectedIds.value = isSelected(id)
        ? selectedIds.value.filter(x => x !== id)
        : [...selectedIds.value, id]
}
function clearSelection() {
    selectedIds.value = []
}
const headerChecked = computed(() =>
    filteredMembers.value.length > 0 && filteredMembers.value.every(m => isSelected(m.id))
)
const headerIndeterminate = computed(() =>
    selectedIds.value.length > 0 && !headerChecked.value
)
function toggleSelectAll() {
    selectedIds.value = headerChecked.value ? [] : filteredMembers.value.map(m => m.id)
}

function selectedMembers(): Member[] {
    const ids = new Set(selectedIds.value)
    return (members.value as Member[]).filter(m => ids.has(m.id))
}

async function refreshAfterBulk() {
    const refreshed = await useMyFetch(`/organizations/${organizationId}/members`)
    members.value = (refreshed.data.value || []) as Member[]
    await Promise.all([loadGroups(), loadUsagePolicies()])
}

// What a bulk add would do, shown for confirmation before anything changes.
interface BulkAdd {
    kind: 'role' | 'group'
    id: string
    label: string
    fullAccess: boolean
    targets: Member[]   // who changes
    already: number     // selected, and have it already
}
const bulkAdd = ref<BulkAdd | null>(null)

function memberLabel(m: Member): string {
    return m.user?.name || m.user?.email || m.email || ''
}

function hasAlready(m: Member, kind: BulkAdd['kind'], id: string): boolean {
    if (kind === 'role') return (m.roles || []).some(r => r.id === id && (!r.source || r.source === 'direct'))
    const userId = m.user_id || m.user?.id
    return userId
        ? (groupMemberships.value[id] || []).includes(userId)
        : (groupPendingMemberships.value[id] || []).includes(m.id)
}

function askBulkAdd(kind: BulkAdd['kind'], item: { id: string; name: string; label?: string; fullAccess?: boolean }) {
    const selected = selectedMembers()
    const label = item.label || item.name
    const targets = selected.filter(m => !hasAlready(m, kind, item.id))
    if (!targets.length) {
        toast.add({ title: t('settings.members.bulkNothingToAdd', { name: label }), color: 'blue' })
        return
    }
    bulkAdd.value = { kind, id: item.id, label, fullAccess: !!item.fullAccess, targets, already: selected.length - targets.length }
}

async function confirmBulkAdd() {
    const plan = bulkAdd.value
    if (!plan || bulkBusy.value) return
    const isRole = plan.kind === 'role'
    const failed = t(isRole ? 'settings.members.failedToUpdateRoles' : 'groupsManager.failedToAddMember')
    bulkBusy.value = true
    try {
        let ok = 0
        let firstError: unknown = null
        for (const m of plan.targets) {
            const userId = m.user_id || m.user?.id
            const { error } = isRole
                ? await useMyFetch(`/organizations/${organizationId}/role-assignments`, {
                    method: 'POST',
                    body: { role_id: plan.id, principal_type: userId ? 'user' : 'membership', principal_id: userId || m.id },
                })
                : await useMyFetch(`/organizations/${organizationId}/groups/${plan.id}/members`, {
                    method: 'POST',
                    body: userId ? { user_id: userId } : { membership_id: m.id },
                })
            // 409 (already assigned) is fine; surface other errors once.
            if (!error.value || (error.value as any)?.statusCode === 409) ok++
            else firstError = firstError || error.value
        }
        await refreshAfterBulk()
        toast.add({
            title: t(isRole ? 'settings.members.rolesUpdated' : 'groupsManager.toastMemberAdded'),
            description: `${ok}/${plan.targets.length}`,
            color: firstError ? 'amber' : 'green',
        })
        if (firstError) toast.add({ title: getErrorMessage(firstError, failed), color: 'red' })
        clearSelection()
    } catch (e: any) {
        toast.add({ title: getErrorMessage(e, failed), color: 'red' })
    } finally {
        bulkBusy.value = false
        bulkAdd.value = null
    }
}

async function bulkRemove() {
    const n = selectedIds.value.length
    if (!n) return
    const label = `${n} ${t('settings.members.selected')}`
    const anyDeactivates = members.value.some(
        (m) => selectedIds.value.includes(m.id) && deactivatesAccountOnRemoval(m),
    )
    if (!window.confirm(
        anyDeactivates
            ? t('settings.members.confirmRemoveAndDeactivate', { name: label })
            : t('settings.members.confirmRemove', { name: label })
    )) return
    bulkBusy.value = true
    try {
        let ok = 0
        const errors: string[] = []
        for (const id of [...selectedIds.value]) {
            const { error } = await useMyFetch(`/organizations/${organizationId}/members/${id}`, { method: 'DELETE' })
            if (error.value) errors.push((error.value as any)?.data?.detail || 'error')
            else ok++
        }
        await refreshAfterBulk()
        clearSelection()
        if (errors.length) {
            toast.add({ title: t('settings.members.failedToRemove'), description: errors[0], color: errors.length === n ? 'red' : 'yellow' })
        } else {
            toast.add({ title: t('common.success'), description: `${ok} ${t('settings.members.selected')}`, color: 'green' })
        }
    } finally {
        bulkBusy.value = false
    }
}

async function loadAvailableRoles() {
    try {
        const { data } = await useMyFetch(`/organizations/${organizationId}/roles`)
        if (data.value) {
            availableRoles.value = (data.value as any[]).map((r) => ({
                id: r.id, name: r.name, label: cap(r.name),
                fullAccess: (r.permissions || []).includes('full_admin_access'),
            }))
        }
    } catch (e) {
        // Roles endpoint may not be available yet (backward compat)
    }
}

async function loadGroups() {
    try {
        const { data } = await useMyFetch(`/organizations/${organizationId}/groups`)
        if (data.value) {
            const groupList = data.value as any[]
            groups.value = groupList.map(g => ({ id: g.id, name: g.name, description: g.description }))
            const membershipsMap: Record<string, string[]> = {}
            const pendingMap: Record<string, string[]> = {}
            for (const group of groupList) {
                membershipsMap[group.id] = group.member_user_ids ?? []
                pendingMap[group.id] = group.member_membership_ids ?? []
            }
            groupMemberships.value = membershipsMap
            groupPendingMemberships.value = pendingMap
        }
    } catch (e) {
        // Groups endpoint may not be available (non-enterprise)
    }
}

async function loadUsagePolicies() {
    if (!showQuotaColumn.value) return
    try {
        const { data } = await useMyFetch(`/organizations/${organizationId}/usage-policies`)
        usagePolicies.value = (data.value || []) as UsagePolicySummary[]
    } catch (e) {
        usagePolicies.value = []
    }
}

async function updateMemberRoles(member: any, selectedRoleIds: string[]) {
    try {
        // Registered members are addressed as a 'user' principal; pending
        // invites (no user yet) as a 'membership' principal.
        const userId = member.user_id || member.user?.id
        const principalType = userId ? 'user' : 'membership'
        const principalId = userId || member.id

        const currentRoleIds = (member.roles || []).filter((r: any) => !r.source || r.source === 'direct').map((r: any) => r.id)
        // "App user" is the role without the workspace, so it and the
        // built-in workspace roles replace each other: picking Member for an
        // app user gives them the workspace (and the reverse takes it away),
        // instead of leaving both badges on the row.
        const appUserId = availableRoles.value.find(r => r.name === 'app_user')?.id
        if (appUserId) {
            const workspaceIds = availableRoles.value.filter(r => r.name === 'member' || r.name === 'admin').map(r => r.id)
            const picked = selectedRoleIds.filter((id: string) => !currentRoleIds.includes(id))
            if (picked.includes(appUserId)) {
                selectedRoleIds = selectedRoleIds.filter((id: string) => !workspaceIds.includes(id))
            } else if (picked.some((id: string) => workspaceIds.includes(id))) {
                selectedRoleIds = selectedRoleIds.filter((id: string) => id !== appUserId)
            }
        }
        const added = selectedRoleIds.filter((id: string) => !currentRoleIds.includes(id))
        const removed = currentRoleIds.filter((id: string) => !selectedRoleIds.includes(id))

        for (const roleId of added) {
            const res = await useMyFetch(`/organizations/${organizationId}/role-assignments`, {
                method: 'POST',
                body: { role_id: roleId, principal_type: principalType, principal_id: principalId },
            })
            // A refused assignment (e.g. no Builder seat left) must not read as saved.
            if (res.error.value && (res.error.value as any)?.statusCode !== 409) throw res.error.value
        }

        if (removed.length) {
            const { data: assignments } = await useMyFetch(
                `/organizations/${organizationId}/role-assignments?principal_type=${principalType}&principal_id=${principalId}`
            )
            if (assignments.value) {
                for (const assignment of assignments.value as any[]) {
                    if (removed.includes(assignment.role_id)) {
                        const resp = await useMyFetch(`/organizations/${organizationId}/role-assignments/${assignment.id}`, {
                            method: 'DELETE',
                        })
                        if (resp.error?.value) {
                            const detail = resp.error.value.data?.detail || t('settings.members.failedToRemoveRole')
                            toast.add({ title: detail, color: 'red' })
                            return
                        }
                    }
                }
            }
        }

        toast.add({ title: t('settings.members.rolesUpdated'), color: 'green' })
    } catch (error: any) {
        const detail = getErrorMessage(error, error?.message || t('settings.members.failedToUpdateRoles'))
        toast.add({ title: detail, color: 'red' })
    } finally {
        // The effective role and the seat are worked out by the server, and a
        // failure may have applied only some of the changes.
        await reloadMembers()
    }
}

async function reloadMembers() {
    const { data } = await useMyFetch(`/organizations/${organizationId}/members`)
    if (data.value) members.value = data.value as Member[]
}

onMounted(async () => {
    isLoading.value = true
    try {
        const response = await useMyFetch(`/organizations/${organizationId}/members`)
        members.value = (response.data.value || []) as Member[]
        await Promise.all([loadAvailableRoles(), loadGroups(), loadUsagePolicies(), loadDefaultMemberRole()])
    } finally {
        isLoading.value = false
    }
})

watch(showQuotaColumn, (enabled) => {
    if (enabled && usagePolicies.value.length === 0) {
        loadUsagePolicies()
    }
})

// Group pre-assignment in the invite modal is enterprise-gated (same feature
// flag the Groups manager uses) and requires group-management permission.
const canManageGroups = computed(() => hasFeature('custom_roles') && useCan('manage_members'))

// Org-wide default role for new members. Pre-fills the invite modal and is
// editable inline (above the table) by admins who can manage member roles.
const defaultMemberRole = ref('member')
const defaultRoleSaving = ref(false)

async function loadDefaultMemberRole() {
    // Only full admins may read it (and see the picker above the table).
    if (!useCan('full_admin_access')) return
    try {
        const { data } = await useMyFetch('/organization/default-member-role')
        const role = (data.value as any)?.role
        if (role) {
            defaultMemberRole.value = role
            inviteForm.value.role = role
        }
    } catch {
        // Fall back to 'member' — e.g. the caller can't read the setting.
    }
}

async function saveDefaultRole(role: string) {
    if (!role) return
    defaultRoleSaving.value = true
    try {
        const { error } = await useMyFetch('/organization/default-member-role', {
            method: 'PUT',
            body: { role },
        })
        if (error.value) throw error.value
        inviteForm.value.role = role
        toast.add({ title: t('settings.members.defaultRoleSaved'), color: 'green' })
    } catch (e: any) {
        const msg = e?.data?.detail || t('settings.members.defaultRoleFailed')
        toast.add({ title: msg, color: 'red' })
    } finally {
        defaultRoleSaving.value = false
    }
}

const inviteModalOpen = ref(false)
const inviteLoading = ref(false)
const emptyInviteForm = () => ({
    emails: [] as string[],
    role: defaultMemberRole.value || 'member',
    role_ids: [] as string[],
    group_ids: [] as string[],
    quota_policy_id: null as string | null,
    custom_attributes: {} as Record<string, string | string[]>,
    organization_id: organizationId
})
const inviteForm = ref(emptyInviteForm())
const inviteEmailsRef = ref<InstanceType<typeof InviteEmailsInput> | null>(null)
const inviteHasDraft = ref(false)
// Why an address wasn't invited on the last send, kept on its chip until the
// admin removes it (or retries and it goes through).
const inviteSendErrors = ref<Record<string, string>>({})
const inviteProgress = ref({ done: 0, total: 0 })

const memberEmails = computed(() => {
    const set = new Set<string>()
    for (const m of members.value as any[]) {
        const email = (m.user?.email || m.email || '').toLowerCase()
        if (email) set.add(email)
    }
    return set
})
const inviteIssues = computed(() => {
    const out: Record<string, string> = {}
    for (const email of inviteForm.value.emails) {
        if (inviteSendErrors.value[email]) out[email] = inviteSendErrors.value[email]
        else if (memberEmails.value.has(email)) out[email] = t('settings.members.inviteAlreadyMember')
    }
    return out
})
// Chips that must go before sending: malformed, already in the org, or refused last time.
const inviteBlocked = computed(() =>
    inviteForm.value.emails.filter(e => !isValidEmail(e) || inviteIssues.value[e]))
const inviteSendableCount = computed(() => inviteForm.value.emails.length + (inviteHasDraft.value ? 1 : 0))
const canSendInvites = computed(() =>
    !inviteLoading.value
    && inviteSendableCount.value > 0
    && !inviteBlocked.value.length
    && inviteForm.value.emails.length <= MAX_INVITE_EMAILS
    && (inviteForm.value.emails.length > 1 || inviteAttributesValid.value)
    && !(availableRoles.value.length > 0 && !inviteForm.value.role_ids.length))

// Say why, not just how many: the reason is otherwise only in the chip's hover title.
// One address names it; several are counted per reason.
const inviteBlockedMessage = computed(() => {
    const invalid: string[] = []
    const members: string[] = []
    const failed: string[] = []
    for (const e of inviteBlocked.value) {
        if (!isValidEmail(e)) invalid.push(e)
        else if (inviteSendErrors.value[e]) failed.push(e)
        else members.push(e)
    }
    // Isolate the address so it keeps its order inside an RTL sentence.
    const iso = (e: string) => `\u2068${e}\u2069`
    const parts: string[] = []
    if (members.length) parts.push(t('settings.members.inviteBlockedMember', { email: iso(members[0]), count: members.length }, members.length))
    if (invalid.length) parts.push(t('settings.members.inviteBlockedInvalid', { email: iso(invalid[0]), count: invalid.length }, invalid.length))
    if (failed.length === 1) {
        // A server reason may lack a full stop; another sentence can follow it.
        const reason = inviteSendErrors.value[failed[0]].trim()
        parts.push(t('settings.members.inviteBlockedFailedOne', { email: iso(failed[0]), reason: /[.!?…]$/.test(reason) ? reason : `${reason}.` }))
    }
    else if (failed.length) parts.push(t('settings.members.inviteBlockedFailedMany', { count: failed.length }))
    return parts.join(' ')
})
function removeBlockedInvites() {
    const blocked = new Set(inviteBlocked.value)
    inviteForm.value.emails = inviteForm.value.emails.filter(e => !blocked.has(e))
}
watch(inviteModalOpen, (open) => {
    if (open) inviteSendErrors.value = {}
})
// The modal opens with the org default role picked; the admin can add more
// roles (built-in or custom) or swap it out.
watch([inviteModalOpen, availableRoles], ([open]) => {
    if (!open || inviteForm.value.role_ids.length) return
    const def = availableRoles.value.find(r => r.name === (defaultMemberRole.value || 'member'))
    if (def) inviteForm.value.role_ids = [def.id]
})
const inviteAttributesValid = ref(true)
// Bumped on reset so the attribute editor drops its rows.
const inviteEditorKey = ref(0)

// ── Member attributes (admin-set; see components/MemberAttributesEditor) ──
function attributeEntries(member: Member): [string, string][] {
    return Object.entries(member.custom_attributes || {}).sort(([a], [b]) => a.localeCompare(b))
}
const knownAttributeKeys = computed(() => {
    const keys = new Set<string>()
    for (const m of members.value) for (const k of Object.keys(m.custom_attributes || {})) keys.add(k)
    return [...keys].sort()
})
const attributesModalOpen = ref(false)
const attributesTarget = ref<Member | null>(null)
const attributesDraft = ref<Record<string, string | string[]>>({})
const attributesDraftValid = ref(true)
const savingAttributes = ref(false)
function openAttributesModal(member: Member) {
    attributesTarget.value = member
    attributesDraft.value = { ...(member.custom_attributes || {}) }
    attributesDraftValid.value = true
    attributesModalOpen.value = true
}
async function saveAttributes() {
    const member = attributesTarget.value
    if (!member || savingAttributes.value || !attributesDraftValid.value) return
    savingAttributes.value = true
    try {
        const { data, error } = await useMyFetch(
            `/organizations/${organizationId}/members/${member.id}`,
            { method: 'PUT', body: { custom_attributes: attributesDraft.value } }
        )
        if (error.value) {
            const detail = (error.value as any)?.data?.detail
            toast.add({ title: t('settings.members.attributesSaveFailed'), description: typeof detail === 'string' ? detail : undefined, color: 'red' })
            return
        }
        member.custom_attributes = (data.value as any)?.custom_attributes ?? { ...attributesDraft.value }
        toast.add({ title: t('settings.members.attributesSaved'), color: 'green' })
        attributesModalOpen.value = false
    } finally {
        savingAttributes.value = false
    }
}

const importModalOpen = ref(false)
const importFile = ref<File | null>(null)
const importFileInput = ref<HTMLInputElement | null>(null)
const importReport = ref<MembershipImportReport | null>(null)
const importLoading = ref(false)
const importError = ref<string | null>(null)

function openImportModal() {
    importFile.value = null
    importReport.value = null
    importError.value = null
    importLoading.value = false
    importModalOpen.value = true
}

function closeImportModal() {
    importModalOpen.value = false
    importFile.value = null
    importReport.value = null
    importError.value = null
    importLoading.value = false
    if (importFileInput.value) importFileInput.value.value = ''
}

function downloadImportTemplate() {
    const csv = 'email,note,attr.qlik_user_id\nalice@example.com,"CFO, focuses on monthly close",alice\nbob@example.com,"Data analyst, revenue ops",bob\n'
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = 'members-import-template.csv'
    document.body.appendChild(link)
    link.click()
    document.body.removeChild(link)
    URL.revokeObjectURL(url)
}

async function runImport(file: File, dryRun: boolean): Promise<MembershipImportReport | null> {
    const form = new FormData()
    form.append('file', file)
    const { data, error } = await useMyFetch(
        `/organizations/${organizationId}/members/import?dry_run=${dryRun}`,
        { method: 'POST', body: form }
    )
    if (error.value) {
        const detail = (error.value as any)?.data?.detail || 'Import failed'
        importError.value = typeof detail === 'string' ? detail : 'Import failed'
        return null
    }
    return (data.value || null) as MembershipImportReport | null
}

async function onImportFileSelected(event: Event) {
    const input = event.target as HTMLInputElement
    const file = input.files?.[0]
    if (!file) return
    importFile.value = file
    importError.value = null
    importLoading.value = true
    try {
        const report = await runImport(file, true)
        importReport.value = report
    } finally {
        importLoading.value = false
    }
}

async function commitImport() {
    if (!importFile.value) return
    importError.value = null
    importLoading.value = true
    try {
        const report = await runImport(importFile.value, false)
        if (report) {
            importReport.value = report
            const refreshed = await useMyFetch(`/organizations/${organizationId}/members`)
            members.value = (refreshed.data.value || []) as Member[]
            toast.add({
                title: 'Import complete',
                description: `${report.summary.created} created, ${report.summary.updated} updated, ${report.summary.errors} error(s)`,
                color: report.summary.errors > 0 ? 'yellow' : 'green',
            })
        }
    } finally {
        importLoading.value = false
    }
}

async function onNoteChange(member: Member, value: string) {
    const trimmed = value.trim()
    const next = trimmed.length === 0 ? null : trimmed
    if ((member.note || null) === next) return
    const { data, error } = await useMyFetch(
        `/organizations/${organizationId}/members/${member.id}`,
        { method: 'PUT', body: { note: next } }
    )
    if (error.value) {
        const detail = (error.value as any)?.data?.detail || 'Failed to save note'
        toast.add({ title: typeof detail === 'string' ? detail : 'Failed to save note', color: 'red' })
        return
    }
    member.note = (data.value as any)?.note ?? next
    toast.add({ title: 'Note saved', color: 'green' })
}

const copyingId = ref<string | null>(null)
async function copyInviteLink(member: Member) {
    copyingId.value = member.id
    try {
        const { data, error } = await useMyFetch(`/organizations/${organizationId}/members/${member.id}/invite-link`)
        if (error.value) {
            const detail = (error.value as any)?.data?.detail || t('settings.members.failedToCopyLink')
            toast.add({ title: typeof detail === 'string' ? detail : t('settings.members.failedToCopyLink'), color: 'red' })
            return
        }
        const url = (data.value as any)?.url
        if (!url) {
            toast.add({ title: t('settings.members.failedToCopyLink'), color: 'red' })
            return
        }
        const regenerated = (data.value as any)?.regenerated
        try {
            await copyText(url)
            toast.add({
                title: regenerated ? t('settings.members.linkRegenerated') : t('settings.members.linkCopied'),
                color: 'green',
            })
        } catch {
            // Clipboard blocked (insecure context) — show the link so it can be copied manually.
            window.prompt(t('settings.members.copyLink'), url)
        }
        // If we minted a fresh token (expired invite), refresh so the row drops
        // its Expired badge and shows the new window.
        if (regenerated) {
            const refreshed = await useMyFetch(`/organizations/${organizationId}/members`)
            members.value = (refreshed.data.value || []) as Member[]
        }
    } catch (e: any) {
        toast.add({ title: e?.data?.detail || t('settings.members.failedToCopyLink'), color: 'red' })
    } finally {
        copyingId.value = null
    }
}

const resendingId = ref<string | null>(null)
async function resendInvite(member: Member) {
    resendingId.value = member.id
    try {
        const { data, error } = await useMyFetch(`/organizations/${organizationId}/members/${member.id}/resend`, { method: 'POST' })
        if (error.value) {
            const detail = (error.value as any)?.data?.detail || t('settings.members.failedToResend')
            toast.add({ title: typeof detail === 'string' ? detail : t('settings.members.failedToResend'), color: 'red' })
            return
        }
        const status = (data.value as any)?.invite_email_status
        if (status === 'sent') {
            toast.add({ title: t('settings.members.inviteResent'), color: 'green' })
        } else if (status === 'skipped_no_smtp') {
            toast.add({ title: t('settings.members.inviteResentNoSmtp'), color: 'yellow' })
        } else {
            toast.add({ title: t('settings.members.inviteResentFailed'), color: 'yellow' })
        }
        const refreshed = await useMyFetch(`/organizations/${organizationId}/members`)
        members.value = (refreshed.data.value || []) as Member[]
    } catch (e: any) {
        toast.add({ title: e?.data?.detail || t('settings.members.failedToResend'), color: 'red' })
    } finally {
        resendingId.value = null
    }
}

const revokeTarget = ref<Member | null>(null)
const revokeModalOpen = ref(false)
const revokingSessions = ref(false)
const { getErrorMessage } = useErrorMessage()

async function revokeMemberSessions() {
    if (!revokeTarget.value || revokingSessions.value) return
    revokingSessions.value = true
    try {
        const { error } = await useMyFetch(`/organizations/${organizationId}/members/${revokeTarget.value.id}/sign-out`, { method: 'POST' })
        if (error.value) throw error.value
        revokeModalOpen.value = false
        toast.add({ title: t('settings.members.sessionsRevoked'), color: 'green' })
    } catch (error) {
        toast.add({ title: t('common.error'), description: getErrorMessage(error, t('settings.members.failedToRevokeSessions')), color: 'red' })
    } finally {
        revokingSessions.value = false
    }
}

// Row actions, as one menu: pending invites can be re-sent or their link
// copied; joined members can have sessions revoked; anyone can be removed.
function memberActions(member: Member) {
    const groups: any[][] = []
    const main: any[] = []
    if (!member.user && useCan('update_organization_members')) {
        main.push({ label: t('settings.members.copyLink'), icon: 'i-heroicons-link', click: () => copyInviteLink(member), disabled: copyingId.value === member.id })
        main.push({ label: t('settings.members.resend'), icon: 'i-heroicons-paper-airplane', click: () => resendInvite(member), disabled: resendingId.value === member.id })
    }
    if (member.user && useCan('manage_members')) {
        main.push({ label: t('settings.members.revokeSessions'), icon: 'i-heroicons-arrow-right-on-rectangle', click: () => { revokeTarget.value = member; revokeModalOpen.value = true } })
    }
    if (main.length) groups.push(main)
    if (useCan('remove_organization_members')) {
        groups.push([{ label: t('settings.members.remove'), icon: 'i-heroicons-trash', class: 'text-red-600 dark:text-red-400', iconClass: 'text-red-500', click: () => removeMember(member) }])
    }
    return groups
}

const removeMember = async (member: Member) => {
    const name = member.user?.name || member.email || ''
    // In a single-organization install, removing a registered member is also
    // their last membership, which deactivates the account — say so, since
    // "remove from the organization" undersells losing the sign-in.
    const confirmed = window.confirm(
        deactivatesAccountOnRemoval(member)
            ? t('settings.members.confirmRemoveAndDeactivate', { name })
            : t('settings.members.confirmRemove', { name })
    )
    if (!confirmed) return

    try {
        const response = await useMyFetch(`/organizations/${organizationId}/members/${member.id}`, {
            method: 'DELETE'
        })

        if (response.error.value) {
            // Typed errors (e.g. a license seat limit, HTTP 402) localize via error_code.
            const errorDetail = getErrorMessage(response.error.value, t('settings.members.failedToRemove'))
            toast.add({
                title: t('common.error'),
                description: errorDetail || t('settings.members.failedToRemove'),
                color: 'red'
            })
            throw new Error(errorDetail || t('settings.members.failedToRemove'))
        }

        const updatedMembers = await useMyFetch(`/organizations/${organizationId}/members`)
        members.value = (updatedMembers.data.value || []) as Member[]

        toast.add({
            title: t('common.success'),
            description: t('settings.members.successRemoved', { name }),
            color: 'green'
        })
    } catch (error: any) {
        const errorDetail = error.data?.detail || error.message
        toast.add({
            title: t('common.error'),
            description: errorDetail || t('settings.members.failedToRemove'),
            color: 'red'
        })
    }
}

// Invites every address in the field with the same roles, groups and quota.
// The modal stays open (spinner; a progress bar for a batch) until all are
// done, then closes like a single invite. Addresses the server refused stay
// in the field, marked with the reason, so nothing has to be retyped.
const inviteMember = async () => {
    if (inviteLoading.value) return
    inviteEmailsRef.value?.commit()
    await nextTick()
    if (!canSendInvites.value) return
    const emails = [...inviteForm.value.emails]
    if (!emails.length) return

    inviteLoading.value = true
    inviteSendErrors.value = {}
    inviteProgress.value = { done: 0, total: emails.length }
    const sent: string[] = []
    const failed: Record<string, string> = {}
    try {
        // Shared by every invite in the batch. Attributes identify one person,
        // so they ride only on a single invite.
        const shared: Record<string, any> = { organization_id: organizationId }
        if (availableRoles.value.length) shared.role_ids = inviteForm.value.role_ids
        else shared.role = inviteForm.value.role
        if (canManageGroups.value && inviteForm.value.group_ids.length) shared.group_ids = inviteForm.value.group_ids
        if (emails.length === 1) shared.custom_attributes = inviteForm.value.custom_attributes
        const quotaPolicyId = showQuotaColumn.value ? inviteForm.value.quota_policy_id : null

        const unstarted = await runPool(emails, INVITE_CONCURRENCY, async (email) => {
            try {
                // Roles and groups go in the invite request itself: the backend
                // applies them in the same transaction (to the user if the email
                // already has an account, else to the pending invite).
                const response = await useMyFetch(`/organizations/${organizationId}/members`, {
                    method: 'POST',
                    body: { ...shared, email },
                })
                if (response.error.value) {
                    // Typed errors (e.g. a license seat limit, HTTP 402) localize via error_code.
                    failed[email] = getErrorMessage(response.error.value, t('settings.members.failedToInvite'))
                    // Out of seats: the rest would fail the same way.
                    const status = (response.error.value as any)?.statusCode ?? (response.error.value as any)?.status
                    if (status === 402) return 'stop'
                    return
                }
                sent.push(email)
                const created = response.data.value as any
                // Pre-assign a quota policy (enterprise only). An email that already
                // has an account becomes a registered member, addressed by user id.
                if (created?.id && quotaPolicyId) {
                    const principal = memberQuotaPrincipal(created as Member)
                    const qr = await useMyFetch(`/organizations/${organizationId}/usage-policy-assignments/principal`, {
                        method: 'PUT',
                        body: { principal_type: principal.type, principal_id: principal.id, policy_id: quotaPolicyId },
                    })
                    if (qr.error?.value) {
                        const detail = (qr.error.value as any).data?.detail || t('quotaPolicies.failedToSave')
                        toast.add({ title: detail, color: 'red' })
                    }
                }
            } finally {
                inviteProgress.value = { ...inviteProgress.value, done: inviteProgress.value.done + 1 }
            }
        })
        // Not attempted after a seat-limit stop: same reason as the one that stopped it.
        const stopReason = Object.values(failed).pop() || t('settings.members.failedToInvite')
        for (const email of unstarted) failed[email] = stopReason

        if (sent.length) {
            // Refresh members, groups and quotas so the new pending rows reflect them.
            const membersResponse = await useMyFetch(`/organizations/${organizationId}/members`)
            members.value = (membersResponse.data.value || []) as Member[]
            await loadGroups()
            await loadUsagePolicies()
        }

        const failedEmails = emails.filter(e => failed[e])
        if (!failedEmails.length) {
            toast.add({
                title: t('common.success'),
                description: sent.length === 1
                    ? t('settings.members.successInvited', { email: sent[0] })
                    : t('settings.members.successInvitedMany', { count: sent.length }, sent.length),
                color: 'green'
            })
            inviteForm.value = emptyInviteForm()
            inviteEditorKey.value++
            inviteModalOpen.value = false
            return
        }

        // Keep only what didn't go through, each chip carrying its reason.
        inviteSendErrors.value = failed
        inviteForm.value.emails = failedEmails
        toast.add(sent.length
            ? { title: t('settings.members.invitePartial', { sent: sent.length, total: emails.length }), color: 'orange' }
            : {
                title: t('common.error'),
                description: failedEmails.length === 1 ? failed[failedEmails[0]] : t('settings.members.inviteNoneSent'),
                color: 'red',
            })
    } catch (error) {
        console.error('Failed to invite members:', error)
        toast.add({ title: t('common.error'), description: t('settings.members.failedToInvite'), color: 'red' })
    } finally {
        inviteLoading.value = false
        inviteProgress.value = { done: 0, total: 0 }
    }
}
</script>
