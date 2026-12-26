<template>
    <div>
        <!-- Primary actions live in the page header (settings shell); before
             any provider exists, the empty state below offers the first one. -->
        <Teleport to="#settings-page-actions" defer>
            <TinkerSettings v-if="isLlmAdmin && isModelTrainingEnabled" />
            <template v-if="models.length > 0 && isLlmAdmin">
                <UButton
                    color="gray"
                    icon="i-heroicons-cube"
                    data-testid="add-model-button"
                    @click="addModelModalOpen = true"
                >
                    {{ $t('settings.llms.addModel') }}
                </UButton>
                <UButton
                    color="blue"
                    icon="i-heroicons-plus"
                    data-testid="add-provider-button"
                    @click="openAddProvider"
                >
                    {{ $t('settings.llms.addProvider') }}
                </UButton>
            </template>
        </Teleport>

        <!-- A provider manager sees only the providers they manage. -->
        <div
            v-if="!isLlmAdmin && managedProviderNames.length"
            class="mb-4 flex items-start gap-2 rounded-lg border border-blue-200 dark:border-blue-900 bg-blue-50 dark:bg-blue-950/40 px-3 py-2 text-sm text-blue-800 dark:text-blue-200"
            data-testid="provider-manager-banner"
        >
            <UIcon name="i-heroicons-information-circle" class="w-4 h-4 mt-0.5 flex-shrink-0" />
            <span>{{ $t('settings.llms.providerManagers.banner', { providers: managedProviderNames.join(', ') }) }}</span>
        </div>

        <!-- Provider chips: click filters the model list to that provider. -->
        <div v-if="models.length > 0" class="flex items-center flex-wrap gap-2 mb-4">
            <!-- Chip click filters the model list to that provider; click again to clear. -->
            <button
                v-for="provider in providers"
                :key="provider.id"
                type="button"
                data-testid="provider-chip"
                class="inline-flex items-center gap-1.5 ps-2.5 py-1 border rounded-full transition-colors"
                :class="[
                    canManageProvider(provider.id) ? 'pe-1' : 'pe-2.5',
                    providerFilterId === provider.id
                        ? 'border-blue-500 bg-blue-50 dark:bg-blue-950/40 text-blue-700 dark:text-blue-300'
                        : 'border-line hover:bg-ink/[0.03]'
                ]"
                @click="toggleProviderFilter(provider.id)"
            >
                <LLMProviderIcon :provider="provider.provider_type" :icon="true" class="h-4 w-4" />
                <span class="text-sm font-medium" :class="providerFilterId === provider.id ? '' : 'text-ink-2'">{{ provider.name }}</span>
                <UTooltip v-if="piiBadge(provider.id)" :text="$t('settings.llms.piiBadgeTooltip')">
                    <span
                        data-testid="provider-pii-badge"
                        class="inline-flex items-center gap-0.5 rounded-full px-1.5 py-0.5 text-2xs font-medium"
                        :class="piiBadge(provider.id)!.exempt
                            ? 'bg-amber-50 text-amber-800 dark:bg-amber-950/40 dark:text-amber-300'
                            : 'bg-surface-muted text-ink-muted'"
                    >
                        <UIcon name="i-heroicons-eye-slash" class="w-3 h-3" />
                        {{ piiBadge(provider.id)!.label }}
                    </span>
                </UTooltip>
                <UTooltip v-if="canManageProvider(provider.id)" :text="$t('settings.llms.providerSettingsTooltip')">
                    <span
                        role="button"
                        data-testid="provider-chip-gear"
                        class="p-1 rounded-full text-ink-muted hover:text-gray-700 dark:hover:text-gray-200 hover:bg-surface-muted transition-colors"
                        @click.stop="openManageProvider(provider.id)"
                    >
                        <UIcon name="i-heroicons-cog-6-tooth" class="w-4 h-4 block" />
                    </span>
                </UTooltip>
            </button>
        </div>

        <!-- Search + org-level toggles -->
        <div v-if="models.length > 0" class="flex flex-wrap justify-between items-center gap-3 mb-4">
            <UInput
                v-model="searchQuery"
                icon="i-heroicons-magnifying-glass"
                :placeholder="$t('settings.llms.searchPlaceholder')"
                class="w-full sm:max-w-xs"
            />
            <div class="flex items-center space-x-3">
                <div class="flex items-center gap-1.5" data-testid="auto-router-toggle">
                    <span class="text-sm text-ink-2">{{ $t('settings.llms.autoRouter') }}</span>
                    <!-- Enterprise-only feature: keep the control visible but locked without a license. -->
                    <UTooltip v-if="!modelRoutingLicensed" :text="$t('settings.llms.autoRouterEnterpriseTooltip')">
                        <span
                            class="inline-flex items-center gap-1 text-2xs font-medium uppercase tracking-wide text-amber-700 dark:text-amber-400 bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-900 rounded px-1.5 py-0.5"
                            data-testid="auto-router-enterprise-badge"
                        >
                            <UIcon name="i-heroicons-lock-closed" class="w-3 h-3" />
                            {{ $t('settings.llms.autoRouterEnterprise') }}
                        </span>
                    </UTooltip>
                    <UPopover v-else mode="hover" :popper="{ placement: 'bottom' }">
                        <UIcon name="i-heroicons-question-mark-circle" class="w-4 h-4 text-ink-muted hover:text-ink-2 cursor-help" />
                        <template #panel>
                            <div class="p-3 max-w-xs text-xs text-ink-2 space-y-1.5">
                                <p class="font-semibold text-ink">{{ $t('settings.llms.autoRouterHowTitle') }}</p>
                                <p>• {{ $t('settings.llms.autoRouterHow1') }}</p>
                                <p>• {{ $t('settings.llms.autoRouterHow2') }}</p>
                                <p>• {{ $t('settings.llms.autoRouterHow3') }}</p>
                                <p>• {{ $t('settings.llms.autoRouterHow4') }}</p>
                            </div>
                        </template>
                    </UPopover>
                    <UToggle
                        :model-value="autoRouterOn"
                        :disabled="!isLlmAdmin || !modelRoutingLicensed"
                        data-testid="auto-router-switch"
                        @update:model-value="onAutoRouterToggle"
                    />
                    <button
                        v-if="autoRouterOn && isLlmAdmin && modelRoutingLicensed"
                        type="button"
                        class="text-xs text-blue-600 hover:underline"
                        data-testid="auto-router-configure"
                        @click="autoRouterModalOpen = true"
                    >
                        {{ $t('settings.llms.autoRouterModal.configure') }}
                    </button>
                </div>
                <div class="flex items-center gap-1.5" data-testid="llm-fallback-toggle-group">
                    <span class="text-sm text-ink-2">{{ $t('settings.llms.fallback') }}</span>
                    <UTooltip v-if="!llmFallbackLicensed" :text="$t('settings.llms.fallbackEnterpriseTooltip')">
                        <span
                            class="inline-flex items-center gap-1 text-2xs font-medium uppercase tracking-wide text-amber-700 dark:text-amber-400 bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-900 rounded px-1.5 py-0.5"
                            data-testid="llm-fallback-enterprise-badge"
                        >
                            <UIcon name="i-heroicons-lock-closed" class="w-3 h-3" />
                            {{ $t('settings.llms.autoRouterEnterprise') }}
                        </span>
                    </UTooltip>
                    <UPopover v-else mode="hover" :popper="{ placement: 'bottom' }">
                        <UIcon name="i-heroicons-question-mark-circle" class="w-4 h-4 text-ink-muted hover:text-ink-2 cursor-help" />
                        <template #panel>
                            <div class="p-3 max-w-xs text-xs text-ink-2 space-y-1.5">
                                <p class="font-semibold text-ink">{{ $t('settings.llms.fallbackHowTitle') }}</p>
                                <p>• {{ $t('settings.llms.fallbackHow1') }}</p>
                                <p>• {{ $t('settings.llms.fallbackHow2') }}</p>
                                <p>• {{ $t('settings.llms.fallbackHow3') }}</p>
                            </div>
                        </template>
                    </UPopover>
                    <UToggle
                        v-model="fallbackOn"
                        :disabled="!isLlmAdmin || !llmFallbackLicensed"
                        data-testid="llm-fallback-toggle"
                        @update:model-value="saveFallbackToggle"
                    />
                </div>
            </div>
        </div>
        <div
            v-if="models.length > 0 && autoRouterOn && routingDecision.method === 'decision' && routingDecisionModel"
            class="mb-3 flex items-center flex-wrap gap-1.5 text-xs text-ink-2"
            data-testid="auto-router-decision-summary"
        >
            <UIcon name="i-heroicons-arrows-right-left" class="w-3.5 h-3.5 text-ink-muted" />
            <span class="font-medium">{{ $t('settings.llms.autoRouter') }}:</span>
            <span>{{ $t('settings.llms.autoRouterModal.summaryDecision', { model: routingDecisionModel.name, pct: Math.round(routingDecision.min_confidence * 100) }) }}</span>
        </div>
        <div
            v-if="models.length > 0 && autoRouterOn && routingDecision.method === 'decision' && !routingDecisionModel"
            class="mb-3 flex items-center gap-1.5 text-xs text-amber-700 dark:text-amber-400"
            data-testid="auto-router-decision-unavailable"
        >
            <UIcon name="i-heroicons-exclamation-triangle" class="w-3.5 h-3.5" />
            <span>{{ $t('settings.llms.autoRouterModal.decisionUnavailable') }}</span>
        </div>
        <!-- LLM fallback chain summary (Enterprise): the order is edited per-row
             in the Fallback column below; this line shows the whole policy at a
             glance since the table isn't sorted by priority. -->
        <div
            v-if="models.length > 0 && fallbackOn"
            class="mb-3 flex items-center flex-wrap gap-1.5 text-xs text-ink-2"
            data-testid="llm-fallback-chain"
        >
            <UIcon name="i-heroicons-arrow-path" class="w-3.5 h-3.5 text-ink-muted" />
            <span class="font-medium">{{ $t('settings.llms.fallback') }}:</span>
            <span class="inline-flex items-center gap-1">
                <LLMProviderIcon v-if="defaultModel" :provider="defaultModel.provider.provider_type" :model="`${defaultModel.name} ${defaultModel.model_id}`" :icon="true" class="h-3.5 w-3.5" />
                <span>{{ defaultModel?.name || '—' }}</span>
                <span class="text-2xs uppercase tracking-wide text-ink-muted">{{ $t('settings.llms.fallbackPrimary') }}</span>
            </span>
            <template v-for="entry in fallbackOrder" :key="entry.id">
                <UIcon name="i-heroicons-arrow-long-right" class="w-3.5 h-3.5 text-ink-muted" />
                <span class="inline-flex items-center gap-1">
                    <LLMProviderIcon :provider="entry.provider_type" :model="`${entry.name} ${entry.model_id}`" :icon="true" class="h-3.5 w-3.5" />
                    <span>{{ entry.name }}</span>
                    <span v-if="!entry.is_active" class="text-2xs uppercase tracking-wide text-amber-700 dark:text-amber-400">{{ $t('settings.llms.fallbackInactive') }}</span>
                </span>
            </template>
            <span v-if="fallbackOrder.length === 0" class="bow-cell-empty">{{ $t('settings.llms.fallbackEmpty') }}</span>
        </div>
        <div v-if="models.length > 0" class="bow-table-card">
            <div class="overflow-x-auto">
            <table class="bow-table">
                <thead>
                    <tr>
                        <th>{{ $t('settings.llms.colModel') }}</th>
                        <th>{{ $t('settings.llms.colProvider') }}</th>
                        <th v-if="autoRouterOn" class="w-full">{{ $t('settings.llms.colRouting') }}</th>
                        <th v-if="fallbackOn">
                            <UTooltip :text="$t('settings.llms.fallbackColTooltip')">{{ $t('settings.llms.colFallback') }}</UTooltip>
                        </th>
                        <th>{{ $t('settings.llms.colCost') }}</th>
                        <th>{{ $t('settings.llms.colStatus') }}</th>
                        <th v-if="canManageAccess">{{ $t('settings.llms.colAccess') }}</th>
                        <th class="bow-sticky-end text-end" v-if="canManageAnyProvider"><span class="sr-only">{{ $t('settings.llms.colActions') }}</span></th>
                    </tr>
                </thead>
                <tbody>
                    <!-- Row click opens the model card (per-model settings). Cells with
                         their own controls stop propagation so they don't also open it. -->
                    <tr
                        v-for="model in filteredModels"
                        :key="model.id"
                        class="group"
                        :class="canManageProvider(model.provider.id) ? 'cursor-pointer' : ''"
                        data-testid="model-row"
                        @click="openModelCard(model)"
                    >
                        <td class="whitespace-nowrap">
                            <div class="flex items-center">
                                <div class="flex-shrink-0 h-7 w-7 flex items-center justify-center">
                                    <LLMProviderIcon :provider="model.provider.provider_type" :model="`${model.name} ${model.model_id}`" :icon="true" class="h-5 w-5" />
                                </div>
                                <div class="ms-3 leading-tight">
                                    <div class="bow-cell-primary flex items-center gap-1.5">
                                        {{ model.name }}
                                        <UBadge v-if="model.is_default" size="xs" color="blue" variant="subtle">{{ $t('settings.llms.badgeDefault') }}</UBadge>
                                        <UTooltip v-if="model.is_small_default" :text="$t('settings.llms.smallDefaultTooltip')">
                                            <UBadge size="xs" color="green" variant="subtle">{{ $t('settings.llms.badgeSmallDefault') }}</UBadge>
                                        </UTooltip>
                                        <!-- Without the Access column (provider managers), still say which
                                             models are restricted: e.g. one they just turned on. -->
                                        <UTooltip v-if="!canManageAccess && model.is_restricted" :text="$t('settings.llms.providerManagers.restricted')">
                                            <UIcon name="i-heroicons-lock-closed" class="w-3.5 h-3.5 text-amber-600 dark:text-amber-400" data-testid="llm-restricted-marker" />
                                        </UTooltip>
                                        <UTooltip v-if="model.model_kind === 'decision'" :text="$t('settings.llms.decision.badgeTooltip')">
                                            <UBadge size="xs" color="purple" variant="subtle" data-testid="llm-decision-badge">{{ $t('settings.llms.decision.badge') }}</UBadge>
                                        </UTooltip>
                                        <UTooltip v-if="defaultDecisionModelId === model.id" :text="$t('settings.llms.decision.defaultTooltip')">
                                            <UBadge size="xs" color="blue" variant="subtle" data-testid="llm-default-decision-badge">{{ $t('settings.llms.badgeDefault') }}</UBadge>
                                        </UTooltip>
                                        <NuxtLink v-if="model.provider?.provider_type === 'tinker'" :to="'/agents/models/' + model.id" @click.stop>
                                            <UBadge size="xs" color="violet" variant="subtle">{{ $t(model.model_kind === 'agent' ? 'modelTraining.scoped' : 'modelTraining.tuned') }}</UBadge>
                                        </NuxtLink>
                                        <UTooltip v-if="model.model_kind === 'transcription'" :text="$t('settings.llms.transcription.badgeTooltip')">
                                            <UBadge size="xs" color="teal" variant="subtle" data-testid="llm-transcription-badge">{{ $t('settings.llms.transcription.badge') }}</UBadge>
                                        </UTooltip>
                                        <UTooltip v-if="voiceModelId === model.id" :text="$t('settings.llms.transcription.inUseTooltip')">
                                            <UBadge size="xs" color="green" variant="subtle" data-testid="llm-voice-in-use-badge">{{ $t('settings.llms.transcription.inUse') }}</UBadge>
                                        </UTooltip>
                                        <span
                                            v-for="g in groupDefaultsByModel[model.id] || []"
                                            :key="g"
                                            class="inline-flex items-center text-xs font-medium bg-violet-50 text-violet-700 ring-1 ring-inset ring-violet-200 dark:bg-violet-950/50 dark:text-violet-300 dark:ring-violet-900 px-1.5 py-0.5 rounded-md"
                                            data-testid="llm-group-default-badge"
                                        >{{ $t('settings.llms.groupDefaults.badge', { group: g }) }}</span>
                                    </div>
                                    <div v-if="model.provider?.provider_type === 'tinker'" class="bow-cell-secondary">{{ model.config?.base_model }}</div>
                                    <div v-else-if="model.model_id !== model.name" class="bow-cell-secondary">
                                        <span class="font-mono">{{ model.model_id }}</span>
                                    </div>
                                </div>
                            </div>
                        </td>
                        <td class="whitespace-nowrap" data-testid="llm-provider-cell">
                            <div class="flex items-center gap-1.5 text-ink-2">
                                <LLMProviderIcon :provider="model.provider.provider_type" :icon="true" class="h-4 w-4" />
                                <span>{{ model.provider.name }}</span>
                            </div>
                        </td>
                        <td v-if="autoRouterOn" class="align-middle w-full" data-testid="llm-routing-cell" @click.stop>
                            <div class="min-w-[20rem] max-w-[32rem]">
                                <span v-if="model.model_kind === 'decision'" class="text-xs text-ink-muted" data-testid="llm-routing-decision-cell">
                                    {{ routingDecision.method === 'decision' && routingDecision.decision_model_id === model.id ? $t('settings.llms.decision.routerInUse') : $t('settings.llms.decision.notRoutingTarget') }}
                                </span>
                                <span v-else-if="isNonChat(model)" class="text-xs text-gray-300 dark:text-gray-600">—</span>
                                <span v-else-if="!model.is_enabled" class="text-xs text-ink-muted">{{ $t('settings.llms.routingNotAvailable') }}</span>
                                <!-- Routing guidance (only editable target when enabled) -->
                                <div v-else>
                                    <div v-if="editingHintId === model.id" class="flex items-start gap-1">
                                        <textarea
                                            v-model="hintDraft"
                                            rows="2"
                                            :placeholder="$t('settings.llms.routingHintPlaceholder')"
                                            class="bow-native-control w-full h-auto py-1.5"
                                            @keyup.escape="editingHintId = null"
                                        />
                                        <button type="button" class="text-blue-500 hover:text-blue-700 mt-1" @click="saveHint(model)">
                                            <UIcon name="i-heroicons-check" class="w-4 h-4" />
                                        </button>
                                        <button type="button" class="text-ink-muted hover:text-ink-2 mt-1" @click="editingHintId = null">
                                            <UIcon name="i-heroicons-x-mark" class="w-4 h-4" />
                                        </button>
                                    </div>
                                    <UTooltip v-else :text="$t('settings.llms.routingHintTooltip')">
                                        <button
                                            v-if="canManageProvider(model.provider.id)"
                                            type="button"
                                            class="group inline-flex items-start gap-1 text-xs text-start"
                                            :class="modelHint(model) ? 'text-ink-2 hover:text-blue-600' : 'text-ink-muted hover:text-blue-600 italic'"
                                            @click="startHintEdit(model)"
                                        >
                                            <span class="underline decoration-dotted underline-offset-2">{{ modelHint(model) || $t('settings.llms.routingHintPlaceholder') }}</span>
                                            <UIcon name="i-heroicons-pencil-square" class="w-3.5 h-3.5 flex-shrink-0 mt-0.5 opacity-0 group-hover:opacity-100 transition-opacity" />
                                        </button>
                                        <span v-else class="text-xs text-ink-muted">{{ modelHint(model) || '—' }}</span>
                                    </UTooltip>
                                </div>
                            </div>
                        </td>
                        <td v-if="fallbackOn" class="whitespace-nowrap align-middle" data-testid="llm-fallback-cell" @click.stop>
                            <!-- The default model is what fails INTO the chain — fixed primary marker. -->
                            <span v-if="model.is_default" class="text-2xs uppercase tracking-wide text-ink-muted">{{ $t('settings.llms.fallbackPrimary') }}</span>
                            <span v-else-if="!model.is_enabled || isNonChat(model)" class="text-xs text-gray-300 dark:text-gray-600">—</span>
                            <select
                                v-else-if="isLlmAdmin"
                                class="bow-native-control"
                                :value="fallbackPriority(model) ?? ''"
                                @change="setFallbackPriority(model, ($event.target as HTMLSelectElement).value)"
                            >
                                <option value="">—</option>
                                <option v-for="p in fallbackPriorityOptions(model)" :key="p" :value="p">{{ p }}</option>
                            </select>
                            <span v-else class="text-xs text-ink-muted">{{ fallbackPriority(model) ?? '—' }}</span>
                        </td>
                        <td class="whitespace-nowrap tabular-nums" data-testid="llm-cost-cell">
                            <!-- Billed per minute of audio: the stored rate is per million seconds. -->
                            <span v-if="model.model_kind === 'transcription'" class="flex flex-col items-start leading-tight" data-testid="llm-cost-per-minute">
                                <span class="text-xs text-ink-muted">{{ $t('settings.llms.transcription.perMinute') }}</span>
                                <span class="text-ink-2">{{ formatPerMinute(model.input_cost_per_million_tokens_usd) }}</span>
                            </span>
                            <span v-else class="flex items-center gap-3">
                                <span class="flex flex-col items-start leading-tight"><span class="text-xs text-ink-muted">{{ $t('settings.llms.costInput') }}</span><span class="text-ink-2">{{ formatCostPart(model.input_cost_per_million_tokens_usd) }}</span></span>
                                <span class="flex flex-col items-start leading-tight"><span class="text-xs text-ink-muted">{{ $t('settings.llms.costOutput') }}</span><span class="text-ink-2">{{ formatCostPart(model.output_cost_per_million_tokens_usd) }}</span></span>
                            </span>
                        </td>
                        <td class="whitespace-nowrap" @click.stop>
                            <UToggle
                                v-model="model.is_enabled"
                                @change="toggleModel(model.id, $event)"
                                :disabled="!canManageProvider(model.provider.id) || model.is_default || model.is_small_default"
                            />
                        </td>
                        <td class="whitespace-nowrap" v-if="canManageAccess" @click.stop>
                            <button
                                type="button"
                                class="inline-flex items-center gap-1 text-sm"
                                :class="accessIsRestricted(model) ? 'text-amber-700 dark:text-amber-400' : 'text-ink-muted hover:text-ink'"
                                @click="openAccess(model)"
                                data-testid="llm-access-cell"
                            >
                                <UIcon :name="accessIsRestricted(model) ? 'i-heroicons-lock-closed' : 'i-heroicons-user-group'" class="w-4 h-4" />
                                <span>{{ accessLabel(model) }}</span>
                            </button>
                        </td>
                        <td
                            class="bow-sticky-end whitespace-nowrap text-end"
                            :class="openMenuModelId === model.id ? 'z-30' : 'z-10'"
                            v-if="canManageAnyProvider"
                            @click.stop
                        >
                            <UDropdown
                                v-if="canManageProvider(model.provider.id)"
                                :items="dropdownItemsByModel[model.id]"
                                :popper="{ strategy: 'fixed' }"
                                :ui="{ item: { size: 'text-xs', padding: 'px-2 py-1.5' }, width: 'w-44' }"
                                @update:open="(open) => openMenuModelId = open ? model.id : null"
                            >
                                <UButton size="xs" color="gray" variant="ghost" icon="i-heroicons-ellipsis-horizontal" :aria-label="$t('settings.llms.colActions')" />
                                <template #item="{ item }">
                                    <span class="truncate" :class="item.danger ? 'text-red-600 dark:text-red-400' : ''">{{ item.label }}</span>
                                    <UIcon v-if="item.icon" :name="item.icon" class="flex-shrink-0 h-3.5 w-3.5 ms-auto" :class="item.danger ? 'text-red-500' : 'text-ink-muted'" />
                                </template>
                            </UDropdown>
                        </td>
                    </tr>
                </tbody>
            </table>
            </div>
        </div>

        <!-- Group-level default models (Enterprise, same license as model access) -->
        <LLMGroupDefaults
            v-if="canManageAccess && models.length > 0"
            ref="groupDefaultsRef"
            :models="chatModels"
            @updated="getModels"
            @rows="onGroupDefaultRows"
        />

        <!-- Empty state. Keyed on the model count itself: as a v-else it hung
             off the group-defaults block above, so it also showed (under the
             table) for admins without model-access rights. -->
        <div v-if="models.length === 0" class="rounded-lg border border-dashed border-line">
            <SettingsEmpty
                icon="i-heroicons-cpu-chip"
                :title="$t('settings.llms.emptyTitle')"
                :description="$t('settings.llms.emptyHint')"
            >
                <UButton v-if="isLlmAdmin" color="blue" icon="i-heroicons-plus" @click="openAddProvider">
                    {{ $t('settings.llms.addProvider') }}
                </UButton>
            </SettingsEmpty>
        </div>

        <!-- Provider Modal (add provider, or a provider's settings) -->
        <LLMProviderModalComponent
            v-model="providerModalOpen"
            :org-admin="isLlmAdmin"
            :edit-provider-id="editProviderId"
            @update:modelValue="handleProviderModalClose"
        />

        <!-- Auto router: how to pick the starting model (opens on enable / Configure) -->
        <AutoRouterModal
            v-model="autoRouterModalOpen"
            :decision-models="decisionModels"
            :current="routingDecision"
            :already-on="autoRouterOn"
            :saving="savingRouter"
            @confirm="confirmAutoRouter"
            @add-decision-model="openAddDecisionModel"
        />

        <!-- Add Model Modal -->
        <LLMAddModelModal
            v-model="addModelModalOpen"
            :providers="providers"
            :models="models"
            :initial-kind="addModelKind"
            @added="getModels"
        />

        <!-- Per-model settings card -->
        <LLMModelCardModal
            v-model="cardModalOpen"
            :model="cardModel"
            :org-admin="isLlmAdmin"
            @updated="getModels"
            @deleted="getModels"
        />

        <!-- Delete confirmation (Actions menu) -->
        <UModal v-model="deleteConfirmOpen" :ui="{ width: 'sm:max-w-sm' }">
            <div class="p-5" data-testid="delete-model-confirm">
                <h3 class="text-base font-semibold text-ink">{{ $t('settings.llms.deleteModelTitle') }}</h3>
                <p class="mt-2 text-sm text-ink-muted">
                    {{ $t('settings.llms.deleteModelConfirm', { name: deleteTarget?.name || '' }) }}
                </p>
                <div class="mt-4 flex justify-end gap-2">
                    <UButton color="gray" variant="ghost" size="sm" @click="deleteTarget = null">{{ $t('settings.llms.cancel') }}</UButton>
                    <UButton color="red" size="sm" :loading="isDeletingModel" data-testid="delete-model-confirm-button" @click="confirmDeleteModel">
                        {{ $t('settings.llms.deleteModel') }}
                    </UButton>
                </div>
            </div>
        </UModal>

        <!-- Per-model Access Modal (Enterprise) -->
        <LLMModelAccessModal
            v-if="canManageAccess && accessModel"
            v-model="accessModalOpen"
            :model="accessModel"
            :organization-id="organization.id"
            @updated="onAccessUpdated"
        />


    </div>
</template>

<script setup lang="ts">
import TinkerSettings from './training/TinkerSettings.vue'
const { isModelTrainingEnabled } = useOrgSettings()
import SettingsEmpty from '~/components/settings/SettingsEmpty.vue'
defineProps({
    organization: {
        type: Object,
        required: true,
    },
});

const { t } = useI18n();
const toast = useToast();
const searchQuery = ref('');

// Which row's Actions menu is open. The menu is rendered inline inside the
// sticky (z-10) Actions cell, so an open menu is trapped in that cell's
// stacking context and gets painted over by the sibling rows' sticky cells
// below it (equal z-index, later in DOM order) — the "ghost text" overlay.
// Lifting only the open row's cell above its siblings while the menu is open
// lets the menu paint cleanly over the table.
const openMenuModelId = ref<string | null>(null);

type Provider = { id: string; name: string; provider_type: string };
type Model = {
  id: string;
  name: string;
  model_id: string;
  is_default: boolean;
  is_small_default: boolean;
  is_enabled: boolean;
  supports_vision: boolean;
  supports_vision_override?: boolean | null;
  supports_image_generation: boolean;
  supports_image_generation_override?: boolean | null;
  context_window_tokens?: number | null;
  context_window_tokens_override?: number | null;
  is_restricted?: boolean;
  input_cost_per_million_tokens_usd?: number | null;
  output_cost_per_million_tokens_usd?: number | null;
  config?: Record<string, any> | null;
  model_kind?: 'agent' | 'chat' | 'decision' | 'transcription';
  decision?: Record<string, any> | null;
  provider: Provider;
};

const models = ref<Model[]>([]);
const providers = ref<Provider[]>([]);

// ── Auto model router (org setting model_routing) ──────────────────────────
const autoRouterOn = ref(false);

type RoutingDecision = { method: 'small_model' | 'decision'; decision_model_id: string | null; min_confidence: number };
const routingDecision = ref<RoutingDecision>({ method: 'small_model', decision_model_id: null, min_confidence: 0.7 });
const autoRouterModalOpen = ref(false);
const savingRouter = ref(false);

// Decision and transcription models never run a chat.
const isNonChat = (m: Model) => m.model_kind === 'agent' || m.model_kind === 'decision' || m.model_kind === 'transcription';
const chatModels = computed<Model[]>(() => models.value.filter((m) => !isNonChat(m)));
const decisionModels = computed<Model[]>(() => models.value.filter((m) => m.model_kind === 'decision'));
const routingDecisionModel = computed<Model | undefined>(() =>
    decisionModels.value.find((m) => m.id === routingDecision.value.decision_model_id && m.is_enabled));

// The organization's default decision model (also in AI settings). Optional:
// with none, the built-in decisions of a run are not asked.
const defaultDecisionModelId = ref('');
const setDefaultDecisionModel = async (modelId: string) => {
    const response = await useMyFetch('/organization/settings', {
        method: 'PUT',
        body: { config: { default_decision_model_id: { value: modelId } } },
    });
    if (response.status.value !== 'success') {
        toast.add({ title: 'Error', description: updateErrorDetail(response), color: 'red' });
        return;
    }
    defaultDecisionModelId.value = modelId;
    toast.add({ title: t(modelId ? 'settings.llms.decision.defaultSet' : 'settings.llms.decision.defaultRemoved'), color: 'green' });
};

const loadAutoRouter = async () => {
    const response = await useMyFetch<any>('/organization/settings', { method: 'GET' });
    const cfg = (response.data.value as any)?.config;
    autoRouterOn.value = !!cfg?.model_routing?.value;
    const decisionDefault = cfg?.default_decision_model_id?.value;
    defaultDecisionModelId.value = typeof decisionDefault === 'string' ? decisionDefault : '';
    const rd = cfg?.model_routing_decision?.value;
    if (rd && typeof rd === 'object') {
        routingDecision.value = {
            method: rd.method === 'decision' ? 'decision' : 'small_model',
            decision_model_id: rd.decision_model_id || null,
            min_confidence: typeof rd.min_confidence === 'number' ? rd.min_confidence : 0.7,
        };
    }
};

// Turning the router ON asks how it should decide (modal); OFF saves directly.
const onAutoRouterToggle = (val: boolean) => {
    if (val) {
        autoRouterModalOpen.value = true;
    } else {
        saveAutoRouter(false);
    }
};

const confirmAutoRouter = async (value: RoutingDecision) => {
    savingRouter.value = true;
    try {
        const wasOn = autoRouterOn.value;
        const response = await useMyFetch('/organization/settings', {
            method: 'PUT',
            body: { config: { model_routing: { value: true }, model_routing_decision: { value } } },
        });
        if (response.status.value !== 'success') {
            toast.add({ title: 'Error', description: updateErrorDetail(response), color: 'red' });
            return;
        }
        routingDecision.value = { ...value };
        autoRouterModalOpen.value = false;
        if (!wasOn) {
            autoRouterOn.value = true;
            await seedDefaultRoutingHints();
        }
        toast.add({ title: wasOn ? t('settings.llms.autoRouterModal.saved') : t('settings.llms.autoRouterOn'), color: 'green' });
    } finally {
        savingRouter.value = false;
    }
};

const addModelKind = ref<'chat' | 'decision' | 'transcription'>('chat');
// The transcription model voice messages go to right now (WhatsApp settings
// choose it; see /settings/integrations), marked in the table.
const voiceModelId = ref<string | null>(null);
const loadVoice = async () => {
    const res = await useMyFetch('/llm/voice', { method: 'GET' });
    if (res.status.value === 'success') voiceModelId.value = (res.data.value as any)?.effective_model_id || null;
};
const openAddDecisionModel = () => {
    autoRouterModalOpen.value = false;
    addModelKind.value = 'decision';
    addModelModalOpen.value = true;
};

const saveAutoRouter = async (val: boolean) => {
    autoRouterOn.value = val;
    const response = await useMyFetch('/organization/settings', {
        method: 'PUT',
        body: { config: { model_routing: { value: val } } },
    });
    if (response.status.value === 'success') {
        // On first enable, seed starter routing guidance on the default + small
        // models so the router has candidates to route between out of the box.
        // Only fills EMPTY hints — never overwrites an admin's own guidance.
        if (val) await seedDefaultRoutingHints();
        toast.add({
            title: val ? t('settings.llms.autoRouterOn') : t('settings.llms.autoRouterOff'),
            color: 'green',
        });
    } else {
        autoRouterOn.value = !val; // revert optimistic toggle
        toast.add({ title: 'Error', description: 'Could not update auto router', color: 'red' });
    }
};

const seedDefaultRoutingHints = async () => {
    const seeds: { find: (m: Model) => boolean; hint: string }[] = [
        { find: (m) => !!m.is_small_default, hint: t('settings.llms.routingHintSeedSmall') },
        { find: (m) => !!m.is_default, hint: t('settings.llms.routingHintSeedDefault') },
    ];
    let changed = false;
    for (const s of seeds) {
        const m = models.value.find((x) => s.find(x) && x.is_enabled);
        if (m && !modelHint(m)) {
            const r = await useMyFetch(`/llm/models/${m.id}/routing_hint`, {
                method: 'POST',
                body: { hint: s.hint },
            });
            if (r.status.value === 'success') changed = true;
        }
    }
    if (changed) await getModels();
};

const modelHint = (model: Model): string => (model.config?.routing_hint as string) || '';

// ── LLM fallback (org setting llm_fallback + /llm/fallback_order) ──────────
type FallbackEntry = {
    id: string;
    name: string;
    model_id: string;
    provider_type: string;
    provider_name: string;
    is_active: boolean;
};

const fallbackOn = ref(false);
const fallbackOrder = ref<FallbackEntry[]>([]);

const loadFallback = async () => {
    const response = await useMyFetch<any>('/llm/fallback_order', { method: 'GET' });
    const data = response.data.value as any;
    if (data) {
        fallbackOn.value = !!data.enabled;
        fallbackOrder.value = (data.order as FallbackEntry[]) || [];
    }
};

const saveFallbackToggle = async (val: boolean) => {
    const response = await useMyFetch('/organization/settings', {
        method: 'PUT',
        body: { config: { llm_fallback: { value: val } } },
    });
    if (response.status.value === 'success') {
        toast.add({
            title: val ? t('settings.llms.fallbackOn') : t('settings.llms.fallbackOff'),
            color: 'green',
        });
    } else {
        fallbackOn.value = !val; // revert optimistic toggle
        toast.add({ title: 'Error', description: 'Could not update LLM fallback', color: 'red' });
    }
};

const saveFallbackOrder = async () => {
    const response = await useMyFetch('/llm/fallback_order', {
        method: 'POST',
        body: { model_ids: fallbackOrder.value.map((e) => e.id) },
    });
    if (response.status.value === 'success') {
        const data = response.data.value as any;
        fallbackOrder.value = (data?.order as FallbackEntry[]) || fallbackOrder.value;
    } else {
        toast.add({ title: 'Error', description: 'Could not save fallback order', color: 'red' });
        await loadFallback(); // resync with server state
    }
};

// The default model is implicit position 0 — it's what fails INTO the chain.
const defaultModel = computed<Model | undefined>(() => models.value.find((m) => m.is_default));

// 1-based position of a model in the fallback order, or null when not in it.
const fallbackPriority = (model: Model): number | null => {
    const idx = fallbackOrder.value.findIndex((e) => e.id === model.id);
    return idx === -1 ? null : idx + 1;
};

// Positions this model may take: every current slot, plus one at the end when
// it isn't in the chain yet.
const fallbackPriorityOptions = (model: Model): number[] => {
    const n = fallbackOrder.value.length + (fallbackPriority(model) === null ? 1 : 0);
    return Array.from({ length: n }, (_, i) => i + 1);
};

const setFallbackPriority = async (model: Model, raw: string) => {
    const next = fallbackOrder.value.filter((e) => e.id !== model.id);
    const p = raw === '' ? null : parseInt(raw, 10);
    if (p !== null && !Number.isNaN(p)) {
        next.splice(Math.min(Math.max(p - 1, 0), next.length), 0, {
            id: model.id,
            name: model.name,
            model_id: model.model_id,
            provider_type: model.provider.provider_type,
            provider_name: model.provider.name,
            is_active: true,
        });
    }
    fallbackOrder.value = next;
    await saveFallbackOrder();
};

const formatCostPart = (n?: number | null): string =>
    // Up to 3 decimals: decision models are priced like $0.042/M.
    (n == null ? '—' : `$${parseFloat(Number(n).toFixed(3))}`);

const formatPerMinute = (perMillionSeconds?: number | null): string =>
    (perMillionSeconds == null ? '—' : `$${parseFloat((Number(perMillionSeconds) * 60 / 1_000_000).toFixed(5))}`);

const editingHintId = ref<string | null>(null);
const hintDraft = ref<string>('');

const startHintEdit = (model: Model) => {
    hintDraft.value = modelHint(model);
    editingHintId.value = model.id;
};

const saveHint = async (model: Model) => {
    const response = await useMyFetch(`/llm/models/${model.id}/routing_hint`, {
        method: 'POST',
        body: { hint: hintDraft.value },
    });
    if (response.status.value === 'success') {
        editingHintId.value = null;
        await getModels();
        toast.add({ title: 'Routing guidance updated', color: 'green' });
    } else {
        toast.add({ title: 'Error', description: 'Could not update routing guidance', color: 'red' });
    }
};

const providerModalOpen = ref(false);
const editProviderId = ref<string | null>(null);
const addModelModalOpen = ref(false);
// Back to a chat model after the add-model dialog closes (it may have been
// opened for a decision model from the Auto-router modal).
watch(() => addModelModalOpen.value, (isOpen) => { if (!isOpen) addModelKind.value = 'chat'; });

const { hasFeature } = useEnterprise();
// Who can do what on this page. An org LLM admin (`manage_llm`) manages
// everything. A provider manager (an admin named them on one provider) sees
// only their providers' models (the backend scopes /llm/models?manage=true and
// every write) and manages those: credentials, turning models on or off, model
// settings and routing hints — not defaults, access, pricing, fallback or the
// Auto router. (This page used to gate on `manage_llm_settings`, a permission
// the backend never had, so only full admins saw any control.)
const isLlmAdmin = computed(() => useCan('manage_llm'));
const canManageProvider = (providerId: string) =>
    isLlmAdmin.value || useCan('manage', { type: 'llm_provider', id: providerId });
const canManageAnyProvider = computed(() => isLlmAdmin.value || providers.value.some((p) => canManageProvider(p.id)));
const managedProviderNames = computed(() =>
    isLlmAdmin.value ? [] : providers.value.filter((p) => canManageProvider(p.id)).map((p) => p.name));
const canManageAccess = computed(() => hasFeature('llm_access_control') && isLlmAdmin.value);
// Auto model router is an Enterprise feature — the toggle stays visible but
// locked (and the backend rejects enabling it) without the license.
const modelRoutingLicensed = computed(() => hasFeature('model_routing'));
// LLM fallback is likewise Enterprise: visible but locked without a license.
const llmFallbackLicensed = computed(() => hasFeature('llm_fallback'));

const accessModalOpen = ref(false);
const accessModel = ref<Model | null>(null);

// Org defaults can be restricted too: members outside the access list then
// inherit their group's default instead.
const accessIsRestricted = (model: Model) => !!model.is_restricted;
const accessLabel = (model: Model) => (model.is_restricted ? 'Restricted' : 'Everyone');

// Group defaults: badge each model with the groups that default to it.
const groupDefaultsRef = ref<{ refresh: () => Promise<void> } | null>(null);
const groupDefaultsByModel = ref<Record<string, string[]>>({});
const onGroupDefaultRows = (rows: any[]) => {
    const map: Record<string, string[]> = {};
    for (const r of rows || []) {
        for (const id of new Set([r.default_llm_model_id, r.small_default_llm_model_id].filter(Boolean))) {
            (map[id as string] ||= []).push(r.group_name);
        }
    }
    groupDefaultsByModel.value = map;
};
const onAccessUpdated = async () => {
    await getModels();
    await groupDefaultsRef.value?.refresh();
};
const openAccess = (model: Model) => {
    accessModel.value = model;
    accessModalOpen.value = true;
};

// ── Per-model settings card ────────────────────────────────────────────────
// Track the id (not the object) so the card always shows the freshest row
// after getModels() refreshes.
const cardModelId = ref<string | null>(null);
const cardModalOpen = ref(false);
const cardModel = computed<Model | null>(() => models.value.find((m) => m.id === cardModelId.value) || null);

const openModelCard = (model: Model) => {
    if (!canManageProvider(model.provider.id)) return;
    cardModelId.value = model.id;
    cardModalOpen.value = true;
};

// Provider chip filter — click a chip to see only that provider's models.
const providerFilterId = ref<string | null>(null);
const toggleProviderFilter = (providerId: string) => {
    providerFilterId.value = providerFilterId.value === providerId ? null : providerId;
};

const filteredModels = computed<Model[]>(() => {
    let list = models.value;
    if (providerFilterId.value) {
        list = list.filter(model => model.provider.id === providerFilterId.value);
    }
    const query = searchQuery.value.toLowerCase();
    if (!query) return list;

    return list.filter(model => {
        return model.name.toLowerCase().includes(query) ||
               model.provider.name.toLowerCase().includes(query);
    });
});

const getModels = async () => {
  // kind=all: the admin table lists decision models too (pickers never do).
  // manage=true: the models this caller manages, restricted ones included —
  // every model for an LLM admin, their providers' models for a provider
  // manager (the plain list would hide restricted models they can't chat with).
  const response = await useMyFetch<Model[]>('/llm/models', {
      method: 'GET',
      query: { kind: 'all', manage: true },
  });

  models.value = ((response.data.value as unknown as Model[]) || []).filter(m => !['tinker', 'sagemaker'].includes(m.provider?.provider_type));
  if (isModelTrainingEnabled.value) {
    const trained = ((response.data.value as unknown as Model[]) || []).filter(m => m.provider?.provider_type === 'tinker')
    models.value.push(...trained)
  }
  // Enabling, disabling, adding or deleting a model can change the voice model.
  if (models.value.some((m) => m.model_kind === 'transcription') || voiceModelId.value) await loadVoice();
}

const getProviders = async () => {
    const response = await useMyFetch<Provider[]>('/llm/providers', {
        method: 'GET',
    });

    providers.value = ((response.data.value as unknown as Provider[]) || []).filter(p => !['tinker', 'sagemaker'].includes(p.provider_type));
}

// PII protection: which policy each provider gets (read-only here; changed
// on Settings → PII Protection). Shown only when it actually applies.
const piiConfig = ref<any>(null);
const loadPii = async () => {
    if (!hasFeature('pii_protection')) return;
    const res = await useMyFetch('/api/organization/settings');
    piiConfig.value = res.status.value === 'success' ? (res.data.value as any)?.config?.pii_protection || null : null;
};
const piiBadge = (providerId: string): { label: string; exempt: boolean } | null => {
    const cfg = piiConfig.value;
    if (!cfg?.enabled) return null;
    const assigned = cfg.provider_policies?.[providerId];
    if (assigned === 'exempt') return { label: t('settings.llms.piiBadgeExempt'), exempt: true };
    const policy = assigned && assigned !== 'default' && cfg.policies?.[assigned]
        ? cfg.policies[assigned].name
        : t('settings.pii.defaultPolicy');
    return { label: t('settings.llms.piiBadge', { policy }), exempt: false };
};

onMounted(async () => {
    await getModels();
    await getProviders();
    await loadAutoRouter();
    // The fallback chain is org-wide and admin-only to read.
    if (isLlmAdmin.value) await loadFallback();
    await loadPii();
    // /settings/models?add=transcription (the WhatsApp settings link here).
    if (useRoute().query.add === 'transcription' && isLlmAdmin.value) {
        addModelKind.value = 'transcription';
        addModelModalOpen.value = true;
    }
});

const handleProviderModalClose = async (value: boolean) => {
    providerModalOpen.value = value;
    if (!value) {  // Modal is closing
        await getModels();
        await getProviders();
        editProviderId.value = null;
    }
};

const openAddProvider = () => {
    editProviderId.value = null;
    providerModalOpen.value = true;
};

const updateErrorDetail = (response: any): string => {
    const errAny = (response.error as any);
    const err = (errAny && (errAny.value || errAny)) || {};
    return String(err?.data?.detail || err?.data?.message || err?.message || 'Could not update model');
};

const setDefaultModel = async (modelId: string, small = false) => {
    const response = await useMyFetch(`/llm/models/${modelId}/set_default`, {
        method: 'POST',
        query: { small }
    });
    if (response.status.value === 'success') {
        await getModels();
        toast.add({
            title: 'Model updated',
            description: 'Model has been updated successfully',
            color: 'green'
        });
    }
    else {
        toast.add({
            title: 'Error',
            description: updateErrorDetail(response),
            color: 'red'
        });
    }
};

const toggleModel = async (modelId: string, enabled: boolean) => {
    const response = await useMyFetch(`/llm/models/${modelId}/toggle`, {
        method: 'POST',
        query: { enabled }
    });
    if (response.status.value === 'success') {
        await getModels();
        toast.add({
            title: 'Model updated',
            description: 'Model has been updated successfully',
            color: 'green'
        });
    }
    else {
        // Refresh so the toggle reflects the server's actual state instead of
        // staying flipped on a rejected change.
        await getModels();
        toast.add({
            title: 'Error',
            description: updateErrorDetail(response),
            color: 'red'
        });
    }
};

const openManageProvider = (providerId: string) => {
    editProviderId.value = providerId;
    providerModalOpen.value = true;
};

// ── Delete model (Actions menu → confirmation) ─────────────────────────────
const deleteTarget = ref<Model | null>(null);
const isDeletingModel = ref(false);
const deleteConfirmOpen = computed({
    get: () => !!deleteTarget.value,
    set: (value: boolean) => { if (!value) deleteTarget.value = null; },
});

const confirmDeleteModel = async () => {
    if (!deleteTarget.value) return;
    isDeletingModel.value = true;
    try {
        const response = await useMyFetch(`/llm/models/${deleteTarget.value.id}`, { method: 'DELETE' });
        if (response.status.value === 'success') {
            toast.add({ title: t('settings.llms.modelDeleted'), color: 'green' });
            deleteTarget.value = null;
            await getModels();
        } else {
            const errAny = (response.error as any);
            const err = (errAny && (errAny.value || errAny)) || {};
            const detail = err?.data?.detail || err?.data?.message || err?.message || 'Could not delete model';
            toast.add({ title: 'Error', description: String(detail), color: 'red' });
        }
    } finally {
        isDeletingModel.value = false;
    }
};

const buildDropdownItems = (model: Model) => {
    const trained = model.provider?.provider_type === 'tinker'
    const management = trained
        ? { label: t('modelTraining.title'), icon: 'i-heroicons-cpu-chip', click: () => navigateTo('/agents/models/' + model.id) }
        : { label: t('settings.llms.manageProvider'), click: () => openManageProvider(model.provider.id) }
    if (!isLlmAdmin.value) {
        // A provider manager: their model's settings and its provider only.
        return [[
            { label: t('settings.llms.modelSettings'), icon: 'i-heroicons-adjustments-horizontal', click: () => openModelCard(model) },
            management,
        ]];
    }
    const items: any[][] = [[
        {
            label: t('settings.llms.modelSettings'),
            icon: 'i-heroicons-adjustments-horizontal',
            click: () => {
                openModelCard(model);
            }
        },
        ...(isNonChat(model) ? [] : [
        {
            label: t('settings.llms.makeDefault'),
            click: () => {
                setDefaultModel(model.id, false);
            }
        },
        {
            label: t('settings.llms.makeSmallDefault'),
            click: () => {
                setDefaultModel(model.id, true);
            }
        }]),
        ...(model.model_kind !== 'decision' || !useCan('manage_settings') ? [] : [
        defaultDecisionModelId.value === model.id
            ? { label: t('settings.llms.decision.removeDefault'), click: () => { setDefaultDecisionModel(''); } }
            : { label: t('settings.llms.makeDefault'), disabled: !model.is_enabled, click: () => { setDefaultDecisionModel(model.id); } }]),
        management,
    ]];
    if (trained) return items
    items.push([
        {
            label: t('settings.llms.deleteModel'),
            icon: 'i-heroicons-trash',
            danger: true,
            disabled: model.is_default || model.is_small_default,
            click: () => {
                deleteTarget.value = model;
            }
        }
    ]);
    return items;
};

// Memoize dropdown items per model. Building them inline in the template
// (`:items="getDropdownItems(model)"`) returns a fresh array on every render —
// so each row hover (which toggles the hover background) re-created the items
// and thrashed the dropdown popper, making the Actions menu feel frozen.
const dropdownItemsByModel = computed<Record<string, any[][]>>(() => {
    const map: Record<string, any[][]> = {};
    for (const m of models.value) map[m.id] = buildDropdownItems(m);
    return map;
});
</script>
