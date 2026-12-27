<template>
    <div class="text-sm">
        <!--
          Access notice — the current user's own standing on this agent, kept
          OUT of the members list. The list below means exactly one thing:
          "these are the grants on this agent". A user whose access comes from
          org admin / ownership rather than a grant is not a member, and saying
          so here (once, at the top) is the only honest place for it.
        -->
        <div
            v-if="ready && accessNotice"
            class="px-6 py-2.5 border-b border-gray-100 dark:border-gray-800 flex items-start justify-between gap-3"
        >
            <p class="text-2xs leading-relaxed text-gray-500 dark:text-gray-400">
                <span class="font-medium text-gray-700 dark:text-gray-300">{{ accessNotice.title }}</span>
                {{ accessNotice.detail }}
            </p>
            <button
                v-if="accessNotice.canJoin"
                @click="joinAgent"
                :disabled="joining"
                class="shrink-0 h-7 px-2.5 rounded-lg border border-gray-200 dark:border-gray-800 text-gray-700 dark:text-gray-300 text-xs font-medium hover:bg-gray-50 dark:hover:bg-gray-800/50 disabled:opacity-50"
            >
                {{ joining ? 'Joining…' : 'Join agent' }}
            </button>
        </div>

        <div class="px-6 py-5 max-w-2xl">
        <div v-if="!ready" class="inline-flex items-center text-gray-500 dark:text-gray-400 text-xs">
            <Spinner class="w-4 h-4 me-2" />
            Loading settings…
        </div>

        <div v-else>
            <!-- General -->
            <div class="border-b border-gray-100 dark:border-gray-800 pb-5 mb-5">
                <div class="text-2xs font-semibold uppercase tracking-wider text-ink-muted mb-2">General</div>

                <!-- Icon -->
                <label class="block text-2xs text-ink-muted mb-1">Icon</label>
                <AgentIconPicker
                    :model-value="form.icon"
                    :icon-token="integration?.icon_token"
                    :type="integration?.type || integration?.connections?.[0]?.type"
                    :connector-key="integration?.connections?.[0]?.connector_key"
                    :connections="integration?.connections || []"
                    :disabled="!canManageDs || saving.icon"
                    @change="saveIcon"
                    class="mb-4"
                />

                <label class="block text-2xs text-ink-muted mb-1">Agent name</label>
                <div class="flex items-center gap-2">
                    <input
                        v-model="form.name"
                        type="text"
                        :disabled="!canManageDs"
                        class="flex-1 h-8 px-2 text-xs bg-gray-50 border border-gray-200 rounded-md outline-none focus:border-gray-400 focus:bg-white disabled:opacity-60 dark:bg-gray-800 dark:border-gray-700 dark:text-gray-100 dark:placeholder-gray-500"
                        placeholder="Name"
                    />
                    <button
                        v-if="canManageDs"
                        @click="saveName"
                        :disabled="saving.name || form.name.trim() === '' || form.name === original.name"
                        class="h-8 px-3 rounded-lg bg-gray-900 text-white text-xs font-medium hover:bg-black disabled:opacity-40 disabled:cursor-not-allowed"
                    >
                        {{ saving.name ? 'Saving…' : 'Save' }}
                    </button>
                </div>
            </div>

            <!-- Access -->
            <div class="border-b border-gray-100 dark:border-gray-800 pb-5 mb-5">
                <div class="text-2xs font-semibold uppercase tracking-wider text-ink-muted mb-2">Access</div>
                <div class="flex items-center gap-3">
                    <UToggle v-model="form.isPublic" @update:model-value="onTogglePublic" :disabled="!canManageDs" />
                    <span class="text-2xs text-ink-muted">
                        Public access allows all organization members to use this agent.
                    </span>
                </div>
            </div>

            <!-- Members & your access -->
            <div class="border-b border-gray-100 dark:border-gray-800 pb-5 mb-5">
                <div class="flex items-center justify-between mb-2">
                    <div class="text-2xs font-semibold uppercase tracking-wider text-ink-muted">Members</div>
                    <button
                        v-if="canManageDsMembers"
                        @click="openAdd"
                        class="h-7 px-2.5 rounded-lg border border-gray-200 dark:border-gray-800 text-gray-700 dark:text-gray-300 text-xs font-medium hover:bg-gray-50 dark:hover:bg-gray-800/50"
                    >
                        {{ t('agentAccess.addMember') }}
                    </button>
                </div>
                <p class="text-2xs text-ink-muted mb-3">{{ t('agentAccess.membersHint') }}</p>

                <div class="space-y-1">
                    <div v-if="form.isPublic" class="flex items-center justify-between gap-3 rounded-md bg-surface-subtle border border-line px-3 py-2" data-testid="agent-public-access">
                        <span class="text-xs text-ink-2">{{ t('agentAccess.everyone') }}</span>
                        <span class="text-xs text-ink-muted">{{ t('agentAccess.query') }}</span>
                    </div>
                    <div
                        v-for="m in memberRows"
                        :key="m.grant_id"
                        data-testid="agent-member-row"
                        class="rounded-md border border-gray-100 dark:border-gray-800 px-3 py-2 hover:bg-gray-50 dark:hover:bg-gray-800/50"
                    >
                        <div class="flex flex-wrap items-start justify-between gap-2">
                            <div class="min-w-0 flex items-start gap-1.5">
                                <UIcon :name="principalIcon(m)" class="w-3.5 h-3.5 text-ink-muted flex-shrink-0 mt-0.5" />
                                <div class="min-w-0">
                                    <div class="flex flex-wrap items-center gap-1.5">
                                        <span class="text-xs font-medium text-gray-900 dark:text-white">{{ principalDisplayName(m) }}</span>
                                        <UBadge v-if="isSelf(m)" size="xs" color="blue" variant="subtle">{{ t('agentAccess.youLabel') }}</UBadge>
                                        <UBadge v-if="isOwnerPrincipal(m)" size="xs" color="amber" variant="subtle" :title="t('agentAccess.ownerBadge')">{{ t('agentAccess.ownerLabel') }}</UBadge>
                                        <template v-if="m.principal_type === 'group'">
                                            <span class="text-2xs text-ink-muted">({{ groupMemberCount(m) }} {{ groupMemberCount(m) === 1 ? 'member' : 'members' }})</span>
                                            <button
                                                @click="toggleGroupExpand(m.principal_id)"
                                                class="w-4 h-4 flex items-center justify-center rounded text-ink-muted hover:text-gray-600 dark:hover:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-800/70 text-xs leading-none"
                                            >
                                                {{ expandedGroups.has(m.principal_id) ? '−' : '+' }}
                                            </button>
                                        </template>
                                    </div>
                                    <div class="text-2xs text-ink-muted break-all" v-if="principalEmail(m)">{{ principalEmail(m) }}</div>
                                    <!-- Expanded group members -->
                                    <div v-if="m.principal_type === 'group' && expandedGroups.has(m.principal_id)" class="mt-1.5 ps-1 space-y-1">
                                        <div
                                            v-for="gm in (groupMembers[m.principal_id] || [])"
                                            :key="gm.user_id"
                                            class="flex items-center gap-1.5 text-2xs text-ink-muted"
                                        >
                                            <UIcon name="i-heroicons-user" class="w-3 h-3 text-gray-300 dark:text-gray-600 flex-shrink-0" />
                                            <span>{{ gm.user_name || gm.user_email }}</span>
                                            <span v-if="gm.user_name && gm.user_email" class="text-ink-muted">{{ gm.user_email }}</span>
                                        </div>
                                        <div v-if="!groupMembers[m.principal_id]?.length" class="text-2xs text-ink-muted italic">No members</div>
                                    </div>
                                    <p v-if="isOwnerPrincipal(m)" class="mt-1 text-2xs text-ink-muted">{{ t('agentAccess.ownerHint') }}</p>
                                </div>
                            </div>
                            <div class="flex shrink-0 items-center gap-2">
                                <UButton
                                    v-if="canManageDsMembers && !isOwnerPrincipal(m)"
                                    size="xs" color="white" trailing-icon="i-heroicons-chevron-down-20-solid"
                                    :aria-label="t('agentAccess.editFor', { name: principalDisplayName(m) })"
                                    @click="openEdit(m)"
                                >{{ memberAccessLabel(m) }}</UButton>
                                <span v-else class="text-xs text-ink-muted">{{ memberAccessLabel(m) }}</span>
                                <UButton
                                    v-if="canManageDsMembers && !isSelf(m) && !isOwnerPrincipal(m)"
                                    size="xs" color="white"
                                    :title="t('agentAccess.removeHint')"
                                    @click="removeMember(m)"
                                >{{ t('agentAccess.remove') }}</UButton>
                            </div>
                        </div>
                    </div>
                    <div v-if="memberRows.length === 0" class="rounded-md border border-gray-100 dark:border-gray-800 px-3 py-3 text-2xs text-ink-muted text-center">
                        {{ t('agentAccess.noMembers') }}
                    </div>

                </div>

                <!--
                  Access that does not come from a grant on this agent: folder
                  and connection grants. Read-only here; it is changed at the
                  source, so these rows carry no edit or remove control.
                -->
                <div v-if="inheritedRows.length || inheritedHidden" class="mt-4" data-testid="agent-inherited-access">
                    <div class="text-2xs font-semibold uppercase tracking-wider text-ink-muted mb-1">{{ t('agentAccess.inherited') }}</div>
                    <p class="text-2xs text-ink-muted mb-3">{{ t('agentAccess.inheritedHint') }}</p>
                    <div class="space-y-1">
                        <div
                            v-for="p in inheritedRows"
                            :key="p.source_type + p.source_id + p.principal_type + p.principal_id"
                            data-testid="agent-inherited-row"
                            class="rounded-md border border-dashed border-line px-3 py-2"
                        >
                            <div class="flex flex-wrap items-start justify-between gap-2">
                                <div class="min-w-0 flex items-start gap-1.5">
                                    <UIcon :name="principalIcon(p)" class="w-3.5 h-3.5 text-ink-muted flex-shrink-0 mt-0.5" />
                                    <div class="min-w-0">
                                        <div class="flex flex-wrap items-center gap-1.5">
                                            <span class="text-xs font-medium text-ink">{{ p.principal_name }}</span>
                                            <UBadge v-if="isSelf(p)" size="xs" color="blue" variant="subtle">{{ t('agentAccess.youLabel') }}</UBadge>
                                            <template v-if="p.principal_type === 'group'">
                                                <span class="text-2xs text-ink-muted">({{ groupMemberCount(p) }} {{ groupMemberCount(p) === 1 ? 'member' : 'members' }})</span>
                                                <button
                                                    @click="toggleGroupExpand(p.principal_id)"
                                                    class="w-4 h-4 flex items-center justify-center rounded text-ink-muted hover:bg-surface-muted text-xs leading-none"
                                                >
                                                    {{ expandedGroups.has(p.principal_id) ? '−' : '+' }}
                                                </button>
                                            </template>
                                        </div>
                                        <div v-if="p.principal_email" class="text-2xs text-ink-muted break-all">{{ p.principal_email }}</div>
                                        <div v-if="p.principal_type === 'group' && expandedGroups.has(p.principal_id)" class="mt-1.5 ps-1 space-y-1">
                                            <div
                                                v-for="gm in (groupMembers[p.principal_id] || [])"
                                                :key="gm.user_id"
                                                class="flex items-center gap-1.5 text-2xs text-ink-muted"
                                            >
                                                <UIcon name="i-heroicons-user" class="w-3 h-3 flex-shrink-0" />
                                                <span>{{ gm.user_name || gm.user_email }}</span>
                                                <span v-if="gm.user_name && gm.user_email">{{ gm.user_email }}</span>
                                            </div>
                                        </div>
                                    </div>
                                </div>
                                <div class="shrink-0 text-end">
                                    <div class="text-xs text-ink-muted">{{ t('agentAccess.' + p.access) }}</div>
                                    <div class="flex items-center justify-end gap-1 text-2xs text-ink-muted">
                                        <UIcon :name="p.source_type === 'folder' ? 'i-heroicons-folder' : 'i-heroicons-circle-stack'" class="w-3 h-3 flex-shrink-0" />
                                        <NuxtLink v-if="p.source_type === 'folder'" :to="'/agents/folders/' + p.source_id" class="break-all underline decoration-dotted underline-offset-2 hover:text-ink">{{ t('agentAccess.viaFolder', { name: p.source_name }) }}</NuxtLink>
                                        <span v-else class="break-all">{{ t('agentAccess.viaConnection', { name: p.source_name }) }}</span>
                                    </div>
                                </div>
                            </div>
                        </div>
                        <p v-if="inheritedHidden" class="text-2xs text-ink-muted" data-testid="agent-inherited-hidden">{{ t('agentAccess.inheritedHidden') }}</p>
                    </div>
                </div>
            </div>

            <!-- Permission mode cap: the strictest mode a report using this agent may run in -->
            <div class="border-b border-gray-100 dark:border-gray-800 pb-5 mb-5" data-testid="agent-permission-cap">
                <label for="agent-permission-cap" class="block text-2xs font-semibold uppercase tracking-wider text-ink-muted mb-2">{{ t('agentAccess.permissionCap.title') }}</label>
                <USelect
                    id="agent-permission-cap"
                    :model-value="form.permissionCap"
                    :options="permissionCapOptions"
                    :disabled="!canManageDs || saving.permissionCap"
                    size="sm"
                    class="max-w-[16rem]"
                    data-testid="agent-permission-cap-select"
                    @update:model-value="onPermissionCapChange"
                />
                <p class="text-2xs text-ink-muted mt-2">{{ t('agentAccess.permissionCap.hint') }}</p>
            </div>

            <!-- PII policy for this agent (enterprise; agent managers) -->
            <AgentPiiPolicyControl v-if="canManageDs && hasFeature('pii_protection')" :agent-id="agentId" />

            <!-- Channels (MCP / Slack / …) — moved to the bottom -->
            <div v-if="connectedChannels.length > 0" class="border-b border-gray-100 dark:border-gray-800 pb-5 mb-5">
                <div class="text-2xs font-semibold uppercase tracking-wider text-ink-muted mb-2">Channels</div>
                <p class="text-2xs text-ink-muted mb-3">Choose which connected channels can query this agent. Disabled channels won't see it.</p>
                <div class="space-y-2">
                    <div v-for="ch in connectedChannels" :key="ch.key" class="flex items-center gap-3">
                        <UToggle
                            :model-value="channelAvailability[ch.key] !== false"
                            :disabled="!canManageDs || savingChannels"
                            @update:model-value="onToggleChannel(ch.key, $event)"
                        />
                        <span class="inline-flex items-center gap-1.5 text-2xs text-gray-600 dark:text-gray-400">
                            <img v-if="channelIcon(ch.key).img" :src="channelIcon(ch.key).img" :alt="ch.name" class="w-3.5 h-3.5" />
                            <McpIcon v-else-if="channelIcon(ch.key).mcp" class="w-3.5 h-3.5 text-gray-600 dark:text-gray-400" />
                            <UIcon v-else :name="channelIcon(ch.key).uicon" class="w-3.5 h-3.5 text-ink-muted" />
                            {{ ch.name }}
                        </span>
                    </div>
                </div>
            </div>

            <!-- Danger zone (last section, no border) -->
            <div v-if="canManageDs">
                <div class="text-2xs font-semibold uppercase tracking-wider text-ink-muted mb-2">{{ t('agentAccess.dangerZone') }}</div>
                <!--
                  Handing the agent to someone else. Only the owner and full
                  admins may (the server enforces it too); another manager sees
                  the owner in the members list but not this control.
                -->
                <div v-if="canTransfer" class="mb-5" data-testid="agent-transfer">
                    <div class="text-xs font-medium text-ink">{{ t('agentAccess.transfer.section') }}</div>
                    <p v-if="ownerUserId" class="text-2xs text-ink-muted mt-0.5" data-testid="agent-transfer-owner">
                        {{ t('agentAccess.transfer.owner', { name: ownerDisplayName }) }}
                    </p>
                    <p v-if="ownerLeft" class="mt-1 text-2xs text-amber-700 dark:text-amber-300" data-testid="agent-transfer-owner-left">
                        {{ t('agentAccess.transfer.ownerLeft') }}
                    </p>
                    <p class="text-2xs text-ink-muted mt-1 mb-2">{{ t('agentAccess.transfer.hint') }}</p>
                    <UButton
                        size="xs" color="white" icon="i-heroicons-arrows-right-left"
                        data-testid="agent-transfer-open"
                        @click="openTransfer"
                    >{{ t('agentAccess.transfer.open') }}</UButton>
                </div>
                <p class="text-2xs text-ink-muted mb-2">Removing this agent will disconnect it from the data source. You can reconnect later.</p>
                <button
                    @click="showDelete = true"
                    class="h-8 px-3 rounded-lg border border-red-200 dark:border-red-500/30 text-red-600 dark:text-red-400 text-xs font-medium hover:bg-red-50 dark:hover:bg-red-500/10"
                >
                    Remove agent
                </button>
            </div>
        </div>
        </div>

        <!-- Shared add/edit access dialog -->
        <UModal v-model="showAddModal" :ui="{ width: 'sm:max-w-md' }">
            <div class="p-4">
                <div class="text-sm font-medium text-gray-900 dark:text-white mb-4">
                    {{ editingMember ? t('agentAccess.editFor', { name: principalDisplayName(editingMember) }) : t('agentAccess.addTo', { name: integration?.name || t('agentAccess.thisAgent') }) }}
                </div>

                <!--
                  One search over users and groups. The principal type is a
                  property of the row, not a mode the user has to pick first.
                -->
                <template v-if="!editingMember">
                    <label class="block text-2xs text-ink-muted mb-1">{{ t('agentAccess.who') }}</label>
                    <USelectMenu
                        v-model="selectedPrincipals"
                        :options="principalOptions"
                        multiple
                        searchable
                        :searchable-placeholder="isEnterprise ? 'Search people or groups…' : 'Search people…'"
                        option-attribute="label"
                        value-attribute="key"
                        class="w-full"
                        :search-attributes="['label','sub']"
                    >
                        <template #option="{ option }">
                            <UIcon
                                :name="option.type === 'group' ? 'i-heroicons-user-group' : 'i-heroicons-user'"
                                class="w-3.5 h-3.5 text-ink-muted shrink-0"
                            />
                            <span class="truncate">{{ option.label }}</span>
                            <span v-if="option.sub" class="text-ink-muted truncate">{{ option.sub }}</span>
                    </template>
                </USelectMenu>
                </template>

                <!--
                  Access tiers, not a flat checkbox grid. Each tier is a strict
                  superset of the one above, which is what RESOURCE_PERM_IMPLIES
                  encodes on the backend — `manage` already implies the rest, so
                  offering it as a sibling checkbox of what it contains only
                  invited meaningless combinations.
                -->
                <div class="mt-4">
                    <label class="block text-2xs text-ink-muted mb-1.5">{{ t('agentAccess.access') }}</label>
                    <div class="space-y-0.5" role="radiogroup" :aria-label="t('agentAccess.access')">
                        <button
                            v-for="tier in ACCESS_TIERS"
                            :key="tier.key"
                            type="button"
                            @click="selectTier(tier.key)"
                            role="radio"
                            :aria-checked="activeTier === tier.key"
                            class="w-full flex items-start gap-2 px-2 py-1.5 rounded-md text-start hover:bg-gray-50 dark:hover:bg-gray-800/50"
                        >
                            <span
                                class="mt-0.5 w-3.5 h-3.5 rounded-full border flex items-center justify-center shrink-0"
                                :class="activeTier === tier.key
                                    ? 'border-gray-900 dark:border-white'
                                    : 'border-gray-300 dark:border-gray-700'"
                            >
                                <span v-if="activeTier === tier.key" class="w-1.5 h-1.5 rounded-full bg-gray-900 dark:bg-white" />
                            </span>
                            <span class="min-w-0">
                                <span class="block text-xs text-gray-900 dark:text-white">{{ tier.label }}</span>
                                <span class="block text-2xs text-gray-500 dark:text-gray-400">{{ tier.hint }}</span>
                            </span>
                        </button>
                    </div>

                    <!-- Escape hatch for the rare custom grant. Collapsed by default. -->
                    <button
                        type="button"
                        @click="showAdvancedPerms = !showAdvancedPerms"
                        :aria-expanded="showAdvancedPerms"
                        class="mt-2 inline-flex items-center gap-1 text-2xs text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-200"
                    >
                        {{ t('agentAccess.advanced') }}
                        <UIcon
                            name="i-heroicons-chevron-down"
                            class="w-3 h-3 transition-transform"
                            :class="showAdvancedPerms ? 'rotate-180' : ''"
                        />
                    </button>
                    <div v-if="showAdvancedPerms" class="mt-2 flex flex-wrap gap-x-4 gap-y-2">
                        <label
                            v-for="perm in shownPermOptions"
                            :key="perm"
                            class="flex items-center gap-1.5 text-xs cursor-pointer"
                        >
                            <UCheckbox
                                :model-value="addPermissions.includes(perm)"
                                @update:model-value="toggleAddPermission(perm, $event)"
                            />
                            {{ formatPermission(perm) }}
                        </label>
                    </div>
                </div>

                <div class="flex justify-end gap-2 mt-5">
                    <UButton @click="showAddModal = false" color="white" :disabled="adding">{{ t('agentAccess.cancel') }}</UButton>
                    <button @click="saveAccess" :disabled="addDisabled || adding" class="h-8 px-3 rounded-lg bg-gray-900 text-white text-xs font-medium hover:bg-black disabled:opacity-50">
                        {{ adding ? t('agentAccess.saving') : editingMember ? t('agentAccess.save') : addButtonLabel }}
                    </button>
                </div>
            </div>
        </UModal>

        <!-- Transfer ownership -->
        <UModal v-model="showTransfer" :ui="{ width: 'sm:max-w-md' }">
            <div class="p-5" data-testid="agent-transfer-dialog">
                <div class="text-sm font-medium text-ink">
                    {{ t('agentAccess.transfer.dialogTitle', { name: integration?.name || t('agentAccess.thisAgent') }) }}
                </div>
                <label class="block text-2xs text-ink-muted mt-4 mb-1">{{ t('agentAccess.transfer.newOwner') }}</label>
                <USelectMenu
                    v-model="transferTo"
                    :options="transferTargets"
                    searchable
                    value-attribute="id"
                    option-attribute="label"
                    :search-attributes="['label', 'sub']"
                    :searchable-placeholder="t('agentAccess.transfer.pickPerson')"
                    :disabled="!transferTargets.length"
                    class="w-full"
                    data-testid="agent-transfer-person"
                >
                    <template #label>
                        <span class="truncate text-xs" :class="transferTo ? 'text-ink' : 'text-ink-subtle'">
                            {{ transferTargets.find(o => o.id === transferTo)?.label || t('agentAccess.transfer.pickPerson') }}
                        </span>
                    </template>
                    <template #option="{ option }">
                        <UIcon name="i-heroicons-user" class="w-3.5 h-3.5 text-ink-muted shrink-0" />
                        <span class="truncate">{{ option.label }}</span>
                        <span v-if="option.sub" class="text-ink-muted truncate">{{ option.sub }}</span>
                    </template>
                </USelectMenu>
                <p v-if="!transferTargets.length" class="mt-2 text-2xs text-ink-muted">{{ t('agentAccess.transfer.noTargets') }}</p>
                <ul class="mt-4 space-y-1.5 ps-4 list-disc text-xs text-ink-2" data-testid="agent-transfer-effects">
                    <li>{{ t('agentAccess.transfer.effectNewOwner') }}</li>
                    <li v-if="ownerUserId && !ownerLeft">
                        {{ isCurrentOwner ? t('agentAccess.transfer.effectKeepYou') : t('agentAccess.transfer.effectKeepOther', { name: ownerDisplayName }) }}
                    </li>
                    <li>{{ t('agentAccess.transfer.effectUnchanged') }}</li>
                </ul>
                <div class="flex justify-end gap-2 mt-5">
                    <UButton color="white" :disabled="transferring" @click="showTransfer = false">{{ t('agentAccess.cancel') }}</UButton>
                    <UButton
                        color="black"
                        :loading="transferring"
                        :disabled="!transferTo"
                        data-testid="agent-transfer-confirm"
                        @click="confirmTransfer"
                    >{{ transferring ? t('agentAccess.transfer.transferring') : t('agentAccess.transfer.confirm') }}</UButton>
                </div>
            </div>
        </UModal>

        <!-- Delete confirmation modal -->
        <UModal v-model="showDelete" :ui="{ width: 'sm:max-w-md' }">
            <div class="p-5">
                <div class="text-sm font-medium text-gray-900 dark:text-white">Remove agent?</div>
                <div class="text-xs text-gray-500 dark:text-gray-400 mt-2">This will remove the agent and disconnect it from the data source. You can reconnect later.</div>
                <div class="text-xs text-gray-500 dark:text-gray-400 mt-2">Instructions, saved queries and eval cases that exist only on this agent are deleted with it, along with its instruction folders. Anything shared with other agents is kept on those agents.</div>
                <div v-if="deleteDashboards.total" class="mt-3 flex flex-col gap-1 text-xs" data-testid="agent-delete-dashboards">
                    <p class="text-amber-700 dark:text-amber-300">{{ $t('entityDashboards.agentDelete', { n: deleteDashboards.total }) }}</p>
                    <ul v-if="deleteDashboards.dashboards.length" class="flex flex-col gap-0.5">
                        <li v-for="d in deleteDashboards.dashboards" :key="d.id">
                            <a :href="d.link" target="_blank" class="font-medium text-gray-800 dark:text-gray-200 hover:underline" dir="auto">{{ d.title }}</a>
                        </li>
                    </ul>
                    <p v-if="deleteDashboards.hidden" class="text-2xs text-ink-muted">{{ $t('entityDashboards.hidden', { n: deleteDashboards.hidden }) }}</p>
                    <p class="text-2xs text-gray-500 dark:text-gray-400">{{ $t('entityDashboards.ownersTold') }}</p>
                </div>
                <div class="flex justify-end gap-2 mt-5">
                    <button @click="showDelete = false" class="h-8 px-3 rounded-lg border border-gray-200 dark:border-gray-800 text-gray-700 dark:text-gray-300 text-xs font-medium hover:bg-gray-50 dark:hover:bg-gray-800/50">Cancel</button>
                    <button @click="confirmDelete" :disabled="deleting" class="h-8 px-3 rounded-lg bg-red-600 text-white text-xs font-medium hover:bg-red-700 disabled:opacity-50">
                        {{ deleting ? 'Deleting…' : 'Delete' }}
                    </button>
                </div>
            </div>
        </UModal>
    </div>
</template>

<script setup lang="ts">
import { useCan, usePermissions } from '~/composables/usePermissions'
import { useEnterprise } from '~/ee/composables/useEnterprise'
import Spinner from '~/components/Spinner.vue'
import McpIcon from '~/components/icons/McpIcon.vue'
import AgentIconPicker from '~/components/AgentIconPicker.vue'
import AgentPiiPolicyControl from '~/components/datasources/AgentPiiPolicyControl.vue'

const props = defineProps<{ agentId: string }>()
const emit = defineEmits(['updated', 'deleted'])

const toast = useToast?.()
const { t } = useI18n()
const { organization } = useOrganization()
const { data: currentUser, getSession } = useAuth()

// Agent detail fetched directly (no parent `integration` provide())
const integration = ref<any>(null)
const loading = ref(true)

const form = reactive({
    name: '',
    isPublic: true,
    // Custom icon override token ("emoji:<grapheme>" | null).
    icon: null as string | null,
    // Permission mode cap: '' = no cap, else 'ask' | 'auto'.
    permissionCap: '' as '' | 'ask' | 'auto',
})

const original = reactive({
    name: '',
    isPublic: true
})

const saving = reactive({ name: false, public: false, icon: false, permissionCap: false })

const permissionCapOptions = computed(() => [
    { value: '', label: t('agentAccess.permissionCap.none') },
    { value: 'ask', label: t('agentAccess.permissionCap.ask') },
    { value: 'auto', label: t('agentAccess.permissionCap.auto') },
])

// ── Channel availability ─────────────────────────────────────────────────
interface ChannelInfo { key: string; name: string; connected: boolean }
const connectedChannels = ref<ChannelInfo[]>([])
const channelAvailability = ref<Record<string, boolean>>({})
const savingChannels = ref(false)

function channelIcon(key: string): { img?: string; mcp?: boolean; uicon?: string } {
    switch (key) {
        case 'slack': return { img: '/icons/slack.png' }
        case 'teams': return { img: '/icons/teams.png' }
        case 'whatsapp': return { img: '/icons/whatsapp.png' }
        case 'google_chat': return { img: '/icons/google_chat.png' }
        case 'email': return { uicon: 'i-heroicons-envelope' }
        case 'mcp': return { mcp: true }
        default: return { uicon: 'i-heroicons-chat-bubble-left-right' }
    }
}

async function loadChannels() {
    try {
        const { data } = await useMyFetch('/data_sources/connected_channels', { method: 'GET' })
        connectedChannels.value = ((data.value as ChannelInfo[]) || []).filter(c => c.connected)
    } catch {
        connectedChannels.value = []
    }
}

async function onToggleChannel(key: string, enabled: boolean) {
    if (!ready.value || savingChannels.value) return
    savingChannels.value = true
    // Build the full map across connected channels so the saved value is
    // self-contained (default true for any channel not explicitly set).
    const map: Record<string, boolean> = {}
    for (const c of connectedChannels.value) {
        map[c.key] = c.key === key ? enabled : (channelAvailability.value[c.key] !== false)
    }
    const ok = await updateDataSource({ channel_availability: map })
    if (ok) {
        channelAvailability.value = map
        if (integration.value) integration.value.channel_availability = map
        emit('updated')
    }
    savingChannels.value = false
}
const deleting = ref(false)
const ready = computed(() => !loading.value && !!integration.value)
const showDelete = ref(false)
// The published dashboards that read a saved query the delete removes.
const deleteDashboards = ref<{ dashboards: { id: string; title: string; link: string }[]; hidden: number; total: number }>(
  { dashboards: [], hidden: 0, total: 0 })
watch(showDelete, async (shown) => {
  deleteDashboards.value = { dashboards: [], hidden: 0, total: 0 }
  if (!shown) return
  const id = props.agentId
  if (!id) return
  try {
    const { data } = await useMyFetch<any>(`/data_sources/${id}/entity-dashboards`)
    if (data.value) deleteDashboards.value = data.value
  } catch { /* no list: the delete still goes ahead */ }
})
const adding = ref(false)
// Per-DS gates. The panel renders for any user with `view` access to the DS,
// but write controls require explicit per-DS grants.
const dsResource = computed(() => ({ type: 'data_source', id: props.agentId }))
const canManageDs = computed(() => useCan('manage', dsResource.value))
const canManageDsMembers = computed(() => useCan('manage', dsResource.value))

// ── Current user's standing on THIS agent ────────────────────────────────
// Rendered as a notice above the panel, never as a row in the members list —
// see `accessNotice` below.
const orgPerms = usePermissions()
const currentUserId = computed(() => (currentUser.value as any)?.id || null)
const ownerUserId = computed(() => integration.value?.owner_user_id || null)
const isFullAdmin = computed(() => orgPerms.value.includes('full_admin_access'))
const isOwnerPrincipal = (m: MemberGrant) =>
    m.principal_type === 'user' && !!ownerUserId.value && m.principal_id === ownerUserId.value
const isSelf = (m: PrincipalRef) =>
    m.principal_type === 'user' && !!currentUserId.value && m.principal_id === currentUserId.value

// Org-level permissions that imply per-agent management on EVERY agent —
// mirrors ORG_PERM_IMPLIES_RESOURCE.data_source on the backend. Holding one is
// authority without membership, which is exactly what the notice explains.
const ORG_WIDE_AGENT_PERMS = ['manage_instructions', 'manage_entities', 'manage_evals']
const hasOrgWideAgentPerm = computed(() =>
    ORG_WIDE_AGENT_PERMS.some(p => orgPerms.value.includes(p))
)

// Membership is an explicit grant — nothing else. A full admin is NOT a member
// of every agent (get_member_data_source_ids deliberately does not
// short-circuit on full_admin_access), which is why they can manage an agent
// that never shows up in their agent list or prompt picker.
const isMember = computed(() => members.value.some(m => isSelf(m)))

// Where the current user's authority comes from, most specific first.
//
// Deliberately no owner branch: creating an agent writes owner_user_id and a
// `manage` membership for the creator in the same breath (data_source_service
// create_data_source), and a transfer (agent_ownership_service) does the same
// for the new owner — so an owner is always a member and never reaches this
// notice. A branch for it could only ever fire on an owner whose grant was
// removed out from under them, which is a bug to fix at the Remove button, not
// a state to write copy for.
const authorityLabel = computed<string | null>(() => {
    if (isFullAdmin.value) return 'Viewing as org admin.'
    if (canManageDs.value) return 'Viewing as agent manager.'
    if (hasOrgWideAgentPerm.value) return 'Viewing with org-wide permissions.'
    return null
})

const joining = ref(false)
const justJoined = ref(false)

const accessNotice = computed<{ title: string; detail: string; canJoin: boolean } | null>(() => {
    const ds = integration.value
    if (ds?.inherited_folder_name && ds.inherited_folder_role) {
        return {
            title: t('sharedFolders.' + ds.inherited_folder_role),
            detail: t('sharedFolders.via', {name:ds.inherited_folder_name}),
            canJoin: false,
        }
    }
    if (justJoined.value) {
        return {
            title: "You're now a member of this agent.",
            detail: 'It will appear in your agent list and prompt picker.',
            canJoin: false,
        }
    }
    // A member is a normal row in the list below — nothing to explain.
    if (isMember.value) return null
    const title = authorityLabel.value
    if (!title) return null
    // Public agents are OR'd into every list server-side, so the visibility
    // warning would be false for them.
    if (form.isPublic) {
        return {
            title,
            detail: 'This agent is public, so everyone in the organization can query it.',
            canJoin: false,
        }
    }
    return {
        title,
        detail: "You aren't a member — it won't appear in your agent list or prompt picker.",
        // Joining POSTs a membership for yourself, which the backend gates on
        // `manage`; offering it without that would only produce a 403.
        canJoin: canManageDs.value,
    }
})

async function joinAgent() {
    if (joining.value || !currentUserId.value) return
    joining.value = true
    const { error } = await useMyFetch(`/data_sources/${props.agentId}/members`, {
        method: 'POST',
        body: { principal_type: 'user', principal_id: currentUserId.value },
    })
    if (!error?.value) {
        await loadMembers()
        // Held until reload so the banner doesn't just vanish, which reads as
        // the button having done nothing.
        justJoined.value = true
        toast?.add?.({ title: 'Joined agent' })
        emit('updated')
    } else {
        toast?.add?.({ title: 'Failed to join agent', color: 'red' })
    }
    joining.value = false
}

const { hasFeature } = useEnterprise()
const isEnterprise = computed(() => hasFeature('custom_roles'))

// Sourced from /permissions/registry to stay in sync with backend (loaded in onMounted)
const { isModelTrainingEnabled } = useOrgSettings()
const shownPermOptions = computed(() => dsPermOptions.value.filter(p => isModelTrainingEnabled.value || !['train_models', 'manage_models'].includes(p)))
const dsPermOptions = ref<string[]>([
    'manage_instructions', 'create_entities', 'manage_evals', 'train_models', 'manage_models', 'manage', 'manage_members'
])

async function loadDsPermOptions() {
    try {
        const { data } = await useMyFetch('/permissions/registry')
        const reg = data.value as any
        if (reg?.resource_permissions?.data_source) {
            dsPermOptions.value = reg.resource_permissions.data_source
        }
    } catch {
        // keep fallback defaults
    }
}

// ── Member types ────────────────────────────────────────────────────────

type PrincipalRef = { principal_type: string; principal_id: string }

interface MemberGrant {
    grant_id: string
    principal_type: string  // "user" | "group"
    principal_id: string
    principal_name?: string
    permissions: string[]
}

const members = ref<MemberGrant[]>([])

// Every grant on this agent, including the current user's own if they hold one.
// The list is the grants and nothing but the grants; authority that doesn't
// come from a grant is explained by `accessNotice` instead.
const memberRows = computed(() => members.value)

// Principals that reach the agent through a folder or connection grant rather
// than a grant on the agent. Read-only: the access is changed at its source.
interface InheritedPrincipal {
    principal_type: string
    principal_id: string
    principal_name?: string
    principal_email?: string
    access: 'query' | 'manage'
    source_type: 'folder' | 'connection'
    source_id: string
    source_name: string
}
const inheritedRows = ref<InheritedPrincipal[]>([])
const inheritedHidden = ref(false)

// User/group/role lookup data
const allUsers = ref<{ id: string; display_name: string; email?: string }[]>([])
const usersLoaded = ref(false)
const allGroups = ref<{ id: string; name: string; member_count: number }[]>([])
const allRoles = ref<{ id: string; name: string }[]>([])
const expandedGroups = ref<Set<string>>(new Set())
const groupMembers = ref<Record<string, { user_id: string; user_name: string; user_email: string }[]>>({})

// ── Load the agent detail itself ─────────────────────────────────────────

async function fetchIntegration({ quiet = false }: { quiet?: boolean } = {}) {
    if (!quiet) loading.value = true
    try {
        const { data, error } = await useMyFetch(`/data_sources/${props.agentId}`, { method: 'GET' })
        if (!error?.value) {
            integration.value = data.value
        }
    } catch {
        // ignore
    } finally {
        loading.value = false
    }
}

// Initialize form from fetched agent detail
watch(integration, (ds) => {
    if (ds) {
        form.name = ds?.name || ''
        form.isPublic = ds?.is_public ?? false
        form.icon = ds?.icon ?? null
        form.permissionCap = ['ask', 'auto'].includes(ds?.max_permission_mode) ? ds.max_permission_mode : ''
        original.name = form.name
        original.isPublic = form.isPublic
        channelAvailability.value = (ds?.channel_availability && typeof ds.channel_availability === 'object')
            ? { ...ds.channel_availability }
            : {}
    }
}, { immediate: true })

// Re-fetch on mount and whenever the agentId changes
watch(() => props.agentId, async () => {
    if (!props.agentId) return
    await Promise.all([
        fetchIntegration(),
        loadMembers(),
        loadInherited(),
        loadUsers(),
        loadGroups(),
        loadRoles(),
        loadDsPermOptions(),
        loadChannels(),
    ])
}, { immediate: true })

// ── Load data ───────────────────────────────────────────────────────────

async function loadMembers() {
    const id = props.agentId
    const { data, error } = await useMyFetch(`/data_sources/${id}/members`, { method: 'GET' })
    if (error?.value) return
    const list = (data.value as any[]) || []
    members.value = list.map((m: any) => ({
        grant_id: m.id,
        principal_type: m.principal_type || 'user',
        principal_id: m.principal_id,
        principal_name: m.principal_name || undefined,
        permissions: m.permissions || [],
    }))
}

async function loadInherited() {
    const id = props.agentId
    const { data, error } = await useMyFetch(`/data_sources/${id}/inherited_access`, { method: 'GET' })
    if (id !== props.agentId) return
    const payload = error?.value ? null : (data.value as any)
    inheritedRows.value = payload?.principals || []
    inheritedHidden.value = !!payload?.hidden
}

async function loadUsers() {
    const { data, error } = await useMyFetch('/organization/members', { method: 'GET' })
    if (error?.value) return
    allUsers.value = ((data.value as any[]) || []).map(u => ({
        id: u.id,
        display_name: u.display_name || u.name || u.email || 'User',
        email: u.email,
    }))
    usersLoaded.value = true
}

async function loadGroups() {
    if (!organization.value?.id) return
    try {
        const { data } = await useMyFetch(`/organizations/${organization.value.id}/groups`)
        if (data.value) {
            allGroups.value = (data.value as any[]).map(g => ({ id: g.id, name: g.name, member_count: g.member_count || 0 }))
        }
    } catch {
        // Groups endpoint may not be available (non-enterprise)
    }
}

async function loadRoles() {
    if (!organization.value?.id) return
    try {
        const { data } = await useMyFetch(`/organizations/${organization.value.id}/roles`)
        if (data.value) {
            allRoles.value = (data.value as any[]).map(r => ({ id: r.id, name: r.name }))
        }
    } catch {
        // Roles endpoint may not be available
    }
}

async function toggleGroupExpand(groupId: string) {
    if (expandedGroups.value.has(groupId)) {
        expandedGroups.value.delete(groupId)
        return
    }
    if (!groupMembers.value[groupId] && organization.value?.id) {
        try {
            const { data } = await useMyFetch(`/organizations/${organization.value.id}/groups/${groupId}/members`)
            if (data.value) {
                groupMembers.value[groupId] = data.value as any[]
            }
        } catch {
            // ignore
        }
    }
    expandedGroups.value.add(groupId)
}

function groupMemberCount(m: PrincipalRef): number {
    const group = allGroups.value.find(g => g.id === m.principal_id)
    return group?.member_count || 0
}

// ── Display helpers ─────────────────────────────────────────────────────

// Reuse the role editor's localized granular permission names.
const NAMED_PERMISSIONS = new Set([
    'manage_instructions', 'create_entities', 'manage_evals', 'train_models', 'manage_models', 'manage_members', 'view', 'view_schema',
])

function formatPermission(perm: string): string {
    if (perm === 'manage') return t('agentAccess.manage')
    if (NAMED_PERMISSIONS.has(perm)) return t(`rolesManager.permissions.${perm}`)
    return perm.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase())
}

function principalIcon(m: PrincipalRef): string {
    if (m.principal_type === 'group') return 'i-heroicons-user-group'
    if (m.principal_type === 'role') return 'i-heroicons-shield-check'
    return 'i-heroicons-user'
}

function principalDisplayName(m: MemberGrant): string {
    if (m.principal_type === 'group') {
        const group = allGroups.value.find(g => g.id === m.principal_id)
        return group?.name || m.principal_name || 'Unknown group'
    }
    if (m.principal_type === 'role') {
        const role = allRoles.value.find(r => r.id === m.principal_id)
        return role?.name || m.principal_name || 'Unknown role'
    }
    const user = allUsers.value.find(u => u.id === m.principal_id)
    return user?.display_name || user?.email || m.principal_name || 'Unknown user'
}

function principalEmail(m: MemberGrant): string {
    if (m.principal_type === 'group') return ''
    const user = allUsers.value.find(u => u.id === m.principal_id)
    return user?.email || ''
}

// ── Update member permissions ──────────────────────────────

async function updateMemberPermissions(m: MemberGrant, newPerms: string[]) {
    if (!organization.value?.id) return false
    try {
        const { error } = await useMyFetch(
            `/organizations/${organization.value.id}/resource-grants/${m.grant_id}`,
            { method: 'PUT', body: { permissions: newPerms } }
        )
        if (!error?.value) {
            m.permissions = newPerms
            toast?.add?.({ title: t('agentAccess.updated') })
            return true
        } else {
            toast?.add?.({ title: t('agentAccess.updateFailed'), color: 'red' })
        }
    } catch {
        toast?.add?.({ title: t('agentAccess.updateFailed'), color: 'red' })
    }
    return false
}

// ── Remove member ───────────────────────────────────────────────────────

async function removeMember(m: MemberGrant) {
    const dsId = props.agentId
    // useMyFetch reports HTTP failures via `error`, it does not throw — so the
    // row is only dropped once the server confirms the delete.
    const { error } = await useMyFetch(`/data_sources/${dsId}/members/${m.principal_id}`, {
        method: 'DELETE',
        query: { principal_type: m.principal_type || 'user' },
    })
    if (error?.value) {
        toast?.add?.({ title: 'Failed to remove member', color: 'red' })
        await loadMembers()
        return
    }
    members.value = members.value.filter(x => x.grant_id !== m.grant_id)
    toast?.add?.({ title: 'Member removed' })
}

// ── Add member modal ────────────────────────────────────────────────────

const showAddModal = ref(false)
const editingMember = ref<MemberGrant | null>(null)
watch(() => props.agentId, () => {
    showAddModal.value = false
    editingMember.value = null
    showTransfer.value = false
})
// Composite "<type>:<id>" keys so users and groups share one selector.
const selectedPrincipals = ref<string[]>([])
const addPermissions = ref<string[]>([])
const showAdvancedPerms = ref(false)

// The two access tiers people actually choose between: can they use the agent,
// or can they change it. `manage` already implies manage_instructions /
// create_entities / manage_evals / manage_members on the backend, so it is the
// top tier rather than a peer of the permissions it contains. Any narrower
// split lives in Advanced, where the raw permissions are.
//
// Per-agent grants are NOT an enterprise feature — the resource-grant routes
// carry no require_enterprise, unlike roles and groups — so both tiers work on
// a community license.
const ACCESS_TIERS = computed(() => [
    { key: 'query', label: t('agentAccess.query'), hint: t('agentAccess.queryHint'), perms: [] as string[] },
    { key: 'manage', label: t('agentAccess.manage'), hint: t('agentAccess.manageHint'), perms: ['manage'] },
])

function accessTier(permissions: string[]) {
    // `manage` implies all the granular management rights. Redundant narrower
    // permissions on an existing grant don't make it a custom role.
    if (permissions.includes('manage')) return 'manage'
    if (permissions.every(p => p === 'view' || p === 'view_schema')) return 'query'
    return null
}

function memberAccessLabel(m: MemberGrant) {
    const tier = isOwnerPrincipal(m) ? 'manage' : accessTier(m.permissions)
    return t(tier ? `agentAccess.${tier}` : 'agentAccess.custom')
}

const activeTier = computed(() => accessTier(addPermissions.value))

function selectTier(key: string) {
    const tier = ACCESS_TIERS.value.find(t => t.key === key)
    if (tier) addPermissions.value = [...tier.perms]
}

function openEdit(member: MemberGrant) {
    editingMember.value = member
    addPermissions.value = [...member.permissions]
    showAdvancedPerms.value = false
    showAddModal.value = true
}

async function saveAccess() {
    if (!editingMember.value) return addSelected()
    if (adding.value || !canManageDsMembers.value) return
    adding.value = true
    try {
        const ok = await updateMemberPermissions(editingMember.value, [...addPermissions.value])
        if (ok) {
            showAddModal.value = false
            // Refresh effective permissions too (a manager may change their own grant).
            await getSession({ force: true })
        }
    } finally {
        adding.value = false
    }
}

const availableUsers = computed(() => {
    const memberUserIds = new Set(
        members.value.filter(m => m.principal_type === 'user').map(m => m.principal_id)
    )
    return allUsers.value.filter(u => !memberUserIds.has(u.id))
})

const availableGroups = computed(() => {
    const memberGroupIds = new Set(
        members.value.filter(m => m.principal_type === 'group').map(m => m.principal_id)
    )
    return allGroups.value.filter(g => !memberGroupIds.has(g.id))
})

const principalOptions = computed(() => {
    const users = availableUsers.value.map(u => ({
        key: `user:${u.id}`,
        type: 'user',
        id: u.id,
        label: u.display_name,
        sub: u.email || '',
    }))
    // Groups are an enterprise concept; without the feature there is nothing to
    // search, so the selector is simply people.
    const groups = isEnterprise.value
        ? availableGroups.value.map(g => ({
            key: `group:${g.id}`,
            type: 'group',
            id: g.id,
            label: g.name,
            sub: g.member_count ? `${g.member_count} ${g.member_count === 1 ? 'member' : 'members'}` : '',
        }))
        : []
    return [...users, ...groups]
})

const addDisabled = computed(() => !editingMember.value && selectedPrincipals.value.length === 0)

const addButtonLabel = computed(() => {
    const n = selectedPrincipals.value.length
    return n ? t('agentAccess.addCount', { count: n }) : t('agentAccess.add')
})

function toggleAddPermission(perm: string, checked: boolean) {
    if (checked) {
        if (!addPermissions.value.includes(perm)) addPermissions.value.push(perm)
    } else {
        addPermissions.value = addPermissions.value.filter(p => p !== perm)
    }
}

async function openAdd() {
    editingMember.value = null
    await Promise.all([loadUsers(), loadGroups()])
    selectedPrincipals.value = []
    // Query access is the common case and the safe one, so it is preselected —
    // adding someone is zero permission decisions unless you want more.
    selectTier('query')
    showAdvancedPerms.value = false
    showAddModal.value = true
}

async function addSelected() {
    if (addDisabled.value || adding.value) return
    adding.value = true
    const dsId = props.agentId

    const principals = selectedPrincipals.value.map(key => {
        const [principal_type, ...rest] = key.split(':')
        return { principal_type, principal_id: rest.join(':') }
    })

    try {
        const results = await Promise.all(principals.map(p =>
            useMyFetch(`/data_sources/${dsId}/members`, { method: 'POST', body: { ...p } })
        ))
        await loadMembers()
        const created = principals.filter((_, i) => !results[i].error?.value)
        const targets = members.value.filter(m => created.some(p =>
            p.principal_id === m.principal_id && p.principal_type === m.principal_type
        ))
        const permissionsSaved = addPermissions.value.length
            ? await Promise.all(targets.map(m => updateMemberPermissions(m, [...addPermissions.value])))
            : targets.map(() => true)
        if (created.length !== principals.length || targets.length !== created.length || permissionsSaved.some(ok => !ok)) {
            toast?.add?.({ title: t('agentAccess.addIncomplete'), color: 'red' })
            // Retry only principals whose membership was not created. Permission
            // failures can be corrected from the member's access editor.
            selectedPrincipals.value = principals.filter(p => !created.includes(p))
                .map(p => `${p.principal_type}:${p.principal_id}`)
            return
        }
        toast?.add?.({ title: t('agentAccess.added') })
        selectedPrincipals.value = []
        selectTier('query')
        showAddModal.value = false
        await loadMembers()
    } catch {
        toast?.add?.({ title: t('agentAccess.addFailed'), color: 'red' })
    } finally {
        adding.value = false
    }
}

// ── Transfer ownership ──────────────────────────────────────────────────
// Open to the owner and to full admins, matching the server
// (agent_ownership_service). The new owner gets a `manage` grant; the previous
// owner keeps theirs; folder and connection access are untouched.

const isCurrentOwner = computed(() => !!ownerUserId.value && ownerUserId.value === currentUserId.value)
const canTransfer = computed(() => isCurrentOwner.value || isFullAdmin.value)
const ownerMember = computed(() => allUsers.value.find(u => u.id === ownerUserId.value) || null)
// The owner is no longer in the member directory: they left the organization.
const ownerLeft = computed(() => !!ownerUserId.value && usersLoaded.value && !ownerMember.value)
const ownerDisplayName = computed(() => {
    if (ownerMember.value) return ownerMember.value.display_name
    return t('agentAccess.transfer.formerMember')
})

const showTransfer = ref(false)
const transferTo = ref<string>('')
const transferring = ref(false)

const transferTargets = computed(() =>
    allUsers.value
        .filter(u => u.id !== ownerUserId.value)
        .map(u => ({ id: u.id, label: u.display_name, sub: u.email && u.email !== u.display_name ? u.email : '' }))
)

async function openTransfer() {
    transferTo.value = ''
    await loadUsers()
    showTransfer.value = true
}

async function confirmTransfer() {
    if (!transferTo.value || transferring.value) return
    transferring.value = true
    const target = transferTargets.value.find(o => o.id === transferTo.value)
    const { error } = await useMyFetch(`/data_sources/${props.agentId}/transfer`, {
        method: 'POST',
        body: { user_id: transferTo.value },
    })
    transferring.value = false
    if (error?.value) {
        toast?.add?.({
            title: t('agentAccess.transfer.failed'),
            description: getErrorMessage(error.value, String(error.value)),
            color: 'red',
        })
        // A refusal usually means this page is out of date: someone else
        // changed the owner, or the person picked has left. Show what is true
        // now, and close the dialog if this user may no longer transfer.
        await Promise.all([fetchIntegration({ quiet: true }), loadMembers(), loadUsers()])
        if (!canTransfer.value) showTransfer.value = false
        else if (!transferTargets.value.some(o => o.id === transferTo.value)) transferTo.value = ''
        return
    }
    showTransfer.value = false
    toast?.add?.({ title: t('agentAccess.transfer.done', { name: target?.label || '' }) })
    await Promise.all([fetchIntegration({ quiet: true }), loadMembers(), loadInherited()])
    // Whose `manage` comes from ownership changed; re-resolve this user's rights.
    await getSession({ force: true })
    emit('updated')
}

// ── Data source CRUD ────────────────────────────────────────────────────

async function updateDataSource(payload: Record<string, any>) {
    const id = props.agentId
    const { data, error } = await useMyFetch<any>(`/data_sources/${id}`, {
        method: 'PUT',
        body: payload,
    })
    if (!error?.value) {
        // Keep the server-resolved icon in sync (it changes with `icon`).
        if (integration.value && data.value && 'icon_token' in data.value) integration.value.icon_token = data.value.icon_token
        toast?.add?.({ title: 'Saved', description: 'Settings updated' })
        return true
    } else {
        toast?.add?.({ title: 'Error', description: String(error.value), color: 'red' })
        return false
    }
}

async function saveName() {
    if (!ready.value || form.name.trim() === '' || form.name === original.name) return
    saving.name = true
    const ok = await updateDataSource({ name: form.name })
    if (ok) {
        original.name = form.name
        if (integration.value) integration.value.name = form.name
        emit('updated')
    }
    saving.name = false
}

async function saveIcon(token: string | null) {
    if (!ready.value || saving.icon) return
    const prev = form.icon
    const prevToken = integration.value?.icon_token ?? null
    form.icon = token
    // Drop the stale resolved token so a reset doesn't keep showing the old override.
    if (integration.value) integration.value.icon_token = token
    saving.icon = true
    // Send an explicit null to clear the override (the backend/service treats
    // null as "reset to the default icon"); a token to set it.
    const ok = await updateDataSource({ icon: token })
    if (ok) {
        if (integration.value) integration.value.icon = token
        emit('updated')
    } else {
        form.icon = prev
        if (integration.value) integration.value.icon_token = prevToken
    }
    saving.icon = false
}

// Saves on change; "none" clears the cap. On failure the select goes back.
async function onPermissionCapChange(value: '' | 'ask' | 'auto') {
    if (!ready.value || saving.permissionCap) return
    const previous = form.permissionCap
    form.permissionCap = value
    saving.permissionCap = true
    const ok = await updateDataSource({ max_permission_mode: value || 'none' })
    if (ok) {
        if (integration.value) integration.value.max_permission_mode = value || null
        emit('updated')
    } else {
        form.permissionCap = previous
    }
    saving.permissionCap = false
}

async function onTogglePublic(value: boolean) {
    if (!ready.value) return
    saving.public = true
    const ok = await updateDataSource({ is_public: value })
    if (ok) {
        original.isPublic = value
        if (integration.value) integration.value.is_public = value
        emit('updated')
    }
    saving.public = false
}

const { getErrorMessage } = useErrorMessage()

async function confirmDelete() {
    if (deleting.value) return
    deleting.value = true
    const id = props.agentId
    const { error } = await useMyFetch(`/data_sources/${id}`, { method: 'DELETE' })
    deleting.value = false
    if (!error?.value) {
        toast?.add?.({ title: 'Agent deleted' })
        showDelete.value = false
        emit('deleted')
    } else {
        // Typed server errors (e.g. data_source.in_use) arrive localized; a
        // refused delete has changed nothing, and the message says so.
        toast?.add?.({ title: 'Failed to delete', description: getErrorMessage(error.value, String(error.value)), color: 'red' })
    }
}
</script>
