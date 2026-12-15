<template>
    <UModal v-model="isOpen" :ui="{ width: 'sm:max-w-5xl' }">
        <UCard :ui="{ body: { padding: '' }, header: { padding: 'px-4 py-3' } }">
            <!-- Header -->
            <template #header>
                <div class="flex items-center justify-between">
                    <h3 class="text-base font-semibold text-gray-900 dark:text-white">
                        {{ suggestionsMode ? 'Pending Review' : 'Version Explorer' }}
                    </h3>
                    <UButton
                        color="gray"
                        variant="ghost"
                        icon="i-heroicons-x-mark-20-solid"
                        size="xs"
                        @click="close"
                    />
                </div>
            </template>

            <!-- Two-pane layout -->
            <div class="flex h-[600px]">
                <!-- Left Pane: Builds List -->
                <div class="w-56 border-e border-gray-200 dark:border-gray-800 flex flex-col bg-gray-50/50 dark:bg-gray-950/50">
                    <div class="px-2 py-2 border-b border-gray-200 dark:border-gray-800 bg-white dark:bg-gray-900 relative" ref="dsFilterRef">
                        <button
                            @click="dsFilterDropdownOpen = !dsFilterDropdownOpen"
                            class="w-full flex items-center gap-2 px-2 py-1.5 border border-gray-200 dark:border-gray-800 rounded-md text-xs hover:bg-gray-50 dark:hover:bg-gray-800/50 transition-colors bg-white dark:bg-gray-900"
                        >
                            <DataSourceIcon
                                v-if="selectedDsFilter"
                                :type="(selectedDsFilter as any).type || (selectedDsFilter as any).connections?.[0]?.type"
                                :icon-token="(selectedDsFilter as any).icon_token" :icon="(selectedDsFilter as any).icon"
                                class="h-4 flex-shrink-0"
                            />
                            <Icon v-else name="heroicons:funnel" class="w-4 h-4 text-ink-muted flex-shrink-0" />
                            <span class="truncate flex-1 text-start font-medium text-gray-900 dark:text-white">
                                {{ dsFilterId?.startsWith('folder:') ? folderLabel : selectedDsFilter ? (selectedDsFilter as any).name : 'All data sources' }}
                            </span>
                            <Icon name="heroicons:chevron-down" class="w-3 h-3 text-ink-muted flex-shrink-0" />
                        </button>
                        <Transition
                            enter-active-class="transition ease-out duration-100"
                            enter-from-class="opacity-0 scale-95"
                            enter-to-class="opacity-100 scale-100"
                            leave-active-class="transition ease-in duration-75"
                            leave-from-class="opacity-100 scale-100"
                            leave-to-class="opacity-0 scale-95"
                        >
                            <div
                                v-if="dsFilterDropdownOpen"
                                class="absolute z-20 mt-1 start-2 end-2 bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800 rounded-md shadow-lg overflow-hidden max-h-64 overflow-y-auto"
                            >
                                <button
                                    @click="dsFilterId = null; dsFilterDropdownOpen = false"
                                    class="w-full flex items-center gap-2 px-2 py-1.5 text-xs hover:bg-gray-50 dark:hover:bg-gray-800/50 transition-colors text-start"
                                >
                                    <Icon name="heroicons:funnel" class="w-4 h-4 text-ink-muted flex-shrink-0" />
                                    <span class="truncate flex-1 font-medium">All data sources</span>
                                    <Icon v-if="dsFilterId === null" name="heroicons:check" class="w-3 h-3 text-blue-500" />
                                </button>
                                <AgentFolderChoices :agents="agentList" @select="(_, f) => { dsFilterId = 'folder:' + f.id; folderLabel = f.path; dsFilterDropdownOpen = false }" :selected-folders="dsFilterId?.startsWith('folder:') ? [dsFilterId.slice(7)] : []">
                                  <template #agent="{agent: d, parentPath}">
                                    <button
                                    @click="dsFilterId = d.id; dsFilterDropdownOpen = false"
                                    class="w-full flex items-center gap-2 px-2 py-1.5 text-xs hover:bg-gray-50 dark:hover:bg-gray-800/50 transition-colors text-start border-t border-gray-100 dark:border-gray-800"
                                >
                                    <DataSourceIcon :type="(d as any).type || (d as any).connections?.[0]?.type" :icon-token="(d as any).icon_token" :icon="(d as any).icon" class="h-4 flex-shrink-0" />
                                    <span class="truncate flex-1 font-medium">{{ (d as any).name }}<small v-if="parentPath" class="block truncate text-2xs text-ink-muted">{{ parentPath }}</small></span>
                                    <Icon v-if="dsFilterId === d.id" name="heroicons:check" class="w-3 h-3 text-blue-500" />
                                </button>
                                  </template>
                                </AgentFolderChoices>
                            </div>
                        </Transition>
                    </div>
                    <div class="px-3 py-2 border-b border-gray-200 dark:border-gray-800 bg-white dark:bg-gray-900">
                        <span class="text-xs font-medium text-gray-600 dark:text-gray-400">{{ suggestionsMode ? 'Pending' : 'Builds' }}</span>
                    </div>
                    
                    <!-- Loading builds -->
                    <div v-if="loadingBuilds" class="flex-1 flex items-center justify-center">
                        <Spinner class="w-5 h-5 text-ink-muted" />
                    </div>
                    
                    <!-- Builds list -->
                    <div v-else class="flex-1 overflow-y-auto">
                        <div v-if="!builds.length" class="p-3 text-xs text-ink-muted text-center">
                            {{ suggestionsMode ? 'No pending suggestions' : 'No builds found' }}
                        </div>
                        <button
                            v-for="build in builds"
                            :key="build.id"
                            @click="selectBuild(build)"
                            class="w-full px-3 py-2 text-start border-b border-gray-100 dark:border-gray-800 hover:bg-white dark:hover:bg-gray-900 transition-colors"
                            :class="{ 'bg-white dark:bg-gray-900 border-s-2 border-s-blue-500': selectedBuild?.id === build.id }"
                        >
                            <div class="flex items-center justify-between">
                                <div class="flex items-center gap-1.5 min-w-0">
                                    <span class="text-xs font-medium text-gray-800 dark:text-gray-200 truncate">{{ buildDisplayTitle(build) }}</span>
                                    <!-- Git indicator with tooltip -->
                                    <UTooltip 
                                        v-if="build.git_pr_url" 
                                        :text="`PR: ${build.git_pr_url}`"
                                        :popper="{ placement: 'top' }"
                                    >
                                        <a 
                                            :href="build.git_pr_url" 
                                            target="_blank" 
                                            @click.stop
                                            class="text-purple-500 hover:text-purple-700"
                                        >
                                            <GitBranchIcon class="w-3 h-3" />
                                        </a>
                                    </UTooltip>
                                    <UTooltip 
                                        v-else-if="build.git_pushed_at || build.git_branch_name" 
                                        :text="`Branch: ${build.git_branch_name || 'pushed'}`"
                                        :popper="{ placement: 'top' }"
                                    >
                                        <GitBranchIcon class="w-3 h-3 text-ink-muted" />
                                    </UTooltip>
                                </div>
                                <span v-if="build.is_main" class="text-2xs px-1.5 py-0.5 bg-green-100 dark:bg-green-950 text-green-700 dark:text-green-300 rounded shrink-0">Active</span>
                                <span v-else-if="build.status === 'pending_approval'" class="text-2xs px-1.5 py-0.5 bg-amber-100 dark:bg-amber-950 text-amber-700 dark:text-amber-300 rounded shrink-0">Pending</span>
                                <UTooltip v-else-if="closedByNightly(build)" :text="$t(`nightlyBuild.${closedByNightly(build)}Tip`)">
                                    <span class="text-2xs px-1.5 py-0.5 bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-300 rounded shrink-0">{{ $t(`nightlyBuild.${closedByNightly(build)}`) }}</span>
                                </UTooltip>
                                <span v-else-if="build.status === 'rejected'" class="text-2xs px-1.5 py-0.5 bg-red-100 dark:bg-red-950 text-red-700 dark:text-red-300 rounded shrink-0">Rejected</span>
                            </div>
                            <div class="text-2xs text-gray-500 dark:text-gray-400 mt-0.5 flex items-center gap-1.5">
                                <span>#{{ build.build_number }}</span>
                                <span>•</span>
                                <span>{{ formatDate(build.created_at) }}</span>
                                <span v-if="build.created_by_user_name" class="truncate">• {{ build.source === 'ai' ? `AI for ${build.created_by_user_name}` : build.created_by_user_name }}</span>
                            </div>
                            <div class="flex items-center justify-between mt-0.5">
                                <span class="text-2xs text-ink-muted">
                                    {{ build.total_instructions || 0 }} instructions
                                </span>
                                <!-- Test results indicator -->
                                <div v-if="build.test_passed != null || build.test_failed != null" class="flex items-center gap-1 text-2xs">
                                    <span class="flex items-center gap-0.5 text-green-600">
                                        <UIcon name="i-heroicons-check" class="w-2.5 h-2.5" />
                                        {{ build.test_passed ?? 0 }}
                                    </span>
                                    <span class="flex items-center gap-0.5 text-red-500">
                                        <UIcon name="i-heroicons-x-mark" class="w-2.5 h-2.5" />
                                        {{ build.test_failed ?? 0 }}
                                    </span>
                                </div>
                            </div>
                        </button>
                    </div>
                </div>

                <!-- Right Pane: Build Details -->
                <div class="flex-1 flex flex-col min-w-0">
                    <!-- No build selected -->
                    <div v-if="!selectedBuild" class="flex-1 flex items-center justify-center">
                        <div class="text-center text-ink-muted">
                            <UIcon name="i-heroicons-document-magnifying-glass" class="w-8 h-8 mx-auto mb-2" />
                            <p class="text-sm">Select a build to view details</p>
                        </div>
                    </div>

                    <template v-else>
                        <!-- Build Header -->
                        <div class="px-4 py-3 border-b border-gray-200 dark:border-gray-800 bg-white dark:bg-gray-900 shrink-0">
                            <div class="flex items-start justify-between gap-3">
                                <div class="min-w-0 flex-1">
                                    <div class="flex items-center gap-2 flex-wrap">
                                        <h4 class="text-sm font-semibold text-gray-900 dark:text-white truncate">
                                            {{ buildDisplayTitle(selectedBuild) }}
                                        </h4>
                                        <span v-if="selectedBuild.is_main" class="text-2xs px-2 py-0.5 bg-green-100 dark:bg-green-950 text-green-700 dark:text-green-300 rounded-full shrink-0">
                                            Active
                                        </span>
                                        <span v-else-if="selectedBuild.status === 'pending_approval'" class="text-2xs px-2 py-0.5 bg-amber-100 dark:bg-amber-950 text-amber-700 dark:text-amber-300 rounded-full shrink-0">
                                            Pending
                                        </span>
                                        <UTooltip v-else-if="closedByNightly(selectedBuild)" :text="$t(`nightlyBuild.${closedByNightly(selectedBuild)}Tip`)">
                                            <span class="text-2xs px-2 py-0.5 bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-300 rounded-full shrink-0">{{ $t(`nightlyBuild.${closedByNightly(selectedBuild)}`) }}</span>
                                        </UTooltip>
                                        <span v-else-if="selectedBuild.status === 'rejected'" class="text-2xs px-2 py-0.5 bg-red-100 dark:bg-red-950 text-red-700 dark:text-red-300 rounded-full shrink-0">
                                            Rejected
                                        </span>
                                    </div>
                                    <div class="flex items-center gap-2 text-2xs text-gray-500 dark:text-gray-400 mt-0.5">
                                        <span>#{{ selectedBuild.build_number }} • {{ formatDateTime(selectedBuild.created_at) }}</span>
                                        <span v-if="selectedBuild.created_by_user_name">
                                            • {{ selectedBuild.source === 'ai' ? `AI for ${selectedBuild.created_by_user_name}` : selectedBuild.created_by_user_name }}
                                        </span>
                                        <span v-if="selectedBuild.approved_by_user_name" class="text-green-600">• Approved by {{ selectedBuild.approved_by_user_name }}</span>
                                        <button
                                            @click="copyBuildId"
                                            class="flex items-center text-ink-muted hover:text-gray-700 dark:hover:text-gray-300 transition-colors"
                                            :title="`Copy Build ID: ${selectedBuild.id}`"
                                        >
                                            <UIcon name="i-heroicons-clipboard-document" class="w-3 h-3" />
                                        </button>
                                    </div>
                                    <!-- Build description ("commit message") — read-only -->
                                    <div
                                        v-if="selectedBuild.description"
                                        class="mt-3 mb-3 text-sm text-gray-700 dark:text-gray-300 markdown-wrapper"
                                    >
                                        <MDC :value="selectedBuild.description" class="markdown-content" />
                                    </div>
                                    <!-- View source trace link -->
                                    <button
                                        v-if="canViewConsole && selectedBuild.agent_execution_id && selectedBuild.report_id && selectedBuild.completion_id"
                                        @click="openTraceForSelectedBuild"
                                        class="mt-1 mb-2 flex items-center gap-1 text-2xs text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white transition-colors"
                                    >
                                        <Icon name="heroicons-bug-ant" class="w-3.5 h-3.5" />
                                        View source trace
                                    </button>
                                </div>
                                <div class="flex items-center gap-1.5 shrink-0">

                                    <!-- Git Status Badge -->
                                    <a
                                        v-if="selectedBuild.git_pr_url"
                                        :href="selectedBuild.git_pr_url"
                                        target="_blank"
                                        class="text-2xs px-2 py-0.5 bg-purple-100 dark:bg-purple-950 text-purple-700 dark:text-purple-300 rounded-full hover:bg-purple-200 dark:hover:bg-purple-900/50 transition-colors flex items-center gap-1"
                                    >
                                        <UIcon name="i-heroicons-arrow-top-right-on-square" class="w-2.5 h-2.5" />
                                        PR
                                    </a>
                                    <span
                                        v-else-if="selectedBuild.git_branch_name"
                                        class="text-2xs px-2 py-0.5 bg-gray-100 dark:bg-gray-800 text-gray-600 dark:text-gray-400 rounded-full flex items-center gap-1"
                                    >
                                        <UIcon name="i-heroicons-code-bracket" class="w-2.5 h-2.5" />
                                        {{ selectedBuild.git_branch_name }}
                                    </span>

                                    <!-- Push to Git button - only for non-git-sourced builds -->
                                    <UButton
                                        v-if="gitRepoId && canPushToGit && !selectedBuild.git_pushed_at && selectedBuild.source !== 'git'"
                                        color="gray"
                                        variant="soft"
                                        size="xs"
                                        :icon="pushingToGit ? undefined : 'i-heroicons-cloud-arrow-up'"
                                        :loading="pushingToGit"
                                        @click="pushToGit"
                                    >
                                        Push to Git
                                    </UButton>
                                    
                                    <!-- Publish button - only for unpublished builds (draft or pending_approval) -->
                                    <UButton
                                        v-if="!selectedBuild.is_main && (selectedBuild.status === 'draft' || selectedBuild.status === 'pending_approval') && canPublishBuilds"
                                        color="blue"
                                        variant="solid"
                                        size="xs"
                                        :disabled="publishingBuild"
                                        @click="publishBuild"
                                    >
                                        <template #leading>
                                            <Spinner v-if="publishingBuild" class="w-3 h-3" />
                                            <UIcon v-else name="i-heroicons-rocket-launch" class="w-3 h-3" />
                                        </template>
                                        {{ publishingBuild ? 'Publishing...' : 'Publish' }}
                                    </UButton>
                                    
                                    <!-- Reject button - only for pending_approval builds -->
                                    <UButton
                                        v-if="selectedBuild.status === 'pending_approval' && canCreateBuilds"
                                        color="red"
                                        variant="soft"
                                        size="xs"
                                        :icon="rejectingBuild ? undefined : 'i-heroicons-x-mark'"
                                        :loading="rejectingBuild"
                                        @click="rejectBuild"
                                    >
                                        Reject
                                    </UButton>
                                    
                                    <!-- Rollback button - only show for non-main approved builds with permission -->
                                    <UButton
                                        v-if="!selectedBuild.is_main && selectedBuild.status === 'approved' && canCreateBuilds"
                                        color="amber"
                                        variant="soft"
                                        size="xs"
                                        :icon="rollingBack ? undefined : 'i-heroicons-arrow-path'"
                                        :loading="rollingBack"
                                        @click="rollbackToBuild"
                                    >
                                        Rollback to this version
                                    </UButton>
                                </div>
                            </div>
                        </div>

                        <!-- Loading State -->
                        <div v-if="loadingBuildContent" class="flex-1 flex items-center justify-center">
                            <div class="text-center">
                                <Spinner class="w-6 h-6 text-ink-muted mx-auto mb-2" />
                                <p class="text-xs text-gray-500 dark:text-gray-400">Loading build content...</p>
                            </div>
                        </div>

                        <!-- Diff Section (if previous build exists) -->
                        <div v-if="!loadingBuildContent && diffData && hasDiffChanges" class="border-b border-gray-200 dark:border-gray-800 bg-gradient-to-r from-gray-50 to-white dark:from-gray-900 dark:to-gray-900 shrink-0">
                            <button
                                @click="diffExpanded = !diffExpanded"
                                class="w-full px-4 py-2 flex items-center justify-between hover:bg-gray-50/50 dark:hover:bg-gray-800/50 transition-colors"
                            >
                                <div class="flex items-center gap-2">
                                    <UIcon
                                        :name="diffExpanded ? 'i-heroicons-chevron-down' : 'i-heroicons-chevron-right'"
                                        class="w-3 h-3 text-ink-muted rtl-flip"
                                    />
                                    <span class="text-xs font-medium text-gray-700 dark:text-gray-300">Changes (from Build #{{ diffData.build_a_number }})</span>
                                </div>
                                <div class="flex gap-1.5">
                                    <span v-if="diffData.added_count" class="text-2xs px-1.5 py-0.5 bg-green-100 dark:bg-green-950 text-green-700 dark:text-green-300 rounded">
                                        +{{ diffData.added_count }}
                                    </span>
                                    <span v-if="diffData.modified_count" class="text-2xs px-1.5 py-0.5 bg-amber-100 dark:bg-amber-950 text-amber-700 dark:text-amber-300 rounded">
                                        ~{{ diffData.modified_count }}
                                    </span>
                                    <span v-if="diffData.removed_count" class="text-2xs px-1.5 py-0.5 bg-red-100 dark:bg-red-950 text-red-700 dark:text-red-300 rounded">
                                        −{{ diffData.removed_count }}
                                    </span>
                                </div>
                            </button>
                            
                            <!-- Expanded diff content: unified change list
                                 (mirrors KnowledgeGroup.vue row styling) -->
                            <div v-if="diffExpanded" class="px-4 pb-3 space-y-0.5">
                                <div
                                    v-for="item in allDiffItems"
                                    :key="item.instruction_id + ':' + item.change_type"
                                    :class="[
                                        'py-1 px-1.5 -mx-1.5 rounded hover:bg-gray-50 dark:hover:bg-gray-800/50',
                                        // Fade out unchecked rows (excludable ones only).
                                        (item.change_type !== 'removed' && !selectedInstructionIds.has(item.instruction_id)) ? 'opacity-50' : ''
                                    ]"
                                >
                                    <div
                                        class="flex items-start gap-2 cursor-pointer"
                                        @click="toggleDiffExpand(item.instruction_id)"
                                    >
                                        <UCheckbox
                                            v-if="isBuildEditable && item.change_type !== 'removed'"
                                            :model-value="selectedInstructionIds.has(item.instruction_id)"
                                            color="blue"
                                            @update:model-value="(v: boolean) => toggleInstructionSelection(item.instruction_id, v)"
                                            @click.stop
                                            class="mt-0.5"
                                        />
                                        <!-- Spacer when no checkbox (removed row, or read-only build) -->
                                        <span v-else class="w-4 shrink-0"></span>
                                        <UIcon
                                            :name="isDiffItemExpanded(item.instruction_id) ? 'i-heroicons-chevron-down' : 'i-heroicons-chevron-right'"
                                            class="w-3 h-3 text-ink-muted mt-0.5 shrink-0 rtl-flip"
                                        />
                                        <div class="flex-1 min-w-0">
                                            <div class="flex items-center gap-1.5">
                                                <span
                                                    :class="[
                                                        'text-2xs font-mono font-semibold uppercase tracking-wide shrink-0',
                                                        item.change_type === 'added' ? 'text-green-600' :
                                                        item.change_type === 'modified' ? 'text-blue-600' : 'text-red-600'
                                                    ]"
                                                >
                                                    {{ item.change_type === 'added' ? 'new' : item.change_type === 'modified' ? 'edit' : 'del' }}
                                                </span>
                                                <span class="text-xs text-gray-700 dark:text-gray-300 truncate">
                                                    {{ item.title || truncateText(item.text, 70) }}
                                                </span>
                                                <span
                                                    v-if="item.change_type === 'modified'"
                                                    class="flex items-center gap-1 shrink-0"
                                                >
                                                    <span v-if="diffLineCounts(item).added > 0" class="text-2xs font-mono text-green-600">+{{ diffLineCounts(item).added }}</span>
                                                    <span v-if="diffLineCounts(item).removed > 0" class="text-2xs font-mono text-red-500">−{{ diffLineCounts(item).removed }}</span>
                                                </span>
                                            </div>
                                            <!-- Changed-fields chips (only for modified) -->
                                            <div v-if="item.change_type === 'modified' && item.changed_fields?.length" class="flex flex-wrap gap-1 mt-0.5">
                                                <span
                                                    v-for="f in item.changed_fields"
                                                    :key="f"
                                                    class="inline-flex items-center px-1 py-0.5 bg-gray-100 dark:bg-gray-800 text-gray-600 dark:text-gray-400 rounded text-2xs"
                                                >
                                                    {{ f }}
                                                </span>
                                            </div>
                                        </div>
                                        <button
                                            v-if="isBuildEditable && item.change_type !== 'removed'"
                                            @click.stop="openEditInstruction(item)"
                                            class="shrink-0 flex items-center gap-0.5 px-1.5 py-0.5 text-2xs font-medium text-blue-600 hover:text-blue-700 hover:bg-blue-50 rounded transition-colors"
                                            title="Edit instruction"
                                        >
                                            <UIcon name="i-heroicons-pencil" class="w-3 h-3" />
                                            Edit
                                        </button>
                                    </div>

                                    <!-- Inline expansion: full text / before-after -->
                                    <div
                                        v-if="isDiffItemExpanded(item.instruction_id)"
                                        class="mt-2 ms-10 text-2xs"
                                    >
                                        <template v-if="item.change_type === 'modified'">
                                            <div class="border border-gray-150 dark:border-gray-800 rounded-md overflow-hidden">
                                                <ClientOnly>
                                                    <MonacoDiffEditor
                                                        :original="item.previous_text || ''"
                                                        :modified="item.text || ''"
                                                        height="180px"
                                                        language="plaintext"
                                                    />
                                                </ClientOnly>
                                            </div>
                                        </template>
                                        <template v-else-if="item.change_type === 'added'">
                                            <pre v-text-dir.align class="whitespace-pre-wrap break-words bg-green-50/40 border-s-2 border-s-green-300 ps-2 py-1 text-gray-700 dark:text-gray-300 font-sans" style="unicode-bidi: plaintext; text-align: start;">{{ item.text }}</pre>
                                        </template>
                                        <template v-else>
                                            <pre v-text-dir.align class="whitespace-pre-wrap break-words bg-red-50/40 border-s-2 border-s-red-300 ps-2 py-1 text-gray-700 dark:text-gray-300 font-sans" style="unicode-bidi: plaintext; text-align: start;">{{ item.previous_text || item.text }}</pre>
                                        </template>
                                    </div>
                                </div>
                            </div>
                        </div>

                        <!-- Evals Section - only shown for users with manage_tests permission -->
                        <div v-if="!loadingBuildContent && canManageTests" class="border-b border-gray-100 dark:border-gray-800 shrink-0">
                            <!-- Evals Header -->
                            <button
                                @click="evalsExpanded = !evalsExpanded"
                                class="w-full px-4 py-2 flex items-center justify-between hover:bg-gray-50/50 dark:hover:bg-gray-800/50 transition-colors border-b border-gray-100 dark:border-gray-800 shrink-0 bg-gray-50/50 dark:bg-gray-900/50"
                            >
                                <div class="flex items-center gap-2">
                                    <UIcon
                                        :name="evalsExpanded ? 'i-heroicons-chevron-down' : 'i-heroicons-chevron-right'"
                                        class="w-3 h-3 text-ink-muted rtl-flip"
                                    />
                                    <span class="text-xs font-medium text-gray-700 dark:text-gray-300">Evals</span>
                                    <!-- Show test status badge if available -->
                                    <span 
                                        v-if="selectedBuild?.test_status"
                                        class="text-2xs px-1.5 py-0.5 rounded"
                                        :class="{
                                            'bg-green-100 dark:bg-green-950 text-green-700 dark:text-green-300': selectedBuild.test_status === 'passed',
                                            'bg-red-100 dark:bg-red-950 text-red-700 dark:text-red-300': selectedBuild.test_status === 'failed',
                                            'bg-amber-100 dark:bg-amber-950 text-amber-700 dark:text-amber-300': selectedBuild.test_status === 'pending'
                                        }"
                                    >
                                        {{ selectedBuild.test_status }}
                                    </span>
                                </div>
                            </button>
                            
                            <!-- Evals Content -->
                            <div v-if="evalsExpanded" class="p-3 space-y-3">
                                <!-- No test suites at all -->
                                <div v-if="!loadingTestSuites && testSuites.length === 0" class="text-center py-3">
                                    <p class="text-xs text-gray-500 dark:text-gray-400">
                                        No test cases have been found, create in
                                        <NuxtLink to="/agents" class="text-blue-600 hover:text-blue-700 hover:underline">Agents</NuxtLink>
                                    </p>
                                </div>

                                <!-- Test Suite Selector & Run Button (only show if suites exist) -->
                                <template v-else>
                                    <div class="flex items-center gap-2">
                                        <USelectMenu
                                            v-model="selectedSuiteId"
                                            :options="testSuiteOptions"
                                            value-attribute="value"
                                            option-attribute="label"
                                            placeholder="Select test suite..."
                                            size="xs"
                                            class="flex-1"
                                            :loading="loadingTestSuites"
                                            :ui="{ width: 'w-full' }"
                                        >
                                            <template #leading>
                                                <UIcon name="i-heroicons-beaker" class="w-3.5 h-3.5 text-ink-muted" />
                                            </template>
                                        </USelectMenu>
                                        
                                        <UButton
                                            color="blue"
                                            size="xs"
                                            :loading="runningEval"
                                            :disabled="!selectedSuiteId || runningEval || !hasTestCases"
                                            @click="runEval"
                                        >
                                            <template #leading>
                                                <Spinner v-if="runningEval" class="w-3 h-3" />
                                                <UIcon v-else name="i-heroicons-play" class="w-3 h-3" />
                                            </template>
                                            Run
                                        </UButton>
                                    </div>
                                    
                                    <!-- No test cases in selected suite -->
                                    <div v-if="selectedSuiteId && !hasTestCases && !loadingTestSuites" class="text-center py-2">
                                        <p class="text-xs text-gray-500 dark:text-gray-400">
                                            No test cases have been found, create in 
                                            <NuxtLink to="/agents" class="text-blue-600 hover:text-blue-700 hover:underline">Agents</NuxtLink>
                                        </p>
                                    </div>

                                    <!-- Current/Active Test Run -->
                                    <div v-if="activeTestRun" class="bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800 rounded-lg p-3 space-y-2">
                                        <div class="flex items-center justify-between">
                                            <div class="flex items-center gap-2">
                                                <Spinner v-if="activeTestRun.status === 'in_progress'" class="w-3.5 h-3.5 text-blue-500" />
                                                <UIcon 
                                                    v-else-if="activeTestRun.status === 'success'" 
                                                    name="i-heroicons-check-circle" 
                                                    class="w-3.5 h-3.5 text-green-500" 
                                                />
                                                <UIcon 
                                                    v-else 
                                                    name="i-heroicons-x-circle" 
                                                    class="w-3.5 h-3.5 text-red-500" 
                                                />
                                                <span class="text-xs font-medium text-gray-700 dark:text-gray-300">
                                                    {{ activeTestRun.title || 'Test Run' }}
                                                </span>
                                            </div>
                                            <span 
                                                class="text-2xs px-1.5 py-0.5 rounded-full"
                                                :class="{
                                                    'bg-blue-100 dark:bg-blue-950 text-blue-700 dark:text-blue-300': activeTestRun.status === 'in_progress',
                                                    'bg-green-100 dark:bg-green-950 text-green-700 dark:text-green-300': activeTestRun.status === 'success',
                                                    'bg-red-100 dark:bg-red-950 text-red-700 dark:text-red-300': activeTestRun.status === 'error' || activeTestRun.status === 'fail'
                                                }"
                                            >
                                                {{ prettyStatus(activeTestRun.status) }}
                                            </span>
                                        </div>

                                        <!-- Test Results Summary -->
                                        <div class="flex flex-wrap items-center gap-1.5 text-2xs">
                                            <span class="inline-flex items-center px-1.5 py-0.5 rounded border bg-slate-50 text-slate-600 border-slate-200">
                                                Cases: {{ testResultsSummary.total }}
                                            </span>
                                            <span class="inline-flex items-center px-1.5 py-0.5 rounded border bg-green-50 dark:bg-green-950 text-green-700 dark:text-green-300 border-green-200 dark:border-green-800">
                                                Pass: {{ testResultsSummary.passed }}
                                            </span>
                                            <span class="inline-flex items-center px-1.5 py-0.5 rounded border bg-red-50 dark:bg-red-950 text-red-700 dark:text-red-300 border-red-200 dark:border-red-800">
                                                Fail: {{ testResultsSummary.failed }}
                                            </span>
                                            <span v-if="testResultsSummary.inProgress > 0" class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded border bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300 border-blue-200 dark:border-blue-800">
                                                <Spinner class="w-2.5 h-2.5" />
                                                Running: {{ testResultsSummary.inProgress }}
                                            </span>
                                        </div>

                                        <!-- Progress bar -->
                                        <div v-if="activeTestRun.status === 'in_progress'" class="w-full bg-gray-100 dark:bg-gray-800 rounded-full h-1.5">
                                            <div 
                                                class="bg-blue-500 h-1.5 rounded-full transition-all duration-300"
                                                :style="{ width: `${testResultsSummary.progressPercent}%` }"
                                            />
                                        </div>

                                        <!-- Link to full results -->
                                        <div class="flex items-center justify-between pt-1">
                                            <span class="text-2xs text-ink-muted">
                                                Started {{ formatTimeAgo(activeTestRun.started_at || activeTestRun.created_at) }}
                                            </span>
                                            <NuxtLink 
                                                :to="`/evals/runs/${activeTestRun.id}`" 
                                                class="text-2xs text-blue-500 hover:underline flex items-center gap-0.5"
                                            >
                                                View details
                                                <UIcon name="i-heroicons-arrow-top-right-on-square" class="w-2.5 h-2.5" />
                                            </NuxtLink>
                                        </div>
                                    </div>

                                    <!-- Previous test runs for this build -->
                                    <div v-if="buildTestRuns.length > 0 && (!activeTestRun || buildTestRuns.length > 1)">
                                        <div class="text-2xs font-medium text-gray-500 dark:text-gray-400 mb-1.5">Previous Runs</div>
                                        <div class="space-y-1">
                                            <div 
                                                v-for="run in displayedTestRuns" 
                                                :key="run.id"
                                                class="flex items-center justify-between px-2 py-1.5 bg-gray-50 dark:bg-gray-900 rounded text-2xs hover:bg-gray-100 dark:hover:bg-gray-800/70 transition-colors"
                                            >
                                                <div class="flex items-center gap-1.5">
                                                    <UIcon 
                                                        :name="run.status === 'success' ? 'i-heroicons-check-circle' : 'i-heroicons-x-circle'" 
                                                        :class="run.status === 'success' ? 'text-green-500' : 'text-red-500'"
                                                        class="w-3 h-3" 
                                                    />
                                                    <span class="text-gray-600 dark:text-gray-400">{{ run.title || 'Test Run' }}</span>
                                                </div>
                                                <div class="flex items-center gap-2">
                                                    <span class="text-ink-muted">{{ formatTimeAgo(run.created_at) }}</span>
                                                    <NuxtLink 
                                                        :to="`/evals/runs/${run.id}`" 
                                                        class="text-blue-500 hover:underline"
                                                    >
                                                        View
                                                    </NuxtLink>
                                                </div>
                                            </div>
                                        </div>
                                    </div>
                                </template>
                            </div>
                        </div>

                        <!-- Instructions Section (Collapsible) -->
                        <div v-if="!loadingBuildContent" class="flex-1 overflow-hidden flex flex-col min-h-0">
                            <!-- Instructions Header -->
                            <button
                                @click="instructionsExpanded = !instructionsExpanded"
                                class="w-full px-4 py-2 flex items-center justify-between hover:bg-gray-50/50 dark:hover:bg-gray-800/50 transition-colors border-b border-gray-100 dark:border-gray-800 shrink-0 bg-gray-50/50 dark:bg-gray-900/50"
                            >
                                <div class="flex items-center gap-2">
                                    <UIcon
                                        :name="instructionsExpanded ? 'i-heroicons-chevron-down' : 'i-heroicons-chevron-right'"
                                        class="w-3 h-3 text-ink-muted rtl-flip"
                                    />
                                    <span class="text-xs font-medium text-gray-700 dark:text-gray-300">Instructions</span>
                                    <span class="text-2xs text-ink-muted">({{ totalInstructions }})</span>
                                </div>
                            </button>
                            
                            <!-- Instructions Content -->
                            <div v-if="instructionsExpanded" class="flex-1 overflow-auto p-3">
                                <div class="bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800 rounded-lg overflow-hidden">
                                    <InstructionsTable
                                        :instructions="instructions"
                                        :loading="loadingInstructions"
                                        :compact="true"
                                        :show-source="true"
                                        :show-category="true"
                                        :show-data-source="false"
                                        :show-load-mode="true"
                                        :show-labels="false"
                                        :show-status="true"
                                        :show-pagination="totalInstructions > pageSize"
                                        :current-page="currentPage"
                                        :page-size="pageSize"
                                        :total-items="totalInstructions"
                                        :total-pages="totalPages"
                                        :visible-pages="visiblePages"
                                        empty-title="No instructions"
                                        empty-message="This build contains no instructions."
                                        @page-change="handlePageChange"
                                        @click="handleInstructionClick"
                                    />
                                </div>
                            </div>
                        </div>
                    </template>
                </div>
            </div>
        </UCard>
    </UModal>
    
    <!-- Edit Instruction Modal -->
    <UModal v-model="showEditInstruction" :ui="{ width: 'sm:max-w-2xl' }">
        <UCard :ui="{ body: { padding: '' }, header: { padding: 'px-4 py-3' } }">
            <template #header>
                <div class="flex items-center justify-between">
                    <h3 class="text-sm font-semibold text-gray-900 dark:text-white">Edit Instruction</h3>
                    <UButton
                        color="gray"
                        variant="ghost"
                        icon="i-heroicons-x-mark"
                        size="xs"
                        @click="closeEditInstruction"
                    />
                </div>
            </template>
            <div
                v-if="selectedBuild?.status === 'pending_approval'"
                class="mx-4 mt-3 mb-1 flex items-start gap-2 px-3 py-2 bg-amber-50 dark:bg-amber-950 border border-amber-200 dark:border-amber-800 rounded text-xs text-amber-800 dark:text-amber-300"
            >
                <UIcon name="i-heroicons-exclamation-triangle" class="w-4 h-4 shrink-0 mt-0.5" />
                <span>
                    This instruction is part of a build pending approval. Changes here will update the pending build — they won't go live until the build is published.
                    <button
                        @click="closeEditInstruction"
                        class="ms-1 font-medium text-amber-900 underline hover:text-amber-950"
                    >
                        View build #{{ selectedBuild.build_number }}
                    </button>
                </span>
            </div>
            <InstructionGlobalCreateComponent
                v-if="editingInstruction"
                :instruction="editingInstruction"
                :target-build-id="editTargetBuildId"
                @instructionSaved="onInstructionSaved"
                @cancel="closeEditInstruction"
            />
        </UCard>
    </UModal>

    <!-- Agent Trace modal — opened from the "View trace" button on builds
         that were produced by an agent execution. -->
    <TraceModal
        v-if="canViewConsole"
        v-model="showTraceModal"
        :report-id="traceReportId"
        :completion-id="traceCompletionId"
    />
</template>

<script setup lang="ts">
import { copyText } from '~/utils/clipboard'
import Spinner from '~/components/Spinner.vue'
import MonacoDiffEditor from '~/components/MonacoDiffEditor.vue'
import InstructionsTable from '~/components/instructions/InstructionsTable.vue'
import GitBranchIcon from '~/components/icons/GitBranchIcon.vue'
import InstructionGlobalCreateComponent from '~/components/InstructionGlobalCreateComponent.vue'
import DataSourceIcon from '~/components/DataSourceIcon.vue'
import type { Instruction } from '~/composables/useInstructionHelpers'
import { useCanAny, useCanAccessMonitoring } from '~/composables/usePermissions'
import { useAgent } from '~/composables/useAgent'
import { onClickOutside } from '@vueuse/core'

const { t } = useI18n()

// Loaded on demand — the trace viewer renders tool results, so its subtree
// statically reaches echarts (RenderVisual) and ag-grid (RenderTable). Keeping
// it lazy means opening a build explorer no longer costs the chart and grid
// bundles up front; they arrive when a trace is actually viewed.
const TraceModal = defineAsyncComponent(() => import('~/components/console/TraceModal.vue'))

interface Build {
    id: string
    build_number: number
    title?: string  // Auto-generated or user-provided title
    description?: string  // Commit-message style rationale (from harness evidence)
    is_main: boolean
    status: string
    source?: string  // 'user' | 'git' | 'ai'
    base_build_id?: string  // The build this was forked from (for diff comparison)
    // Agent execution trigger + resolved trace coordinates
    agent_execution_id?: string
    report_id?: string
    completion_id?: string
    created_at: string
    total_instructions?: number
    added_count?: number
    modified_count?: number
    removed_count?: number
    git_branch_name?: string
    git_pr_url?: string
    git_pushed_at?: string
    // Test integration
    test_run_id?: string
    test_status?: 'pending' | 'passed' | 'failed'
    // Test summary from linked test run
    test_passed?: number
    test_failed?: number
    // User info
    created_by_user_id?: string
    created_by_user_name?: string
    approved_by_user_id?: string
    approved_by_user_name?: string
}

interface TestSuite {
    id: string
    name: string
    description?: string
    tests_count?: number
}

interface TestRun {
    id: string
    suite_ids?: string
    title?: string
    status: 'in_progress' | 'success' | 'error' | 'fail'
    started_at?: string
    finished_at?: string
    created_at: string
    build_id?: string
    build_number?: number
    summary_json?: {
        total?: number
        passed?: number
        failed?: number
    }
}

interface TestResult {
    id: string
    run_id: string
    case_id: string
    status: 'in_progress' | 'pass' | 'fail' | 'error'
}

interface DiffInstructionItem {
    instruction_id: string
    change_type: 'added' | 'removed' | 'modified'
    title?: string
    text: string
    category?: string
    source_type?: string
    status?: string
    load_mode?: string
    previous_text?: string
    previous_title?: string
    previous_status?: string
    previous_load_mode?: string
    previous_category?: string
    changed_fields?: string[]
    // References changes
    references_added?: number
    references_removed?: number
    // Version IDs for editing
    from_version_id?: string  // Version in parent build (for restore/revert)
    to_version_id?: string    // Version in current build (for added/modified)
}

interface BuildDiffDetailedResponse {
    build_a_id: string
    build_b_id: string
    build_a_number: number
    build_b_number: number
    items: DiffInstructionItem[]
    added_count: number
    modified_count: number
    removed_count: number
}

interface BuildContent {
    id: string
    build_id: string
    instruction_id: string
    instruction_version_id: string
    version_number?: number
    text?: string
    title?: string
    content_hash?: string
    load_mode?: string
    instruction_status?: string
    instruction_category?: string
}

interface Props {
    modelValue: boolean
    buildId?: string
    compareToBuildId?: string
    gitRepoId?: string  // Git repository ID for push operations
    suggestionsMode?: boolean  // Filter to pending_approval builds only
    userOnly?: boolean  // Only show builds created by current user
}

const props = defineProps<Props>()

// Computed for template access
const gitRepoId = computed(() => props.gitRepoId)
const suggestionsMode = computed(() => props.suggestionsMode)
const userOnly = computed(() => props.userOnly)
const emit = defineEmits<{
    'update:modelValue': [value: boolean]
    'rollback': [newBuildId: string]
    // A row in the build's instruction list was clicked; the host opens it.
    'open-instruction': [instructionId: string]
}>()

// State
const loadingBuilds = ref(false)
const loadingInstructions = ref(false)
const loadingDiff = ref(false)
const rollingBack = ref(false)
const pushingToGit = ref(false)
const publishingBuild = ref(false)
const rejectingBuild = ref(false)
const builds = ref<Build[]>([])
const selectedBuild = ref<Build | null>(null)

// DS filter (top of left pane). null = all data sources.
const { agents: agentList } = useAgent()
const folderLabel = ref('')
const dsFilterId = ref<string | null>(null)
const dsFilterDropdownOpen = ref(false)
const dsFilterRef = ref<HTMLElement | null>(null)
const selectedDsFilter = computed(() => agentList.value.find(a => a.id === dsFilterId.value) || null)
onClickOutside(dsFilterRef, () => { dsFilterDropdownOpen.value = false })
watch(dsFilterId, () => { fetchBuilds() })
const mainBuild = ref<Build | null>(null)  // Stored separately for diff comparison
const instructions = ref<Instruction[]>([])
const diffData = ref<BuildDiffDetailedResponse | null>(null)
// Per-row expansion state in the unified changes list.
const expandedDiffItems = ref<Set<string>>(new Set())
// Checkbox selection for publish filtering. Default-all-selected whenever
// diffData loads; only 'added' + 'modified' rows are checkable (unchecking a
// 'removed' row has no effect in publish_build's filter semantics).
const selectedInstructionIds = ref<Set<string>>(new Set())

const isDiffItemExpanded = (id: string) => expandedDiffItems.value.has(id)
const toggleDiffExpand = (id: string) => {
    const next = new Set(expandedDiffItems.value)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    expandedDiffItems.value = next
}
const toggleInstructionSelection = (id: string, checked: boolean) => {
    const next = new Set(selectedInstructionIds.value)
    if (checked) next.add(id)
    else next.delete(id)
    selectedInstructionIds.value = next
}

// Cheap line-count based diff stats for the row header.
const diffLineCounts = (item: DiffInstructionItem) => {
    const prev = (item.previous_text || '').split('\n')
    const next = (item.text || '').split('\n')
    const prevSet = new Set(prev)
    const nextSet = new Set(next)
    let added = 0, removed = 0
    for (const l of next) if (!prevSet.has(l)) added++
    for (const l of prev) if (!nextSet.has(l)) removed++
    return { added, removed }
}
const diffExpanded = ref(true)
const instructionsExpanded = ref(false)
const evalsExpanded = ref(true)

// Edit instruction state
const showEditInstruction = ref(false)
const editingInstruction = ref<any>(null)
const editTargetBuildId = ref<string | null>(null)  // Capture build ID at click time

// Evals state
const loadingTestSuites = ref(false)
const runningEval = ref(false)
const testSuites = ref<TestSuite[]>([])
const selectedSuiteId = ref<string | null>(null)
const selectedSuiteCaseCount = ref<number>(0)
const activeTestRun = ref<TestRun | null>(null)
const buildTestRuns = ref<TestRun[]>([])
const testResults = ref<TestResult[]>([])
const pollInterval = ref<ReturnType<typeof setInterval> | null>(null)

const toast = useToast()

// Permission check - use computed for reactivity
// Approve/reject/publish/rollback are allowed for users with manage_instructions
// on at least one data source. The backend additionally enforces per-DS access
// on every build operation via _enforce_build_ds_access.
const canCreateBuilds = computed(() => useCanAny('manage_instructions', 'data_source'))
const canPublishBuilds = computed(() => canCreateBuilds.value || useCanAny('manage', 'folder'))
const canManageTests = computed(() => useCanAny('manage_evals', 'data_source'))
// Pushing to git needs ORG-level manage_instructions (the /git/{id}/push gate);
// per-agent manage_instructions is enough for builds but would 403 here.
const canPushToGit = computed(() => useCan('manage_instructions'))
// Builds carry trace coordinates but not the agents behind the report, so gate
// on console access (org-wide or agent manager) and let the backend's
// ConsoleScope scope the per-report drill-down. `view_console` was never a
// registry permission — it hid this from everyone but a full org admin.
const canViewConsole = computed(() => useCanAccessMonitoring())

// TraceModal state (opened from the "View trace" button on builds that were
// produced by an agent execution).
const showTraceModal = ref(false)
const traceReportId = ref<string>('')
const traceCompletionId = ref<string>('')
const openTraceForSelectedBuild = () => {
    const b = selectedBuild.value
    if (!b?.report_id || !b?.completion_id) return
    traceReportId.value = b.report_id
    traceCompletionId.value = b.completion_id
    showTraceModal.value = true
}

// Pagination
const currentPage = ref(1)
const pageSize = ref(25)
const totalInstructions = ref(0)

const totalPages = computed(() => Math.ceil(totalInstructions.value / pageSize.value) || 1)
const visiblePages = computed(() => {
    const pages: number[] = []
    const total = totalPages.value
    const current = currentPage.value
    
    let start = Math.max(1, current - 2)
    let end = Math.min(total, start + 4)
    
    if (end - start < 4) {
        start = Math.max(1, end - 4)
    }
    
    for (let i = start; i <= end; i++) {
        pages.push(i)
    }
    return pages
})

const isOpen = computed({
    get: () => props.modelValue,
    set: (value) => emit('update:modelValue', value)
})

// Computed - filter diff items by type
const addedItems = computed(() => 
    diffData.value?.items.filter(i => i.change_type === 'added') || []
)
const modifiedItems = computed(() => 
    diffData.value?.items.filter(i => i.change_type === 'modified') || []
)
const removedItems = computed(() => 
    diffData.value?.items.filter(i => i.change_type === 'removed') || []
)
const hasDiffChanges = computed(() =>
    (diffData.value?.added_count || 0) +
    (diffData.value?.modified_count || 0) +
    (diffData.value?.removed_count || 0) > 0
)
// Unified list: added + modified + removed in deterministic order.
const allDiffItems = computed<DiffInstructionItem[]>(() => {
    const items = diffData.value?.items || []
    const order = { added: 0, modified: 1, removed: 2 } as Record<string, number>
    return [...items].sort((a, b) => (order[a.change_type] ?? 9) - (order[b.change_type] ?? 9))
})

// Seed default-all-selected whenever a new diff loads. Excludes 'removed'
// rows since publish_build's instruction_ids filter can't un-remove.
watch(diffData, (next) => {
    const picks = new Set<string>()
    for (const item of next?.items || []) {
        if (item.change_type !== 'removed') picks.add(item.instruction_id)
    }
    selectedInstructionIds.value = picks
    expandedDiffItems.value = new Set()
}, { immediate: true })

// Nightly learning closes absorbed / stale AI suggestions with a marker — not
// a reviewer's rejection, so they get their own badge.
function closedByNightly(build: any): 'merged' | 'expired' | null {
    if (build?.status !== 'rejected') return null
    const reason = build.rejection_reason || ''
    if (reason.startsWith('[merged]')) return 'merged'
    if (reason.startsWith('[expired]')) return 'expired'
    return null
}

// Build is editable if it's in draft or pending_approval status (not yet published)
const isBuildEditable = computed(() => 
    (selectedBuild.value?.status === 'draft' || selectedBuild.value?.status === 'pending_approval') && canCreateBuilds.value
)

const loadingBuildContent = computed(() => loadingDiff.value || loadingInstructions.value)

// Evals computed properties
const testSuiteOptions = computed(() => 
    testSuites.value.map(s => ({
        value: s.id,
        label: `${s.name} (${s.tests_count || 0} tests)`
    }))
)

const testResultsSummary = computed(() => {
    const results = testResults.value
    const total = results.length
    const passed = results.filter(r => r.status === 'pass').length
    const failed = results.filter(r => r.status === 'fail' || r.status === 'error').length
    const inProgress = results.filter(r => r.status === 'in_progress').length
    const completed = passed + failed
    const progressPercent = total > 0 ? Math.round((completed / total) * 100) : 0
    
    return { total, passed, failed, inProgress, progressPercent }
})

const displayedTestRuns = computed(() => {
    // Filter out the active run and show only completed runs
    return buildTestRuns.value
        .filter(r => r.id !== activeTestRun.value?.id && r.status !== 'in_progress')
        .slice(0, 3)
})

const hasTestCases = computed(() => selectedSuiteCaseCount.value > 0)

// Methods
const truncateText = (text: string, maxLength: number) => {
    if (!text) return ''
    return text.length > maxLength ? text.slice(0, maxLength) + '...' : text
}

const formatLoadMode = (mode?: string) => {
    if (!mode) return '?'
    const labels: Record<string, string> = {
        always: 'Always',
        intelligent: 'Smart',
        disabled: 'Disabled'
    }
    return labels[mode] || mode
}

const fetchBuilds = async () => {
    loadingBuilds.value = true
    try {
        // In suggestions mode, only fetch pending_approval builds
        // Otherwise fetch all builds for the Version Explorer
        const statusParam = props.suggestionsMode ? 'pending_approval' : 'all'
        const createdByParam = props.userOnly ? '&created_by=me' : ''
        const dsParam = dsFilterId.value?.startsWith('folder:') ? '&folder_id=' + encodeURIComponent(dsFilterId.value.slice(7)) : dsFilterId.value ? `&data_source_id=${dsFilterId.value}` : ''
        const response = await useMyFetch<{ items: Build[], total: number }>(`/builds?limit=50&status=${statusParam}${createdByParam}${dsParam}`)
        if (response.data.value) {
            builds.value = response.data.value.items || []
        }
        if (!builds.value.length) {
            selectedBuild.value = null
            instructions.value = []
            diffData.value = null
        } else if (selectedBuild.value && !builds.value.find(b => b.id === selectedBuild.value!.id)) {
            selectedBuild.value = null
            instructions.value = []
            diffData.value = null
        }
    } catch (e) {
        console.error('Failed to fetch builds:', e)
    } finally {
        loadingBuilds.value = false
    }
}

const selectBuild = async (build: Build) => {
    selectedBuild.value = build
    currentPage.value = 1
    
    // Fetch instructions and diff in parallel
    await Promise.all([
        fetchInstructions(),
        fetchDiff()
    ])
}

const fetchInstructions = async () => {
    if (!selectedBuild.value) return
    
    loadingInstructions.value = true
    try {
        const response = await useMyFetch<{ items: BuildContent[], total: number, build_id: string, build_number: number }>(
            `/builds/${selectedBuild.value.id}/contents`
        )
        if (response.data.value) {
            const data = response.data.value
            // Transform BuildContent to Instruction format for InstructionsTable
            instructions.value = (data.items || []).map((content: BuildContent) => ({
                id: content.instruction_id,
                text: content.text || '',
                title: content.title,
                status: content.instruction_status || 'published',
                category: content.instruction_category || 'general',
                load_mode: content.load_mode || 'always',
                source_type: 'user', // Not available in BuildContent, default to user
                version_number: content.version_number,
                // Required fields with defaults for InstructionsTable compatibility
                organization_id: '',
                data_sources: [],
                created_at: '',
                updated_at: '',
            })) as unknown as Instruction[]
            totalInstructions.value = data.total || instructions.value.length
        }
    } catch (e) {
        console.error('Failed to fetch instructions:', e)
        instructions.value = []
        totalInstructions.value = 0
    } finally {
        loadingInstructions.value = false
    }
}

const fetchMainBuild = async () => {
    try {
        const response = await useMyFetch<Build>('/builds/main')
        if (response.data.value) {
            mainBuild.value = response.data.value
        }
    } catch (e) {
        console.error('Failed to fetch main build:', e)
        mainBuild.value = null
    }
}

const fetchDiff = async () => {
    if (!selectedBuild.value) return
    
    // Compare against base_build (what the build was forked from) to show user's actual changes
    // This prevents showing "removed" items for things added to main after this build was created
    let compareToBuildId = selectedBuild.value.base_build_id
    
    // Fallback to main if no base_build_id (for older builds or main build itself)
    if (!compareToBuildId) {
        const mainBuildForDiff = mainBuild.value || builds.value.find(b => b.is_main)
        if (mainBuildForDiff && mainBuildForDiff.id !== selectedBuild.value.id) {
            compareToBuildId = mainBuildForDiff.id
        }
    }
    
    // Don't diff if this IS the main build or no comparison target exists
    if (!compareToBuildId || compareToBuildId === selectedBuild.value.id) {
        diffData.value = null
        return
    }
    
    loadingDiff.value = true
    try {
        const response = await useMyFetch<BuildDiffDetailedResponse>(
            `/builds/${selectedBuild.value.id}/diff/details?compare_to=${compareToBuildId}`
        )
        if (response.data.value) {
            diffData.value = response.data.value
        }
    } catch (e) {
        console.error('Failed to fetch diff:', e)
        diffData.value = null
    } finally {
        loadingDiff.value = false
    }
}

const close = () => {
    emit('update:modelValue', false)
}

const rollbackToBuild = async () => {
    if (!selectedBuild.value || rollingBack.value) return
    
    rollingBack.value = true
    try {
        const response = await useMyFetch(`/builds/${selectedBuild.value.id}/rollback`, {
            method: 'POST'
        })
        
        if (response.error.value) {
            throw new Error((response.error.value as any)?.data?.detail || 'Failed to rollback')
        }
        
        toast.add({
            title: 'Rollback successful',
            description: `Created new build from Build #${selectedBuild.value.build_number}`,
            color: 'green',
            icon: 'i-heroicons-check-circle'
        })
        
        // Refresh builds list and select the new main build
        await fetchBuilds()
        const newMainBuild = builds.value.find(b => b.is_main)
        if (newMainBuild) {
            await selectBuild(newMainBuild)
            // Emit rollback event so parent can refresh its data
            emit('rollback', newMainBuild.id)
        }
    } catch (e: any) {
        console.error('Rollback failed:', e)
        toast.add({
            title: 'Rollback failed',
            description: e.message || 'An error occurred',
            color: 'red',
            icon: 'i-heroicons-x-circle'
        })
    } finally {
        rollingBack.value = false
    }
}

const publishBuild = async () => {
    if (!selectedBuild.value || publishingBuild.value) return

    // Include selected (added/modified) + all removed instruction ids. The
    // backend filter drops any BuildContent row whose instruction_id isn't in
    // the list before promoting — removed rows have no content row by
    // definition, so their ids are effectively a no-op but we include them
    // for symmetry and to future-proof against filter semantic changes.
    const selectedIds = Array.from(selectedInstructionIds.value)
    const removedIds = (diffData.value?.items || [])
        .filter(i => i.change_type === 'removed')
        .map(i => i.instruction_id)
    const instructionIds = Array.from(new Set([...selectedIds, ...removedIds]))

    publishingBuild.value = true
    try {
        const response = await useMyFetch(`/builds/${selectedBuild.value.id}/publish`, {
            method: 'POST',
            body: { instruction_ids: instructionIds },
        })
        
        if (response.error.value) {
            throw new Error((response.error.value as any)?.data?.detail || 'Failed to publish build')
        }
        
        toast.add({
            title: 'Build published',
            description: `Build #${selectedBuild.value.build_number} is now live`,
            color: 'green',
            icon: 'i-heroicons-rocket-launch'
        })
        
        // Refresh builds list and the currently-selected build's data.
        // In suggestionsMode the list only contains pending_approval builds,
        // so the just-published build will drop out — refetch it by id so
        // the detail pane reflects the new status instead of staying stale.
        const publishedId = selectedBuild.value.id
        await fetchBuilds()

        try {
            const r = await useMyFetch<Build>(`/builds/${publishedId}`)
            if (r.data.value) {
                selectedBuild.value = r.data.value as Build
                await Promise.all([fetchInstructions(), fetchDiff()])
            }
        } catch (refreshErr) {
            console.warn('Failed to refresh published build:', refreshErr)
        }
    } catch (e: any) {
        console.error('Publish failed:', e)
        toast.add({
            title: 'Publish failed',
            description: e.message || 'An error occurred',
            color: 'red',
            icon: 'i-heroicons-x-circle'
        })
    } finally {
        publishingBuild.value = false
    }
}

const rejectBuild = async () => {
    if (!selectedBuild.value || rejectingBuild.value) return
    
    rejectingBuild.value = true
    try {
        const response = await useMyFetch(`/builds/${selectedBuild.value.id}/reject`, {
            method: 'POST',
            body: {
                reason: 'Rejected via Version Explorer'
            }
        })
        
        if (response.error.value) {
            throw new Error((response.error.value as any)?.data?.detail || 'Failed to reject build')
        }
        
        toast.add({
            title: 'Build rejected',
            description: `Build #${selectedBuild.value.build_number} has been rejected`,
            color: 'amber',
            icon: 'i-heroicons-x-circle'
        })
        
        // Update local state
        if (selectedBuild.value) {
            selectedBuild.value.status = 'rejected'
        }
        
        // Refresh builds list
        await fetchBuilds()
        
        // Re-select the current build to update the UI
        const updatedBuild = builds.value.find(b => b.id === selectedBuild.value?.id)
        if (updatedBuild) {
            selectedBuild.value = updatedBuild
        }
    } catch (e: any) {
        console.error('Reject failed:', e)
        toast.add({
            title: 'Reject failed',
            description: e.message || 'An error occurred',
            color: 'red',
            icon: 'i-heroicons-x-circle'
        })
    } finally {
        rejectingBuild.value = false
    }
}

const removeChange = async (item: DiffInstructionItem) => {
    if (!selectedBuild.value || !isBuildEditable.value) return
    
    try {
        if (item.change_type === 'added') {
            // Remove the added instruction from the build
            const response = await useMyFetch(`/builds/${selectedBuild.value.id}/contents/${item.instruction_id}`, {
                method: 'DELETE'
            })
            
            if (response.error.value) {
                throw new Error((response.error.value as any)?.data?.detail || 'Failed to remove instruction')
            }
            
            toast.add({
                title: 'Change removed',
                description: 'Addition reverted',
                color: 'blue',
                icon: 'i-heroicons-arrow-uturn-left'
            })
        } else if (item.change_type === 'modified' && item.from_version_id) {
            // Revert to the previous version
            const response = await useMyFetch(`/builds/${selectedBuild.value.id}/contents/${item.instruction_id}`, {
                method: 'PUT',
                body: {
                    instruction_version_id: item.from_version_id
                }
            })
            
            if (response.error.value) {
                throw new Error((response.error.value as any)?.data?.detail || 'Failed to revert change')
            }
            
            toast.add({
                title: 'Change reverted',
                description: 'Modification undone',
                color: 'blue',
                icon: 'i-heroicons-arrow-uturn-left'
            })
        } else if (item.change_type === 'removed' && item.from_version_id) {
            // Restore the removed instruction
            const response = await useMyFetch(`/builds/${selectedBuild.value.id}/contents/${item.instruction_id}`, {
                method: 'PUT',
                body: {
                    instruction_version_id: item.from_version_id
                }
            })
            
            if (response.error.value) {
                throw new Error((response.error.value as any)?.data?.detail || 'Failed to restore instruction')
            }
            
            toast.add({
                title: 'Instruction restored',
                description: 'Removal undone',
                color: 'green',
                icon: 'i-heroicons-arrow-uturn-left'
            })
        }
        
        // Refresh the diff
        await fetchDiff()
    } catch (e: any) {
        console.error('Remove change failed:', e)
        toast.add({
            title: 'Failed to remove change',
            description: e.message || 'An error occurred',
            color: 'red',
            icon: 'i-heroicons-x-circle'
        })
    }
}

const openEditInstruction = async (item: DiffInstructionItem) => {
    try {
        // Capture build ID at click time (before any async operations)
        editTargetBuildId.value = selectedBuild.value?.id || null
        
        const { data, error } = await useMyFetch<any>(`/instructions/${item.instruction_id}`)
        if (error.value) {
            throw new Error((error.value as any)?.data?.detail || 'Failed to load instruction')
        }
        editingInstruction.value = data.value
        showEditInstruction.value = true
    } catch (e: any) {
        console.error('Failed to load instruction:', e)
        editTargetBuildId.value = null  // Clear on error
        toast.add({
            title: 'Failed to load instruction',
            description: e.message || 'An error occurred',
            color: 'red',
            icon: 'i-heroicons-x-circle'
        })
    }
}

const closeEditInstruction = () => {
    showEditInstruction.value = false
    editingInstruction.value = null
    editTargetBuildId.value = null
}

const onInstructionSaved = async () => {
    closeEditInstruction()
    
    // Refresh the diff and instructions to show updated content
    await Promise.all([
        fetchDiff(),
        fetchInstructions()
    ])
    
    toast.add({
        title: 'Instruction updated',
        description: 'Build has been updated with the new version',
        color: 'green',
        icon: 'i-heroicons-check-circle'
    })
}

const pushToGit = async () => {
    if (!selectedBuild.value || !props.gitRepoId || pushingToGit.value) return
    
    pushingToGit.value = true
    try {
        const response = await useMyFetch<{
            build_id: string
            branch_name: string
            pushed: boolean
            pr_url?: string
            message?: string
            skipped_instructions?: string[]
        }>(`/git/${props.gitRepoId}/push`, {
            method: 'POST',
            body: {
                build_id: selectedBuild.value.id,
                create_pr: true  // Attempt to create PR if PAT is configured
            }
        })
        
        if (response.error.value) {
            throw new Error((response.error.value as any)?.data?.detail || 'Failed to push to Git')
        }
        
        const result = response.data.value
        
        if (result?.pushed) {
            // Update the selected build with git info
            if (selectedBuild.value) {
                selectedBuild.value.git_branch_name = result.branch_name
                selectedBuild.value.git_pr_url = result.pr_url
                selectedBuild.value.git_pushed_at = new Date().toISOString()
            }
            
            toast.add({
                title: 'Pushed to Git',
                description: result.pr_url 
                    ? `Created branch ${result.branch_name} and opened PR` 
                    : `Created branch ${result.branch_name}`,
                color: 'green',
                icon: 'i-heroicons-check-circle'
            })
        } else {
            toast.add({
                title: 'No changes to push',
                description: result?.message || 'The build has no changes to push',
                color: 'amber',
                icon: 'i-heroicons-information-circle'
            })
        }
        // Targeted instructions with no live agent/folder left apply to nobody
        // and were left out of the push; name them instead of failing it.
        const skipped = result?.skipped_instructions || []
        if (skipped.length) {
            toast.add({
                title: t('buildExplorer.pushSkippedTitle', { count: skipped.length }, skipped.length),
                description: t('buildExplorer.pushSkippedDescription', { names: skipped.join(', '), count: skipped.length }, skipped.length),
                color: 'amber',
                icon: 'i-heroicons-exclamation-triangle',
                timeout: 0
            })
        }
    } catch (e: any) {
        console.error('Push to Git failed:', e)
        toast.add({
            title: 'Push failed',
            description: e.message || 'Failed to push to Git',
            color: 'red',
            icon: 'i-heroicons-x-circle'
        })
    } finally {
        pushingToGit.value = false
    }
}

const handlePageChange = (page: number) => {
    currentPage.value = page
    // Note: The current /builds/{id}/contents endpoint doesn't support pagination
    // If pagination is needed, the API would need to be extended
}

const handleInstructionClick = (instruction: Instruction) => {
    emit('open-instruction', instruction.id)
}

const buildDisplayTitle = (build: any): string => {
    if (build?.title) return build.title
    if (build?.description) {
        // Use the first non-empty line of the description, stripped of markdown list markers/emphasis
        const firstLine = String(build.description)
            .split('\n')
            .map((l: string) => l.trim())
            .find((l: string) => l.length > 0)
        if (firstLine) {
            const cleaned = firstLine
                .replace(/^[-*+]\s+/, '')        // leading list marker
                .replace(/\*\*(.+?)\*\*/g, '$1') // bold
                .replace(/[*_`]/g, '')           // stray emphasis chars
                .trim()
            if (cleaned) return cleaned.length > 80 ? cleaned.slice(0, 77) + '…' : cleaned
        }
    }
    return `Build #${build?.build_number ?? ''}`
}

const _df = useFormatDate()
const formatDate = (dateStr: string) => {
    try {
        return _df.format(dateStr, {
            month: 'short',
            day: 'numeric'
        })
    } catch {
        return dateStr
    }
}

const formatDateTime = (dateStr: string) => {
    try {
        return _df.format(dateStr, {
            month: 'short',
            day: 'numeric',
            hour: 'numeric',
            minute: '2-digit'
        })
    } catch {
        return dateStr
    }
}

const copyBuildId = async () => {
    if (!selectedBuild.value?.id) return
    
    try {
        await copyText(selectedBuild.value.id)
        toast.add({ title: 'Build ID copied', color: 'green' })
    } catch (error) {
        toast.add({ title: 'Failed to copy', color: 'red' })
    }
}

const { relativeTime } = useRelativeTime()
// Keeps the em-dash placeholder this table uses for "never built".
const formatTimeAgo = (dateStr?: string) => relativeTime(dateStr) || '—'

const prettyStatus = (status?: string) => {
    if (!status) return '—'
    if (status === 'in_progress') return 'Running'
    if (status === 'success') return 'Passed'
    if (status === 'fail' || status === 'error') return 'Failed'
    return status.replace('_', ' ')
}

// Evals methods
const fetchTestSuites = async () => {
    loadingTestSuites.value = true
    try {
        // Use summary endpoint to get test counts
        const response = await useMyFetch<TestSuite[]>('/tests/suites/summary')
        if (response.data.value) {
            testSuites.value = response.data.value
            // Auto-select first suite if available
            if (testSuites.value.length > 0 && !selectedSuiteId.value) {
                selectedSuiteId.value = testSuites.value[0].id
                selectedSuiteCaseCount.value = testSuites.value[0].tests_count || 0
            }
        }
    } catch (e) {
        console.error('Failed to fetch test suites:', e)
    } finally {
        loadingTestSuites.value = false
    }
}

const fetchBuildTestRuns = async () => {
    if (!selectedBuild.value) return
    
    try {
        // Fetch test runs that were run against this build
        const response = await useMyFetch<TestRun[]>(`/tests/runs?limit=10`)
        if (response.data.value) {
            // Filter runs for this build
            buildTestRuns.value = response.data.value.filter(
                r => r.build_id === selectedBuild.value?.id
            )
            // Set active run if there's an in-progress one
            const inProgressRun = buildTestRuns.value.find(r => r.status === 'in_progress')
            if (inProgressRun) {
                activeTestRun.value = inProgressRun
                await fetchTestResults(inProgressRun.id)
                startPolling()
            } else if (buildTestRuns.value.length > 0) {
                // Show the most recent completed run
                activeTestRun.value = buildTestRuns.value[0]
                await fetchTestResults(buildTestRuns.value[0].id)
                // Update builds list with existing test results
                updateBuildTestResults()
            }
        }
    } catch (e) {
        console.error('Failed to fetch build test runs:', e)
    }
}

const fetchTestResults = async (runId: string) => {
    try {
        const response = await useMyFetch<TestResult[]>(`/tests/runs/${runId}/results`)
        if (response.data.value) {
            testResults.value = response.data.value
        }
    } catch (e) {
        console.error('Failed to fetch test results:', e)
    }
}

const runEval = async () => {
    if (!selectedBuild.value || !selectedSuiteId.value || runningEval.value) return
    
    runningEval.value = true
    try {
        const response = await useMyFetch<TestRun>('/tests/runs/batch', {
            method: 'POST',
            body: {
                suite_id: selectedSuiteId.value,
                build_id: selectedBuild.value.id,
                trigger_reason: 'manual'
            }
        })
        
        if (response.error.value) {
            throw new Error((response.error.value as any)?.data?.detail || 'Failed to start test run')
        }
        
        if (response.data.value) {
            activeTestRun.value = response.data.value
            buildTestRuns.value.unshift(response.data.value)
            await fetchTestResults(response.data.value.id)
            startPolling()
            
            toast.add({
                title: 'Eval started',
                description: `Running tests for Build #${selectedBuild.value.build_number}`,
                color: 'blue',
                icon: 'i-heroicons-play'
            })
        }
    } catch (e: any) {
        console.error('Failed to run eval:', e)
        toast.add({
            title: 'Failed to start eval',
            description: e.message || 'An error occurred',
            color: 'red',
            icon: 'i-heroicons-x-circle'
        })
    } finally {
        runningEval.value = false
    }
}

const pollTestRun = async () => {
    if (!activeTestRun.value) return
    
    try {
        const response = await useMyFetch<TestRun>(`/tests/runs/${activeTestRun.value.id}`)
        if (response.data.value) {
            activeTestRun.value = response.data.value
            await fetchTestResults(response.data.value.id)
            
            // Stop polling if run is complete
            if (response.data.value.status !== 'in_progress') {
                stopPolling()
                
                // Update build in the builds list with test results
                updateBuildTestResults()
            }
        }
    } catch (e) {
        console.error('Failed to poll test run:', e)
    }
}

const updateBuildTestResults = () => {
    if (!selectedBuild.value) return
    
    const summary = testResultsSummary.value
    const buildIndex = builds.value.findIndex(b => b.id === selectedBuild.value?.id)
    
    if (buildIndex !== -1) {
        // Update the build in the list with test results
        builds.value[buildIndex] = {
            ...builds.value[buildIndex],
            test_status: summary.failed > 0 ? 'failed' : (summary.passed > 0 ? 'passed' : 'pending'),
            test_passed: summary.passed,
            test_failed: summary.failed
        }
    }
    
    // Also update the selected build
    if (selectedBuild.value) {
        selectedBuild.value.test_status = summary.failed > 0 ? 'failed' : (summary.passed > 0 ? 'passed' : 'pending')
        selectedBuild.value.test_passed = summary.passed
        selectedBuild.value.test_failed = summary.failed
    }
}

const startPolling = () => {
    if (pollInterval.value) return
    pollInterval.value = setInterval(pollTestRun, 2000)
}

const stopPolling = () => {
    if (pollInterval.value) {
        clearInterval(pollInterval.value)
        pollInterval.value = null
    }
}

// Watch for modal opening
watch(() => props.modelValue, async (newValue) => {
    if (newValue) {
        // Fetch builds, test suites, and main build (for diff) in parallel
        const fetches: Promise<void>[] = [fetchBuilds()]
        
        // Fetch test suites only if user has manage_tests permission
        if (canManageTests.value) {
            fetches.push(fetchTestSuites())
        }
        
        // In suggestions mode, fetch main build separately for diff comparison
        if (props.suggestionsMode) {
            fetches.push(fetchMainBuild())
        }
        
        await Promise.all(fetches)
        
        // If a buildId was provided, select it
        if (props.buildId) {
            const build = builds.value.find(b => b.id === props.buildId)
            if (build) {
                await selectBuild(build)
            }
        } else if (builds.value.length) {
            // Select the first (most recent) build
            await selectBuild(builds.value[0])
        }
    } else {
        // Reset state on close
        stopPolling()
        selectedBuild.value = null
        mainBuild.value = null
        instructions.value = []
        diffData.value = null
        currentPage.value = 1
        activeTestRun.value = null
        buildTestRuns.value = []
        testResults.value = []
    }
})

// Watch for build selection change to fetch evals data
watch(selectedBuild, async (newBuild) => {
    if (newBuild) {
        stopPolling()
        activeTestRun.value = null
        buildTestRuns.value = []
        testResults.value = []
        await fetchBuildTestRuns()
    }
})

// Watch for suite selection change to update case count
watch(selectedSuiteId, (newSuiteId) => {
    if (newSuiteId) {
        const suite = testSuites.value.find(s => s.id === newSuiteId)
        selectedSuiteCaseCount.value = suite?.tests_count || 0
    } else {
        selectedSuiteCaseCount.value = 0
    }
})

// Cleanup on unmount
onUnmounted(() => {
    stopPolling()
})
</script>
