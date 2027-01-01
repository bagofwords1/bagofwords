<template>
    <div ref="rootRef" class="flex-shrink-0 bg-white dark:bg-gray-900" :class="props.flush ? 'p-0' : 'px-3 pt-2 pb-2 sm:px-4'">
        <!-- Allow all is on for this report: say so for as long as it is. -->
        <div
            v-if="allowAllActive"
            data-testid="allow-all-banner"
            class="mb-2 px-3 py-1.5 rounded-md border border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-700/60 dark:bg-amber-900/20 dark:text-amber-200 text-xs flex items-center gap-2"
            role="status"
        >
            <Icon name="heroicons-shield-exclamation" class="w-4 h-4 flex-shrink-0" />
            <span class="flex-1 min-w-0">{{ $t('prompt.permissionMode.allowAllBanner') }}</span>
            <button type="button" class="underline flex-shrink-0 hover:text-amber-900 dark:hover:text-amber-100" @click="selectPermissionMode('ask')">
                {{ $t('prompt.permissionMode.switchToAsk') }}
            </button>
        </div>
        <!-- Thinking indicator (visible while a completion is running).
             While running, Enter queues the typed prompt; steering happens
             from a queued chip's "send now" action. Report pages only: the
             landing page redirects to the new report as soon as it's created,
             so no run ever happens there — the send button's spinner is the
             only feedback needed. -->
        <Transition name="thinking-fade">
            <div
                v-if="((isThinking && (!hideWorkingIndicator || isAwaitingInput)) || hasBackgroundTasks) && props.report_id"
                class="mb-2 px-1 flex items-center gap-2 text-xs select-none"
                aria-live="polite"
                data-testid="status-row"
            >
                <template v-if="isThinking && isAwaitingInput">
                    <Icon name="heroicons:hand-raised" class="w-3.5 h-3.5 text-amber-500 flex-shrink-0" />
                    <span class="text-gray-600 dark:text-gray-300">{{ $t('prompt.awaitingConfirmation') }}</span>
                </template>
                <template v-else-if="isThinking && !hideWorkingIndicator">
                    <span class="h-3 w-3 rounded-full bg-ink" role="status" :aria-label="$t('prompt.thinking')" />
                </template>
                <!-- Background sub-agents: independent of the working label — the
                     parent can be idle while children run (docs/design/sub-agents.md A9). -->
                <BackgroundTasksIndicator
                    v-if="hasBackgroundTasks"
                    :waves="props.backgroundWaves as any[]"
                    :has-working-label="isThinking && (!hideWorkingIndicator || isAwaitingInput)"
                    @stopSubAgent="(id) => emit('stopSubAgent', id)"
                    @stopWave="(id) => emit('stopWave', id)"
                    @scrollToMessage="(id) => emit('scrollToMessage', id)"
                />
            </div>
        </Transition>

        <!-- Queued prompts (run after the current completion finishes) -->
        <div v-if="(props.queuedPrompts || []).length > 0" class="mb-2 px-1 flex flex-col gap-1" data-testid="queued-prompts">
            <div
                v-for="qp in props.queuedPrompts"
                :key="qp.id"
                class="flex items-center gap-2 text-xs border border-dashed border-gray-300 dark:border-gray-700 rounded-lg px-2.5 py-1.5 bg-gray-50 dark:bg-gray-800/40 text-gray-600 dark:text-gray-300"
                data-testid="queued-prompt-chip"
            >
                <Icon name="heroicons-queue-list" class="w-3.5 h-3.5 text-ink-muted flex-shrink-0" />
                <span v-text-dir class="truncate flex-1" :title="qp.prompt?.content">{{ qp.prompt?.content }}</span>
                <!-- Native title tooltips here: UTooltip's popper can overlap and
                     intercept clicks on these small targets. -->
                <button
                    v-if="latestInProgressCompletion"
                    class="flex items-center gap-1 px-1.5 py-0.5 rounded text-2xs text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800 transition-colors flex-shrink-0"
                    :title="$t('prompt.steerNow')"
                    data-testid="queued-steer-button"
                    @click="emit('steerQueuedPrompt', qp.id)"
                >
                    {{ $t('prompt.sendNow') }}
                </button>
                <button
                    class="text-ink-muted hover:text-gray-600 dark:hover:text-gray-300 flex-shrink-0"
                    :title="$t('prompt.removeFromQueue')"
                    data-testid="queued-remove-button"
                    @click="emit('removeQueuedPrompt', qp.id)"
                >
                    <Icon name="heroicons-x-mark" class="w-3.5 h-3.5" />
                </button>
            </div>
        </div>

        <!-- Query pills + Excel hint (above container) — hidden for now -->
        <div v-if="false && (props.queryList.length > 0 || props.scheduledPrompts.length > 0 || (isExcel && excelSelection && !excelSelectionDismissed))" class="mb-2 flex items-center justify-between">
            <div v-if="props.queryList.length > 0 || props.scheduledPrompts.length > 0" class="flex items-center gap-2">
                <!-- Query pill with hover dropdown -->
                <div
                    v-if="props.queryList.length > 0"
                    class="relative"
                    @mouseenter="showQueryDropdown = true"
                    @mouseleave="showQueryDropdown = false"
                >
                    <button
                        class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full border border-gray-200 dark:border-gray-800 bg-white dark:bg-gray-900 text-xs text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800/50 transition-colors"
                    >
                        <Icon name="heroicons-circle-stack" class="w-3.5 h-3.5 text-ink-muted" />
                        {{ props.queryList.length }} {{ props.queryList.length === 1 ? $t('prompt.query') : $t('prompt.queries') }}
                    </button>
                    <!-- Query dropdown on hover — pad-bridge eliminates the gap -->
                    <div
                        v-if="showQueryDropdown"
                        class="absolute start-0 bottom-full w-72 z-20"
                    >
                        <div class="bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800 rounded-lg shadow-lg py-1 mb-0">
                            <div
                                v-for="(q, i) in props.queryList"
                                :key="i"
                                class="px-3 py-2 hover:bg-gray-50 dark:hover:bg-gray-800/50 cursor-pointer"
                                @click="q.messageId && emit('scrollToMessage', q.messageId, q.stepId); showQueryDropdown = false"
                            >
                                <div class="text-xs text-gray-700 dark:text-gray-300 truncate">{{ q.label }}</div>
                                <div v-if="q.rowCount != null" class="text-2xs text-ink-muted mt-0.5">{{ q.rowCount.toLocaleString() }} {{ $t('prompt.rows') }}</div>
                            </div>
                        </div>
                        <!-- Invisible bridge to cover gap between dropdown and pill -->
                        <div class="h-1"></div>
                    </div>
                </div>
                <!-- Scheduled prompts pill with hover dropdown -->
                <div
                    v-if="props.scheduledPrompts.length > 0"
                    class="relative"
                    @mouseenter="showScheduledDropdown = true"
                    @mouseleave="showScheduledDropdown = false"
                >
                    <button
                        class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full border border-gray-200 dark:border-gray-800 bg-white dark:bg-gray-900 text-xs text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800/50 transition-colors"
                    >
                        <Icon name="heroicons-clock" class="w-3.5 h-3.5 text-ink-muted" />
                        {{ props.scheduledPrompts.length }} {{ $t('prompt.scheduled') }}
                    </button>
                    <div
                        v-if="showScheduledDropdown"
                        class="absolute start-0 bottom-full w-80 z-20"
                    >
                        <div class="bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800 rounded-lg shadow-lg py-1 mb-0">
                            <div
                                v-for="sp in props.scheduledPrompts"
                                :key="sp.id"
                                class="px-3 py-2 hover:bg-gray-50 dark:hover:bg-gray-800/50 cursor-pointer flex items-center gap-2"
                                @click.stop="emit('editScheduledPrompt', sp); showScheduledDropdown = false"
                            >
                                <div class="flex-shrink-0">
                                    <div
                                        class="w-2 h-2 rounded-full"
                                        :class="sp.is_active ? 'bg-green-400' : 'bg-gray-300'"
                                    />
                                </div>
                                <div class="flex-1 min-w-0">
                                    <div class="text-xs text-gray-700 dark:text-gray-300 truncate" :class="{ 'text-ink-muted': !sp.is_active }">{{ sp.prompt?.content || $t('prompt.untitled') }}</div>
                                    <div class="text-2xs text-ink-muted mt-0.5">{{ sp.run_once_at ? sharedCronLabel(sp.cron_schedule, sp.run_once_at) : getCronLabel(sp.cron_schedule) }}</div>
                                </div>
                            </div>
                        </div>
                        <div class="h-1"></div>
                    </div>
                </div>
                <!-- View dashboard pill (only if artifacts exist) -->
                <button
                    v-if="props.hasArtifacts"
                    class="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full border border-gray-200 dark:border-gray-800 bg-white dark:bg-gray-900 text-xs text-blue-600 hover:bg-blue-50 transition-colors"
                    @click="emit('viewDashboard')"
                >
                    {{ $t('prompt.viewDashboard') }}
                    <Icon name="heroicons-arrow-right" class="w-3.5 h-3.5 rtl-flip" />
                </button>
            </div>
            <div v-else></div>
            <button
                v-if="isExcel && excelSelection && !excelSelectionDismissed"
                class="text-ink-muted hover:text-gray-600 dark:hover:text-gray-400 text-2xs flex items-center gap-1 px-1.5 py-0.5 rounded hover:bg-gray-50 dark:hover:bg-gray-800/50 transition-colors"
                @click="addExcelSelectionToPrompt"
                :title="excelSelectionTooltip"
            >
                <span class="text-green-500">●</span>
                <span class="truncate max-w-[160px]">{{ excelSelectionLabel }}</span>
                <span class="text-ink-muted hover:text-ink-2 ms-0.5" @click.stop="excelSelectionDismissed = true">&times;</span>
            </button>
        </div>

        <!-- /compact and /clear receipt: pending → running → result -->
        <div
            v-if="compactStatus.phase !== 'idle'"
            data-testid="compact-status"
            :data-phase="compactStatus.phase"
            class="mb-2 flex items-center gap-2 rounded-lg border px-3 py-1.5 text-xs"
            :class="compactStatus.phase === 'error'
                ? 'border-red-200 dark:border-red-900/60 bg-red-50 dark:bg-red-950/30 text-red-700 dark:text-red-300'
                : 'border-gray-200 dark:border-gray-800 bg-gray-50 dark:bg-gray-900 text-gray-600 dark:text-gray-300'"
            role="status"
        >
            <Spinner v-if="compactStatus.phase === 'running'" class="w-3.5 h-3.5 text-ink-muted shrink-0" />
            <UIcon v-else-if="compactStatus.phase === 'pending'" name="i-heroicons-clock" class="w-3.5 h-3.5 shrink-0" />
            <UIcon v-else-if="compactStatus.phase === 'error' || compactStatus.degraded" name="i-heroicons-exclamation-triangle" class="w-3.5 h-3.5 shrink-0 text-amber-500" />
            <UIcon v-else :name="compactStatus.command === 'clear' ? 'i-heroicons-scissors' : 'i-heroicons-archive-box-arrow-down'" class="w-3.5 h-3.5 shrink-0" />
            <span class="flex-1 min-w-0 truncate">
                <template v-if="compactStatus.phase === 'pending'">{{ compactStatus.command === 'clear' ? $t('prompt.slash.clear.pending') : $t('prompt.slash.compact.pending') }}</template>
                <template v-else-if="compactStatus.phase === 'running'">{{ compactStatus.command === 'clear' ? $t('prompt.slash.clear.running') : $t('prompt.slash.compact.running') }}</template>
                <template v-else>{{ compactStatus.message }}<template v-if="compactStatus.degraded"> · {{ $t('prompt.slash.compact.degraded') }}</template></template>
            </span>
            <button
                v-if="compactStatus.phase !== 'running'"
                type="button"
                data-testid="compact-status-dismiss"
                class="shrink-0 text-ink-muted hover:text-gray-900 dark:hover:text-white"
                :aria-label="compactStatus.phase === 'pending' ? $t('prompt.slash.compact.cancel') : $t('prompt.slash.compact.dismiss')"
                :title="compactStatus.phase === 'pending' ? $t('prompt.slash.compact.cancel') : $t('prompt.slash.compact.dismiss')"
                @click="dismissCompactStatus"
            >
                <UIcon name="i-heroicons-x-mark" class="w-3.5 h-3.5" />
            </button>
        </div>

        <!-- Minimalist prompt container -->
        <div
            data-testid="composer-surface"
            class="border rounded-composer shadow-sm bg-white dark:bg-gray-900 transition-colors relative"
            :class="[isDraggingFiles ? 'border-blue-400 border-2 bg-blue-50/30' : mode === 'training' ? 'border-sky-300 focus-within:border-sky-400' : 'border-gray-200 dark:border-gray-800 focus-within:border-gray-300 dark:focus-within:border-gray-700', props.compact ? 'text-sm' : '']"
            @dragenter="handleDragEnter"
            @dragleave="handleDragLeave"
            @dragover="handleDragOver"
            @drop="handleDrop"
            @paste="handlePaste"
        >
            <!-- Drop overlay -->
            <div
                v-if="isDraggingFiles"
                class="absolute inset-0 bg-blue-50/80 rounded-composer flex items-center justify-center z-10 pointer-events-none"
            >
                <div class="flex flex-col items-center text-blue-600">
                    <Icon name="heroicons-cloud-arrow-up" class="w-8 h-8 mb-2" />
                    <span class="text-sm font-medium">{{ $t('prompt.dropFilesToUpload') }}</span>
                </div>
            </div>

            <!-- Slash command menu -->
            <div
                v-if="slashMenuOpen"
                data-testid="slash-menu"
                class="absolute bottom-full start-0 mb-2 w-72 rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 shadow-lg z-20 py-1 text-xs"
                role="listbox"
            >
                <div class="px-3 pt-1 pb-1.5 text-2xs uppercase tracking-wider text-ink-muted">{{ $t('prompt.slash.menuTitle') }}</div>
                <button
                    v-for="(cmd, i) in slashMatches"
                    :key="cmd.name"
                    type="button"
                    role="option"
                    :aria-selected="i === slashIndex"
                    :data-testid="`slash-command-${cmd.name}`"
                    class="w-full text-start px-3 py-1.5 flex items-start gap-2"
                    :class="i === slashIndex ? 'bg-gray-100 dark:bg-gray-800' : 'hover:bg-gray-50 dark:hover:bg-gray-800/60'"
                    @mousedown.prevent="applySlashCommand(cmd)"
                >
                    <UIcon :name="cmd.icon || 'i-heroicons-archive-box-arrow-down'" class="w-4 h-4 mt-0.5 text-gray-500 dark:text-gray-400 shrink-0" />
                    <span class="min-w-0">
                        <span class="font-mono text-gray-900 dark:text-white">/{{ cmd.name }}</span>
                        <span class="block text-gray-500 dark:text-gray-400">{{ $t(cmd.descriptionKey) }}</span>
                        <span class="block font-mono text-2xs text-ink-muted mt-0.5">{{ $t(cmd.usageKey) }}</span>
                    </span>
                </button>
            </div>

            <!-- Input area -->
            <div ref="composerInputAreaRef" :class="props.compact ? 'px-3 pt-2 pb-1' : 'px-4 pt-4 pb-5'" @keydown.capture="onComposerKeydown">
                <!-- Instructions -->
                <button
                class="hidden"
                    :class="props.compact
                        ? 'text-ink-muted hover:text-gray-600 dark:hover:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800/50 rounded py-0.5 text-sm flex items-center transition-colors mb-1.5'
                        : 'text-ink-muted hover:text-gray-600 dark:hover:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800/50 rounded-md py-0.5 text-sm flex items-center transition-colors mb-2'"
                    @click="openInstructions"
                >
                    <Icon name="heroicons-cube" :class="props.compact ? 'w-4 h-4 me-1.5' : 'w-4 h-4 me-1.5'" />
                    {{ $t('prompt.instructions') }}
                </button>
                <!-- A broadcast this conversation follows up on (/reports/new?broadcast=): above the text -->
                <div v-if="broadcastDelivery" :class="props.compact ? 'mb-2' : 'mb-3'" data-testid="broadcast-chip">
                    <BroadcastAttachment :delivery="broadcastDelivery" removable @remove="emit('clearBroadcast')" />
                </div>
                <div
                    v-if="isHydratingDataSources"
                    class="flex items-center justify-center py-6 space-x-2 text-xs text-gray-500 dark:text-gray-400"
                >
                    <Spinner class="w-4 h-4 text-ink-muted" />
                    <span>{{ $t('prompt.loadingReportContext') }}</span>
                </div>
                <MentionInput
                    v-else
                    v-model="text"
                    :folder-options="mentionFolders"
                    @update:mentions="handleMentionsUpdate"
                    @submit="submit"
                    :placeholder="placeholder"
                    :rows="props.rows || 1"
                    :compact="props.compact"
                    :selectedDataSourceIds="selectedDataSources.map(ds => ds.id)"
                />
            </div>

            <!-- Inline file chips -->
            <div v-if="uploadedFiles.length > 0" :class="[props.compact ? 'px-3' : 'px-4', 'pb-2 flex flex-wrap gap-2']">
                <!-- Image files - show thumbnail preview -->
                <div
                    v-for="file in visibleInlineFiles.filter(f => isImageFile(f))"
                    :key="file.id"
                    class="relative group"
                >
                    <div
                        class="w-12 h-12 rounded-lg overflow-hidden border border-gray-200 dark:border-gray-800 bg-gray-100 dark:bg-gray-800"
                        :class="{ 'cursor-pointer hover:opacity-80': file.status === 'uploaded' }"
                        @click="file.status === 'uploaded' && openImagePreview(file)"
                    >
                        <!-- Show local preview while uploading, authenticated image when uploaded -->
                        <img
                            v-if="file.status === 'processing' && file.file"
                            :src="getLocalImageUrl(file)"
                            class="w-full h-full object-cover opacity-50"
                        />
                        <AuthenticatedImage
                            v-else-if="file.status === 'uploaded' && file.id"
                            :file-id="file.id"
                            :alt="file.filename"
                            img-class="w-full h-full object-cover"
                        />
                        <div v-else class="w-full h-full flex items-center justify-center">
                            <Icon name="heroicons-photo" class="w-5 h-5 text-ink-muted" />
                        </div>
                        <!-- Processing overlay -->
                        <div v-if="file.status === 'processing'" class="absolute inset-0 flex items-center justify-center bg-white/60">
                            <Spinner class="w-4 h-4 text-blue-500" />
                        </div>
                        <!-- Error overlay -->
                        <div v-if="file.status === 'error'" class="absolute inset-0 flex items-center justify-center bg-red-50/80">
                            <Icon name="heroicons-exclamation-circle" class="w-5 h-5 text-red-500" />
                        </div>
                    </div>
                    <!-- Remove button -->
                    <button
                        @click="removeInlineFile(file)"
                        class="absolute -top-1.5 -end-1.5 w-5 h-5 rounded-full bg-gray-700 dark:bg-gray-600 text-white flex items-center justify-center opacity-0 group-hover:opacity-100 transition-opacity hover:bg-gray-900 dark:hover:bg-gray-500"
                        :disabled="file.status === 'processing'"
                    >
                        <Icon name="heroicons-x-mark" class="w-3 h-3" />
                    </button>
                </div>

                <!-- Non-image files - show chip style -->
                <div
                    v-for="file in visibleInlineFiles.filter(f => !isImageFile(f))"
                    :key="file.id"
                    class="inline-flex items-center gap-1.5 px-2 py-1 bg-gray-100 dark:bg-gray-800 rounded-lg text-xs text-gray-700 dark:text-gray-300 group"
                >
                    <Spinner v-if="file.status === 'processing'" class="w-3 h-3 text-blue-500 flex-shrink-0" />
                    <Icon v-else-if="file.status === 'error'" name="heroicons-exclamation-circle" class="w-3.5 h-3.5 text-red-500 flex-shrink-0" />
                    <Icon v-else name="heroicons-document" class="w-3.5 h-3.5 text-gray-500 dark:text-gray-400 flex-shrink-0" />
                    <span class="truncate max-w-[110px]">{{ file.filename }}</span>
                    <button
                        @click="removeInlineFile(file)"
                        class="ms-0.5 p-0.5 rounded hover:bg-gray-200 dark:hover:bg-gray-700 text-ink-muted hover:text-gray-600 dark:hover:text-gray-300 opacity-0 group-hover:opacity-100 transition-opacity"
                        :disabled="file.status === 'processing'"
                    >
                        <Icon name="heroicons-x-mark" class="w-3 h-3" />
                    </button>
                </div>

                <!-- Overflow: remaining files are managed via the files modal -->
                <button
                    v-if="hiddenInlineFileCount > 0"
                    @click="openFilesModal"
                    class="inline-flex items-center px-2 py-1 bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700 rounded-lg text-xs text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-200 transition-colors"
                >
                    {{ $t('prompt.moreFiles', { count: hiddenInlineFileCount }) }}
                </button>
            </div>

            <!-- Bottom controls -->
            <div
                :class="[props.compact ? 'px-3 pb-2 pt-1' : 'px-4 pb-3', 'flex items-center justify-between', { 'opacity-50 pointer-events-none': isHydratingDataSources }]"
            >
                <div class="flex items-center space-x-1 relative">
                    <!-- Data source selector -->
                    <DataSourceSelector
                        ref="dataSourceSelectorRef"
                        v-model:selectedDataSources="selectedDataSources"
                        @update:availableDataSources="onAvailableDataSources"
                        @update:autoMode="(val: boolean) => emit('update:autoMode', val)"
                        :allow-folder-scope="allowFolderScope"
                        v-model:folder-ids="folderScope"
                        @update:available-folders="mentionFolders = $event; emit('update:availableFolders', $event)"
                        :reportId="report_id"
                        :persistSelection="persistSelection"
                        :project-name="currentProject?.name || ''"
                        :project-default-ids="projectDefaultAgents.map((d: any) => d.id)"
                    />

                    <!-- Connectors: the user's own accounts/tools (mail, Teams,
                         Drive, MCP apps). Not agents — never pinned or picked
                         by Auto; used whenever the user is connected. -->
                    <!-- ...and the conversation's harness, in the same menu:
                         pick a harness, switch connectors on or off. -->
                    <PromptSetupMenu
                        v-if="!foldRare"
                        v-model="selectedHarness"
                        :data-source-ids="harnessAgentIds"
                        :training="mode === 'training'"
                        @pick="persistHarness"
                    />

                    <!-- Mode selector. Chat is the only mode left once training
                         is unavailable, so the picker would be a one-item menu. -->
                    <UPopover v-if="canUseTrainingMode && !foldRare" :key="'mode-' + (props.popoverOffset || 0)" :popper="popperLegacy">
                        <UTooltip :text="isCompactPrompt ? modeLabel : ''" :popper="{ strategy: 'fixed', placement: 'bottom-start' }">
                            <button
                                class="rounded-md px-2 py-1 text-xs flex items-center"
                                :class="mode === 'training' ? 'text-sky-600 dark:text-sky-300 bg-sky-50 dark:bg-sky-950 hover:bg-sky-100 dark:hover:bg-sky-900/50 border border-sky-200 dark:border-sky-800' : 'text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white hover:bg-gray-50 dark:hover:bg-gray-800/50'"
                            >
                                <Icon :name="modeIcon" class="w-4 h-4" />
                                <span v-if="!isCompactPrompt" class="ms-1">{{ modeLabel }}</span>
                            </button>
                        </UTooltip>
                        <template #panel="{ close }">
                            <div class="p-2 text-xs">
                                <div class="px-2 py-1 rounded hover:bg-gray-100 dark:hover:bg-gray-800/70 cursor-pointer flex items-center justify-between w-[180px]" @click="() => { selectMode('chat'); close(); }">
                                    <div class="flex items-center">
                                        <Icon name="heroicons-chat-bubble-left-right" class="w-4 h-4 me-2" />
                                        {{ $t('prompt.chat') }}
                                    </div>
                                    <Icon v-if="mode === 'chat'" name="heroicons-check" class="w-4 h-4 text-blue-500" />
                                </div>
                                <div class="px-2 py-1 rounded hover:bg-gray-100 dark:hover:bg-gray-800/70 cursor-pointer flex items-center justify-between" @click="() => { selectMode('training'); close(); }">
                                    <div class="flex items-center">
                                        <Icon name="heroicons-academic-cap" class="w-4 h-4 me-2" />
                                        {{ $t('prompt.training') }}
                                    </div>
                                    <Icon v-if="mode === 'training'" name="heroicons-check" class="w-4 h-4 text-blue-500" />
                                </div>
                            </div>
                        </template>
                    </UPopover>

                    <!-- Toolbar tiers by the box's own width (see toolbarWidth):
                         medium (< 700px, e.g. chat beside the right pane) folds the
                         rarely used controls (connectors, project, mode, schedule,
                         context) into "+"; narrow (< 520px) also folds permissions,
                         and on phones files too (foldFiles), leaving agent, model,
                         mic and send.
                         A bottom sheet on phones, a dropup otherwise.
                         v-show, not v-if: modals the rows open (connector sign-in,
                         browse) live inside them and must outlive the menu. -->
                    <template v-if="foldRare">
                        <!-- v-show: the menu must stay mounted to report its connectors. -->
                        <button
                            v-show="moreHasItems"
                            ref="moreButtonRef"
                            type="button"
                            data-testid="composer-more-button"
                            class="relative w-7 h-7 rounded-full flex items-center justify-center text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white hover:bg-gray-100 dark:hover:bg-gray-800 transition-colors"
                            :class="{ 'bg-gray-100 dark:bg-gray-800 text-gray-900 dark:text-white': moreOpen }"
                            :aria-label="$t('prompt.more.button')"
                            :aria-expanded="moreOpen"
                            aria-haspopup="menu"
                            @click="toggleMore"
                        >
                            <Icon name="heroicons-plus" class="w-4 h-4 transition-transform" :class="{ 'rotate-45': moreOpen }" />
                            <span v-if="permissionNeedsAttention" class="absolute top-0.5 end-0.5 w-1.5 h-1.5 rounded-full bg-red-500" />
                        </button>
                        <Teleport to="body" :disabled="!isMobile">
                            <div v-show="moreOpen" :class="isMobile ? 'fixed inset-0 z-[95]' : ''">
                                <div v-if="isMobile" class="absolute inset-0 bg-black/30" @click="closeMore" />
                                <div
                                    ref="morePanelRef"
                                    data-testid="composer-more-menu"
                                    role="menu"
                                    class="bg-white dark:bg-gray-900"
                                    :class="[isMobile
                                        ? 'absolute inset-x-0 bottom-0 max-h-[75vh] rounded-t-2xl shadow-2xl px-2 pt-2 pb-[max(0.75rem,env(safe-area-inset-bottom))]'
                                        : 'absolute bottom-full start-0 mb-2 w-72 rounded-xl border border-gray-200 dark:border-gray-700 shadow-lg p-1 z-30',
                                        moreSide === 'inline' ? 'overflow-y-auto' : '',
                                        moreSide === 'inline' && !isMobile ? 'max-h-[60vh]' : '']"
                                    @mouseleave="cancelHoverSection"
                                >
                                    <div v-if="isMobile" class="mx-auto mb-2 h-1 w-9 rounded-full bg-gray-200 dark:bg-gray-700" />

                                    <!-- Files -->
                                    <button v-if="foldFiles" type="button" data-testid="more-attach" @mouseenter="hoverSection(null)" class="w-full flex items-center gap-3 px-3 py-2.5 sm:py-2 rounded-lg text-sm sm:text-xs text-gray-700 dark:text-gray-200 hover:bg-gray-50 dark:hover:bg-gray-800/70" @click="closeMore(); fileUploadRef?.openPicker?.()">
                                        <UIcon name="i-heroicons-paper-clip" class="w-4 h-4 text-gray-500 dark:text-gray-400" />
                                        <span class="flex-1 text-start">{{ $t('prompt.more.attach') }}</span>
                                        <span v-if="uploadedFiles.length" class="text-ink-muted tabular-nums">{{ uploadedFiles.length }}</span>
                                    </button>

                                    <!-- Rows with a list open it beside the menu on hover
                                         (moreSide), in place on a phone. -->
                                    <!-- Connectors -->
                                    <div data-submenu-anchor @mouseenter="hoverSection('connectors')">
                                        <ConnectorsMenu
                                            inline
                                            :side="moreSide"
                                            @update:count="(n: number) => connectorCount = n"
                                            :expanded="moreSection === 'connectors'"
                                            @update:expanded="(v: boolean) => toggleMoreSection('connectors', v)"
                                            @done="closeMore"
                                        />
                                    </div>

                                    <!-- Harness: the toolbar's setup menu is folded
                                         away at this width, so its pick lives here. -->
                                    <div data-submenu-anchor @mouseenter="hoverSection('harness')">
                                        <PromptSetupMenu
                                            inline
                                            :side="moreSide"
                                            v-model="selectedHarness"
                                            :data-source-ids="harnessAgentIds"
                                            :training="mode === 'training'"
                                            :expanded="moreSection === 'harness'"
                                            @update:expanded="(v: boolean) => toggleMoreSection('harness', v)"
                                            @update:visible="(v: boolean) => harnessRowVisible = v"
                                            @pick="persistHarness"
                                            @done="closeMore"
                                        />
                                    </div>

                                    <!-- Project -->
                                    <div v-if="props.report_id || props.projectSelectable" data-submenu-anchor @mouseenter="hoverSection('project')">
                                        <button type="button" data-testid="project-chip" class="w-full flex items-center gap-3 px-3 py-2.5 sm:py-2 rounded-lg text-sm sm:text-xs text-gray-700 dark:text-gray-200 hover:bg-gray-50 dark:hover:bg-gray-800/70" :aria-expanded="moreSection === 'project'" @click="toggleMoreSection('project')">
                                            <Icon name="heroicons-folder" class="w-4 h-4 text-gray-500 dark:text-gray-400" :style="currentProject?.color ? { color: currentProject.color } : undefined" />
                                            <span class="flex-1 text-start">{{ $t('prompt.more.project') }}</span>
                                            <span class="text-ink-muted truncate max-w-[45%]">{{ currentProject ? currentProject.name : $t('prompt.more.none') }}</span>
                                            <ComposerSubmenuChevron :side="moreSide" :expanded="moreSection === 'project'" />
                                        </button>
                                        <ComposerSubmenu v-if="moreSection === 'project'" :side="moreSide" data-testid="project-picker">
                                            <button
                                                v-for="proj in availableProjects"
                                                :key="proj.id"
                                                type="button"
                                                class="w-full flex items-center gap-2 px-2 py-2 sm:py-1.5 rounded hover:bg-gray-100 dark:hover:bg-gray-800/70 text-gray-700 dark:text-gray-200 disabled:opacity-60"
                                                :disabled="isMovingProject"
                                                @click="pickProject(proj, closeMore)"
                                            >
                                                <Icon name="heroicons-folder" class="w-3.5 h-3.5 shrink-0" :style="proj.color ? { color: proj.color } : undefined" />
                                                <span class="flex-1 truncate text-start">{{ proj.name }}</span>
                                                <Icon v-if="currentProject?.id === proj.id" name="heroicons-check" class="w-3.5 h-3.5 text-blue-500 shrink-0" />
                                            </button>
                                            <div v-if="!availableProjects.length" class="px-2 py-1.5 text-ink-muted">{{ $t('projects.moveNoProjects') }}</div>
                                            <button v-if="currentProject" type="button" class="w-full flex items-center gap-2 px-2 py-2 sm:py-1.5 rounded hover:bg-gray-100 dark:hover:bg-gray-800/70 text-gray-700 dark:text-gray-200 disabled:opacity-60" :disabled="isMovingProject" @click="pickProject(null, closeMore)">
                                                <Icon name="heroicons-folder-minus" class="w-3.5 h-3.5 shrink-0 text-ink-muted" />
                                                <span class="flex-1 truncate text-start">{{ $t('projects.removeFromProject') }}</span>
                                            </button>
                                        </ComposerSubmenu>
                                    </div>

                                    <!-- Chat / Training -->
                                    <div v-if="canUseTrainingMode" data-submenu-anchor @mouseenter="hoverSection('mode')">
                                        <button type="button" class="w-full flex items-center gap-3 px-3 py-2.5 sm:py-2 rounded-lg text-sm sm:text-xs text-gray-700 dark:text-gray-200 hover:bg-gray-50 dark:hover:bg-gray-800/70" :aria-expanded="moreSection === 'mode'" @click="toggleMoreSection('mode')">
                                            <Icon :name="modeIcon" class="w-4 h-4" :class="mode === 'training' ? 'text-sky-600 dark:text-sky-300' : 'text-gray-500 dark:text-gray-400'" />
                                            <span class="flex-1 text-start">{{ $t('prompt.more.mode') }}</span>
                                            <span class="text-ink-muted">{{ modeLabel }}</span>
                                            <ComposerSubmenuChevron :side="moreSide" :expanded="moreSection === 'mode'" />
                                        </button>
                                        <ComposerSubmenu v-if="moreSection === 'mode'" :side="moreSide" data-testid="mode-picker">
                                            <button v-for="m in modeOptions" :key="m" type="button" class="w-full flex items-center gap-2 px-2 py-2 sm:py-1.5 rounded hover:bg-gray-100 dark:hover:bg-gray-800/70 text-gray-700 dark:text-gray-200 disabled:opacity-60" @click="selectMode(m); closeMore()">
                                                <Icon :name="m === 'chat' ? 'heroicons-chat-bubble-left-right' : 'heroicons-academic-cap'" class="w-3.5 h-3.5 shrink-0" />
                                                <span class="flex-1 text-start">{{ m === 'chat' ? $t('prompt.chat') : $t('prompt.training') }}</span>
                                                <Icon v-if="mode === m" name="heroicons-check" class="w-3.5 h-3.5 text-blue-500 shrink-0" />
                                            </button>
                                        </ComposerSubmenu>
                                    </div>

                                    <!-- Tool permissions -->
                                    <div v-if="foldAll && props.persistSelection && showPermissionChip" data-submenu-anchor @mouseenter="hoverSection('permission')">
                                        <PermissionModePicker
                                            inline
                                            :side="moreSide"
                                            :expanded="moreSection === 'permission'"
                                            :model-value="permissionMode"
                                            :org-default="orgPermissionDefault"
                                            :allow-all-enabled="allowAllEnabled"
                                            :agent-cap="agentPermissionCap"
                                            :unknown="permissionSettingsFailed"
                                            :stored-unknown="storedPermissionModeUnknown"
                                            @update:expanded="(v: boolean) => toggleMoreSection('permission', v)"
                                            @update:model-value="(v: any) => { selectPermissionMode(v); closeMore() }"
                                            @retry="retryPermissionMode"
                                        />
                                    </div>

                                    <!-- Schedule -->
                                    <button v-if="!props.hideScheduleButton" type="button" data-testid="more-schedule" @mouseenter="hoverSection(null)" class="w-full flex items-center gap-3 px-3 py-2.5 sm:py-2 rounded-lg text-sm sm:text-xs text-gray-700 dark:text-gray-200 hover:bg-gray-50 dark:hover:bg-gray-800/70" @click="closeMore(); openScheduleModal()">
                                        <Icon name="heroicons-clock" class="w-4 h-4 text-gray-500 dark:text-gray-400" />
                                        <span class="flex-1 text-start">{{ $t('prompt.schedulePrompt') }}</span>
                                    </button>

                                    <!-- Context usage (its hover popover is unreachable by touch) -->
                                    <div v-if="props.showContextIndicator" data-submenu-anchor @mouseenter="hoverSection('context')">
                                        <button type="button" data-testid="more-context" class="w-full flex items-center gap-3 px-3 py-2.5 sm:py-2 rounded-lg text-sm sm:text-xs text-gray-700 dark:text-gray-200 hover:bg-gray-50 dark:hover:bg-gray-800/70" :aria-expanded="moreSection === 'context'" @click="toggleMoreSection('context')">
                                            <UIcon :name="contextIndicatorIcon" class="w-4 h-4 text-gray-500 dark:text-gray-400" />
                                            <span class="flex-1 text-start">{{ $t('prompt.context') }}</span>
                                            <span class="text-ink-muted font-mono text-2xs">{{ contextUsageValue }}</span>
                                            <ComposerSubmenuChevron :side="moreSide" :expanded="moreSection === 'context'" />
                                        </button>
                                        <ComposerSubmenu v-if="moreSection === 'context'" :side="moreSide" inline-class="ps-10 pe-3 pb-2 text-xs" flyout-class="p-3">
                                            <div class="h-1 rounded-full bg-gray-100 dark:bg-gray-800 overflow-hidden">
                                                <div class="h-full rounded-full bg-gray-400 dark:bg-gray-500" :style="{ width: contextUsageBarWidth }" />
                                            </div>
                                            <button
                                                type="button"
                                                data-testid="compact-button"
                                                class="mt-2 inline-flex items-center gap-1 rounded border border-gray-200 dark:border-gray-700 px-2 py-1 text-2xs text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800 disabled:opacity-40 disabled:cursor-not-allowed"
                                                :disabled="isCompacting || !compactionState?.can_compact"
                                                @click="compactContext({}); closeMore()"
                                            >
                                                <UIcon name="i-heroicons-archive-box-arrow-down" class="w-3 h-3" />
                                                {{ $t('prompt.compact') }}
                                            </button>
                                        </ComposerSubmenu>
                                    </div>
                                </div>
                            </div>
                        </Teleport>
                    </template>
                </div>

                <div class="flex items-center space-x-0.5">
                    <div v-if="props.showContextIndicator && !foldRare" class="flex items-center">
                        <UPopover
                            v-model:open="isUsagePopoverOpen"
                            mode="hover"
                            :popper="{ placement: 'top-end', strategy: 'fixed', modifiers: [{ name: 'preventOverflow', options: { boundary: 'viewport' } }] }"
                            :ui="{ width: 'w-auto', container: 'z-[90]' }"
                        >
                            <div
                                class="text-ink-muted hover:text-gray-900 dark:hover:text-white rounded-md w-7 h-7 flex items-center justify-center transition-colors me-0.5"
                            >
                                <span class="sr-only">{{ usageIndicatorTooltip }}</span>
                                <Spinner v-if="isLoadingContextEstimate" class="w-4 h-4 text-ink-muted" />
                                <UIcon
                                    v-else
                                    :name="contextIndicatorIcon"
                                    class="w-4 h-4"
                                />
                            </div>
                            <template #panel>
                                <div class="w-72 p-3 text-xs text-gray-700 dark:text-gray-300">
                                    <div class="flex items-center justify-between mb-2">
                                        <div class="font-medium text-gray-900 dark:text-white">{{ $t('prompt.usageThisMonth') }}</div>
                                        <Spinner v-if="isRefreshingQuota" class="w-3.5 h-3.5 text-ink-muted" />
                                    </div>

                                    <div class="space-y-2">
                                        <div>
                                            <div class="flex items-center justify-between gap-3">
                                                <span class="text-gray-500 dark:text-gray-400">{{ $t('prompt.context') }}</span>
                                                <span class="font-mono text-2xs text-gray-900 dark:text-white">{{ contextUsageValue }}</span>
                                            </div>
                                            <div class="mt-1 h-1 rounded-full bg-gray-100 dark:bg-gray-800 overflow-hidden">
                                                <div
                                                    class="h-full rounded-full bg-gray-400 dark:bg-gray-500"
                                                    :style="{ width: contextUsageBarWidth }"
                                                />
                                            </div>
                                            <div class="mt-1.5 flex items-center justify-between gap-3">
                                                <span
                                                    v-if="compactionState && compactionState.tokens_compacted_total > 0"
                                                    class="text-gray-500 dark:text-gray-400"
                                                    data-testid="compacted-total"
                                                >
                                                    {{ $t('prompt.compacted') }} · <span class="font-mono text-2xs text-gray-900 dark:text-white">{{ formatTokenCountShort(compactionState.tokens_compacted_total) }}</span>
                                                </span>
                                                <span v-else />
                                                <button
                                                    type="button"
                                                    data-testid="compact-button"
                                                    class="inline-flex items-center gap-1 rounded border border-gray-200 dark:border-gray-700 px-1.5 py-0.5 text-2xs text-gray-600 dark:text-gray-300 hover:bg-gray-50 dark:hover:bg-gray-800 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
                                                    :disabled="isCompacting || !compactionState?.can_compact"
                                                    :title="compactionState?.can_compact ? $t('prompt.compactTooltip') : $t('prompt.compactNothing')"
                                                    @click="compactContext({})"
                                                >
                                                    <Spinner v-if="isCompacting" class="w-3 h-3 text-ink-muted" />
                                                    <UIcon v-else name="i-heroicons-archive-box-arrow-down" class="w-3 h-3" />
                                                    {{ isCompacting ? $t('prompt.compacting') : $t('prompt.compact') }}
                                                </button>
                                            </div>
                                        </div>

                                        <template v-if="quotaEnabled && usageQuota">
                                            <div>
                                                <div class="flex items-center justify-between gap-3">
                                                    <span class="text-gray-500 dark:text-gray-400">{{ $t('prompt.tokens') }}</span>
                                                    <span class="font-mono text-2xs text-gray-900 dark:text-white">{{ formatQuotaMetric(usageQuota.tokens) }}</span>
                                                </div>
                                                <div class="mt-1 h-1 rounded-full bg-gray-100 dark:bg-gray-800 overflow-hidden">
                                                    <div
                                                        class="h-full rounded-full"
                                                        :class="quotaMetricBarClass(usageQuota.tokens)"
                                                        :style="{ width: quotaMetricBarWidth(usageQuota.tokens) }"
                                                    />
                                                </div>
                                            </div>

                                            <div class="grid grid-cols-2 gap-2">
                                                <div>
                                                    <div class="text-gray-500 dark:text-gray-400">{{ $t('prompt.queries') }}</div>
                                                    <div class="mt-0.5 font-mono text-2xs text-gray-900 dark:text-white">{{ formatQuotaMetric(usageQuota.queries) }}</div>
                                                </div>
                                                <div>
                                                    <div class="text-gray-500 dark:text-gray-400">{{ $t('prompt.data') }}</div>
                                                    <div class="mt-0.5 font-mono text-2xs text-gray-900 dark:text-white">{{ formatQuotaMetric(usageQuota.data_bytes, 'bytes') }}</div>
                                                </div>
                                            </div>

                                            <div v-if="quotaConnections.length" class="pt-2 border-t border-gray-100 dark:border-gray-800 space-y-1.5">
                                                <div class="text-2xs font-medium text-gray-500 dark:text-gray-400">{{ $t('prompt.connections') }}</div>
                                                <div
                                                    v-for="connection in quotaConnections"
                                                    :key="connection.id"
                                                    class="space-y-0.5"
                                                >
                                                    <span class="truncate text-gray-600 dark:text-gray-400">{{ connection.name }}</span>
                                                    <div class="grid grid-cols-2 gap-2">
                                                        <div>
                                                            <div class="text-gray-500 dark:text-gray-400">{{ $t('prompt.queries') }}</div>
                                                            <div class="font-mono text-2xs text-gray-900 dark:text-white">{{ formatQuotaMetric(connection.queries) }}</div>
                                                        </div>
                                                        <div>
                                                            <div class="text-gray-500 dark:text-gray-400">{{ $t('prompt.data') }}</div>
                                                            <div class="font-mono text-2xs text-gray-900 dark:text-white">{{ formatQuotaMetric(connection.data_bytes, 'bytes') }}</div>
                                                        </div>
                                                    </div>
                                                </div>
                                                <div v-if="hiddenQuotaConnectionCount > 0" class="text-2xs text-ink-muted">
                                                    {{ $t('prompt.moreConnections', { count: hiddenQuotaConnectionCount }) }}
                                                </div>
                                            </div>
                                        </template>
                                    </div>
                                </div>
                            </template>
                        </UPopover>
                    </div>

                    <!-- Project chip: shows where this report lives; click to move it.
                         In standalone mode (no report — e.g. a trigger being
                         configured) it picks a project for whatever the caller
                         is about to create, read back via getProject(). -->
                    <UPopover v-if="(props.report_id || props.projectSelectable) && !foldRare" :key="'project-' + (props.popoverOffset || 0)" :popper="popperLegacy">
                        <UTooltip :text="currentProject ? currentProject.name : $t('projects.moveToProject')" :popper="{ strategy: 'fixed', placement: 'top' }">
                            <button
                                type="button"
                                data-testid="project-chip"
                                class="inline-flex items-center gap-1 max-w-[140px] rounded-md px-2 py-1 text-xs text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white hover:bg-gray-50 dark:hover:bg-gray-800/50"
                            >
                                <Icon name="heroicons-folder" class="w-3.5 h-3.5 shrink-0" :style="currentProject?.color ? { color: currentProject.color } : undefined" />
                                <span v-if="currentProject && !isCompactPrompt" class="truncate">{{ currentProject.name }}</span>
                            </button>
                        </UTooltip>
                        <template #panel="{ close }">
                            <div class="p-1.5 text-xs w-[200px]" data-testid="project-picker">
                                <button
                                    v-for="proj in availableProjects"
                                    :key="proj.id"
                                    type="button"
                                    class="flex items-center gap-2 w-full px-2 py-1.5 rounded hover:bg-gray-100 dark:hover:bg-gray-800/70 text-gray-700 dark:text-gray-200 disabled:opacity-60"
                                    :disabled="isMovingProject"
                                    @click="pickProject(proj, close)"
                                >
                                    <Icon name="heroicons-folder" class="w-3.5 h-3.5 shrink-0" :style="proj.color ? { color: proj.color } : undefined" />
                                    <span class="flex-1 truncate text-start">{{ proj.name }}</span>
                                    <Icon v-if="currentProject?.id === proj.id" name="heroicons-check" class="w-3.5 h-3.5 text-blue-500 shrink-0" />
                                </button>
                                <div v-if="!availableProjects.length" class="px-2 py-1.5 text-ink-muted">
                                    {{ $t('projects.moveNoProjects') }}
                                </div>
                                <template v-if="currentProject">
                                    <div class="my-1 border-t border-gray-100 dark:border-gray-800"></div>
                                    <button
                                        type="button"
                                        class="flex items-center gap-2 w-full px-2 py-1.5 rounded hover:bg-gray-100 dark:hover:bg-gray-800/70 text-gray-700 dark:text-gray-200 disabled:opacity-60"
                                        :disabled="isMovingProject"
                                        @click="pickProject(null, close)"
                                    >
                                        <Icon name="heroicons-folder-minus" class="w-3.5 h-3.5 shrink-0 text-ink-muted" />
                                        <span class="flex-1 truncate text-start">{{ $t('projects.removeFromProject') }}</span>
                                    </button>
                                    <NuxtLink
                                        :to="`/projects/${currentProject.id}`"
                                        class="flex items-center gap-2 w-full px-2 py-1.5 rounded hover:bg-gray-100 dark:hover:bg-gray-800/70 text-gray-700 dark:text-gray-200"
                                        @click="close()"
                                    >
                                        <Icon name="heroicons-arrow-top-right-on-square" class="w-3.5 h-3.5 shrink-0 text-ink-muted" />
                                        <span class="flex-1 truncate text-start">{{ $t('projects.openProject') }}</span>
                                    </NuxtLink>
                                </template>
                            </div>
                        </template>
                    </UPopover>

                    <!-- File attach (open files modal) -->
                    <!-- Kept mounted when compact: drag/drop, paste and the
                         "more" menu's Files row all go through it. -->
                    <FileUploadComponent v-show="!foldFiles" ref="fileUploadRef" :report_id="report_id" :project="currentProject" @update:uploadedFiles="onFilesUploaded" />

                    <!-- Schedule a prompt -->
                    <UTooltip v-if="!props.hideScheduleButton && !foldRare" :text="$t('prompt.schedulePrompt')" :popper="{ strategy: 'fixed', placement: 'top' }">
                        <button
                            class="text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white hover:bg-gray-50 dark:hover:bg-gray-800/50 rounded-md px-2 py-1 text-xs flex items-center"
                            @click="openScheduleModal"
                        >
                            <Icon name="heroicons-clock" class="w-4 h-4" />
                        </button>
                    </UTooltip>

                    <!-- Permission mode for tool calls (Ask / Auto / Allow all).
                         Hidden where the box edits something else (a scheduled
                         task), whose runs nobody watches anyway, and when the
                         session has no tool that can change anything: with
                         only read-only tools there is nothing for it to decide. -->
                    <PermissionModePicker
                        v-if="props.persistSelection && showPermissionChip && !foldAll"
                        :key="'perm-' + (props.popoverOffset || 0)"
                        :model-value="permissionMode"
                        :org-default="orgPermissionDefault"
                        :allow-all-enabled="allowAllEnabled"
                        :agent-cap="agentPermissionCap"
                        :unknown="permissionSettingsFailed"
                        :stored-unknown="storedPermissionModeUnknown"
                        :compact="isCompactPrompt"
                        @update:model-value="selectPermissionMode"
                        @retry="retryPermissionMode"
                    />

                    <!-- Model selector: search, provider groups, effort -->
                    <UPopover :key="'model-' + (props.popoverOffset || 0)" :popper="popperLegacy">
                        <UTooltip :text="selectedModelTooltip" :popper="{ strategy: 'fixed', placement: 'top' }">
                            <button data-testid="model-picker-button" class="text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white hover:bg-gray-50 dark:hover:bg-gray-800/50 rounded-md px-2 py-1 text-xs flex items-center max-w-[220px]">
                                <LLMProviderIcon v-if="selectedModelProvider" :provider="selectedModelProvider" :model="selectedModelLabel" :icon="true" class="w-4 h-4 flex-shrink-0" />
                                <Icon v-else name="heroicons-cpu-chip" class="w-4 h-4 flex-shrink-0" />
                                <span v-if="!isCompactPrompt" class="ms-1 truncate">{{ selectedModelLabel }}</span>
                                <span v-if="selectedEffort" data-testid="effort-badge" class="ms-1 px-1 rounded bg-blue-50 dark:bg-blue-900/30 text-blue-600 dark:text-blue-300 text-2xs leading-4 flex-shrink-0">{{ $t(`prompt.effort.levels.${selectedEffort}`) }}</span>
                            </button>
                        </UTooltip>
                        <template #panel="{ close }">
                            <ModelPickerPanel
                                :models="models"
                                :model-value="selectedModel"
                                :effort="selectedEffort"
                                show-auto
                                :auto-label="autoLabel"
                                :auto-hint="routingOn ? $t('prompt.modelAutoHint') : $t('prompt.modelAutoDefaultHint')"
                                @update:model-value="(v) => selectModel(v || AUTO)"
                                @update:effort="selectEffort"
                                @close="close"
                            />
                        </template>
                    </UPopover>

                    <!-- Voice input (browser speech recognition); hidden when the org
                         turns it off or the browser has no SpeechRecognition -->
                    <UTooltip
                        v-if="showVoiceInput"
                        :text="isListening ? $t('prompt.voiceInput.stop') : $t('prompt.voiceInput.start')"
                        :popper="{ strategy: 'fixed', placement: 'top' }"
                    >
                        <button
                            type="button"
                            data-testid="voice-input-button"
                            class="w-7 h-7 rounded-full flex items-center justify-center transition-colors ms-1"
                            :class="isListening
                                ? 'bg-red-500 text-white hover:bg-red-600 animate-pulse'
                                : 'text-gray-500 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white hover:bg-gray-50 dark:hover:bg-gray-800/50'"
                            :aria-pressed="isListening"
                            :aria-label="isListening ? $t('prompt.voiceInput.stop') : $t('prompt.voiceInput.start')"
                            :disabled="!!latestInProgressCompletion || isSubmitting"
                            @click="toggleVoiceInput"
                        >
                            <Icon :name="isListening ? 'heroicons-stop-solid' : 'heroicons-microphone'" class="w-4 h-4" />
                        </button>
                    </UTooltip>

                    <!-- Send / Submitting / Stop -->
                    <button
                        v-if="latestInProgressCompletion"
                        class="text-white bg-gray-500 hover:bg-gray-600 w-7 h-7 rounded-full flex items-center justify-center transition-colors ms-1"
                        :disabled="isStopping"
                        data-testid="stop-button"
                        @click="$emit('stopGeneration')"
                    >
                        <Icon name="heroicons-stop-solid" class="w-3.5 h-3.5" />
                    </button>
                    <button
                        v-else-if="isSubmitting && !props.hideSubmitButton"
                        class="text-white w-7 h-7 rounded-full flex items-center justify-center ms-1 cursor-wait"
                        :class="mode === 'training' ? 'bg-sky-500' : 'bg-gray-700'"
                        disabled
                    >
                        <Spinner class="w-3.5 h-3.5" />
                    </button>
                    <UTooltip v-else-if="!props.hideSubmitButton" :text="submitTooltip" :popper="{ strategy: 'fixed', placement: 'top' }" :disabled="canSubmit">
                        <button
                            class="text-white w-7 h-7 rounded-full flex items-center justify-center transition-colors ms-1"
                            :class="canSubmit ? (mode === 'training' ? 'bg-sky-500 hover:cursor-pointer hover:bg-sky-600' : 'bg-gray-700 hover:cursor-pointer hover:bg-black') : 'bg-gray-300 cursor-not-allowed'"
                            :disabled="!canSubmit"
                            @click="submit"
                        >
                            <Icon name="heroicons-arrow-up" class="w-3.5 h-3.5" />
                        </button>
                    </UTooltip>
                </div>
            </div>
        </div>

        <!-- Modals -->
        <InstructionsListModalComponent ref="instructionsListModalRef" />
        <ImagePreviewModal ref="imagePreviewModalRef" />
        <ScheduledPromptModal
            v-model="showScheduledPromptModal"
            :reportId="report_id || ''"
            :initialDataSources="selectedDataSources"
            :initial-folder-ids="folderScope"
            :draftContent="scheduleDraftContent"
            :draftModel="scheduleDraftModel"
            @saved="emit('scheduledPromptSaved')"
        />
    </div>
</template>

<script setup lang="ts">
import { useModelLabels } from '~/composables/useModelLabels'
import { ref, computed, onMounted, onBeforeUnmount, watch, nextTick, getCurrentInstance } from 'vue'
import { useRouter } from 'vue-router'

import DataSourceSelector from '@/components/prompt/DataSourceSelector.vue'
import PromptSetupMenu from '@/components/prompt/PromptSetupMenu.vue'
import ComposerSubmenu, { type SubmenuSide } from '@/components/prompt/ComposerSubmenu.vue'
import ComposerSubmenuChevron from '@/components/prompt/ComposerSubmenuChevron.vue'
import ConnectorsMenu from '~/components/connectors/ConnectorsMenu.vue'
import BroadcastAttachment from '~/components/broadcast/BroadcastAttachment.vue'
import LLMProviderIcon from '@/components/LLMProviderIcon.vue'
import ModelPickerPanel from '@/components/prompt/ModelPickerPanel.vue'
import PermissionModePicker from '@/components/prompt/PermissionModePicker.vue'
import FileUploadComponent from '@/components/FileUploadComponent.vue'
import MentionInput from '@/components/prompt/MentionInput.vue'
import { parseSlashCommand, matchingSlashCommands, parseCompactArgs, type CompactArgs, type ParsedSlashCommand, type SlashCommandDef } from '~/utils/slashCommands'
import Spinner from '@/components/Spinner.vue'
import BackgroundTasksIndicator from '@/components/prompt/BackgroundTasksIndicator.vue'
import ImagePreviewModal from '@/components/ImagePreviewModal.vue'
import InstructionsListModalComponent from '@/components/InstructionsListModalComponent.vue'
import { useOrgSettings } from '@/composables/useOrgSettings'
import { useSpeechToText, speechLangForLocale } from '@/composables/useSpeechToText'
import { useExcel } from '@/composables/useExcel'
import { useMobile } from '@/composables/useMobile'

const props = defineProps({
    report_id: String,
    allowFolderScope: { type: Boolean, default: true },
    // Project (folder) this conversation lives in — renders a lightweight
    // chip in the bottom toolbar that doubles as the move-to-project picker.
    project: {
        type: Object as () => { id: string; name: string; color?: string | null } | null,
        default: null
    },
    latestInProgressCompletion: Object,
    // The transcript owns the active-run indicator when its message is present.
    hideWorkingIndicator: Boolean,
    // Live sub-agent waves of the report (GET /reports/{id}/sub-agents → waves);
    // drives the background-tasks indicator next to the working counter.
    backgroundWaves: { type: Array, default: () => [] },
    isStopping: Boolean,
    // Allow fine-tuning alignment if needed later
    popoverOffset: { type: Number, default: 16 },
    // Landing page prefill support
    textareaContent: { type: String, default: '' },
    showContextIndicator: { type: Boolean, default: false },
    initialSelectedDataSources: {
        type: Array,
        default: () => []
    },
    initialMode: {
        type: String as () => 'chat' | 'training',
        default: 'chat'
    },
    // Prompts queued while a completion runs (role='user', status='queued')
    queuedPrompts: {
        type: Array as () => { id: string; prompt: any }[],
        default: () => []
    },
    // Query list for summary pills above input
    queryList: {
        type: Array as () => { id: string; label: string; rowCount?: number; messageId: string; stepId?: string }[],
        default: () => []
    },
    // Scheduled prompts for the pill above input
    scheduledPrompts: {
        type: Array as () => { id: string; prompt: any; cron_schedule: string; run_once_at?: string | null; is_active: boolean }[],
        default: () => []
    },
    // Training instructions for the pill above input
    initialFolderId: String,
    initialFolderIds: Array as () => string[],
    trainingInstructions: {
        type: Array as () => { instructionId: string; title: string; category: string; isEdit: boolean; lineCount: number }[],
        default: () => []
    },
    // Pending draft build (if any) to expose Approve / Discard actions in the pill
    pendingTrainingBuild: {
        type: Object as () => { id: string; status: string; total_instructions: number } | null,
        default: null
    },
    // Aggregate line diff for pendingTrainingBuild vs main build (loaded by parent)
    pendingTrainingBuildDiff: {
        type: Object as () => { added_lines: number; removed_lines: number } | null,
        default: null
    },
    // Parent-controlled flag: true while the publish API call is in flight.
    isPublishingBuild: { type: Boolean, default: false },
    // Whether the report has artifacts (for "View dashboard" pill)
    hasArtifacts: { type: Boolean, default: false },
    // Hide the schedule button (when embedded inside ScheduledPromptModal)
    hideScheduleButton: { type: Boolean, default: false },
    hideSubmitButton: { type: Boolean, default: false },
    compact: { type: Boolean, default: false },
    // Drop the outer padding so the box lines up flush with surrounding
    // content. The default padding is sized for the chat view, where the box
    // floats at the bottom of the report; inside a modal it just makes the box
    // narrower than every other field.
    flush: { type: Boolean, default: false },
    // Visible lines in the editor. 0 keeps the one-line chat-view default; the automation modals ask for a taller box because a standing
    // task is written once and read back later, not dashed off like a chat.
    rows: { type: Number, default: 0 },
    // Show the project chip without a report behind it: the pick is held in the
    // component and read back with getProject() instead of moving a report.
    projectSelectable: { type: Boolean, default: false },
    // Initial model to pre-select
    initialModel: { type: String, default: '' },
    // The conversation's harness pick (report.harness_id); '' = Automatic
    initialHarness: { type: String, default: '' },
    // Initial reasoning level (report.reasoning_effort); '' = Default
    initialEffort: { type: String, default: '' },
    // Initial permission mode (report.permission_mode); '' = the org default
    initialPermissionMode: { type: String, default: '' },
    // Save model / effort picks onto the report. Off where the box edits
    // something else that has its own model (a scheduled task), so
    // configuring the task never changes the conversation's model.
    persistSelection: { type: Boolean, default: true },
    // A received broadcast this new conversation asks about: shown as a chip,
    // sent on create so the agent gets the message and the recipient's data.
    broadcastDelivery: { type: Object as () => any, default: null }
})

const emit = defineEmits(['update:availableFolders','update:folderIds','submitCompletion','queueCompletion','removeQueuedPrompt','steerQueuedPrompt','stopGeneration','update:modelValue','viewDashboard','scrollToMessage','editScheduledPrompt','deleteScheduledPrompt','scheduledPromptSaved','toggleScheduledPrompt','editTrainingInstruction','approveTrainingBuild','discardTrainingBuild','discardTrainingInstruction','openInstructions','update:selectedDataSources','update:availableDataSources','update:autoMode','update:mode','contextCompacted','contextCleared','filesChanged','projectChanged','reportCreating','reportCreateFailed','stopSubAgent','stopWave','clearBroadcast'])

// ── Project chip / picker ────────────────────────────────────────────────
// The chip mirrors the report's project and doubles as the move control:
// picking a project moves the report (owner-only route enforces the rest).
const { projects: availableProjects, fetchProjects, moveReport: moveReportToProject } = useProjects()
const { newReportPayload } = useNewReportProjectContext()
const currentProject = ref<any>(props.project || null)
watch(() => props.project, (p) => { currentProject.value = p || null })
const isMovingProject = ref(false)
// Whether the user picked a project by hand in this box. Without a report to
// move, the pick can't be read back off the server, and the route context
// (see useNewReportProjectContext) is the default — so createReport only lets
// the picker override that default once it has actually been used. Otherwise
// a draft submitted before `projects` finishes loading (the chip renders from
// that list) would silently drop the project it was opened from.
const projectExplicitlyPicked = ref(false)
// Default agents of the containing project — feeds the agent picker so
// "Auto" inside a project means the project's agents, not the whole org.
const projectDefaultAgents = ref<any[]>([])
watch(() => currentProject.value?.id, async (pid) => {
    if (!pid) { projectDefaultAgents.value = []; return }
    try {
        const resp: any = await useMyFetch(`/projects/${pid}`, { method: 'GET' })
        projectDefaultAgents.value = (resp.data?.value as any)?.data_sources || []
    } catch { projectDefaultAgents.value = [] }
}, { immediate: true })
onMounted(() => { if (props.report_id || props.projectSelectable) fetchProjects() })
const pickProject = async (proj: any | null, close: () => void) => {
    if (isMovingProject.value) return
    if (proj && currentProject.value?.id === proj.id) { close(); return }
    // Standalone: nothing to move yet — just hold the choice for the caller.
    if (!props.report_id) {
        currentProject.value = proj ? { id: proj.id, name: proj.name, color: proj.color } : null
        projectExplicitlyPicked.value = true
        emit('projectChanged', currentProject.value)
        close()
        return
    }
    isMovingProject.value = true
    try {
        await moveReportToProject(String(props.report_id), proj?.id || null)
        currentProject.value = proj ? { id: proj.id, name: proj.name, color: proj.color } : null
        emit('projectChanged', currentProject.value)
        close()
    } catch (e) {
        console.error('Failed to move report to project', e)
    } finally {
        isMovingProject.value = false
    }
}

const { t, locale } = useI18n()
const toast = useToast()
const { getErrorMessage } = useErrorMessage()
const text = ref('')
const composerInputAreaRef = ref<HTMLElement | null>(null)
const placeholder = computed(() => props.compact ? t('prompt.placeholderCompact') : t('prompt.placeholderDefault'))
const mode = ref<'chat' | 'training'>(props.initialMode || 'chat')
const dataSourceSelectorRef = ref<InstanceType<typeof DataSourceSelector> | null>(null)
const selectedDataSources = ref<any[]>([...(props.initialSelectedDataSources || [])])
// Emit whenever selected data sources change (for parent sync, e.g. agent panel)
watch(selectedDataSources, (val) => {
    emit('update:selectedDataSources', val)
}, { deep: true })
const isHydratingDataSources = ref(!!props.report_id && selectedDataSources.value.length === 0)
const uploadedFiles = ref<any[]>([])
// Toolbar tiers, from the prompt box's own width (it sits beside the right
// pane on reports, so the window size says little): < 700px shows icons only
// and folds the rarely used controls into "+"; < 520px folds everything but
// agent, model, mic and send.
const toolbarWidth = ref(0)
const isCompactPrompt = computed(() => toolbarWidth.value > 0 && toolbarWidth.value < 700)
const foldRare = isCompactPrompt
const foldAll = computed(() => toolbarWidth.value > 0 && toolbarWidth.value < 520)
// The paperclip folds only on phones: a narrow box on desktop (chat beside the
// right pane on a laptop) keeps it, since attaching is an every-message action
// and there is room once the rarer controls are folded.
const foldFiles = computed(() => foldAll.value && isMobile.value)
// Connectors render inside the menu, which reports how many there are.
const connectorCount = ref(0)
// Compact "more" menu (see the template): open state + which row is expanded.
const { isMobile } = useMobile()
const moreOpen = ref(false)
const moreSection = ref<string | null>(null)
const moreButtonRef = ref<HTMLElement | null>(null)
const morePanelRef = ref<HTMLElement | null>(null)
const modeOptions = ['chat', 'training'] as const
// Where a row's list opens: beside the menu ('end'), or in place on a phone
// and when the window has no room beside it ('inline'). Not on the near side:
// the app sidebar sits there, above this menu. Measured each time it opens.
const SUBMENU_WIDTH = 264
const moreSide = ref<SubmenuSide>('inline')
function measureMoreSide() {
    const panel = morePanelRef.value
    if (isMobile.value || !panel || typeof window === 'undefined') { moreSide.value = 'inline'; return }
    const rect = panel.getBoundingClientRect()
    const rtl = getComputedStyle(panel).direction === 'rtl'
    const roomEnd = rtl ? rect.left : window.innerWidth - rect.right
    moreSide.value = roomEnd >= SUBMENU_WIDTH ? 'end' : 'inline'
}
function closeMore() { cancelHoverSection(); moreOpen.value = false; moreSection.value = null }
function toggleMore() {
    if (moreOpen.value) { closeMore(); return }
    moreOpen.value = true
    nextTick(measureMoreSide)
}
function toggleMoreSection(name: string, open?: boolean) {
    cancelHoverSection()
    const next = open ?? moreSection.value !== name
    moreSection.value = next ? name : null
}
// Hover opens a row's fly-out (null = a row without one, which closes the
// open one). A short delay, so crossing other rows on the way to an open
// fly-out does not swap it. In place (phones) rows open on tap only.
let hoverSectionTimer: ReturnType<typeof setTimeout> | null = null
function cancelHoverSection() {
    if (hoverSectionTimer) { clearTimeout(hoverSectionTimer); hoverSectionTimer = null }
}
function hoverSection(name: string | null) {
    cancelHoverSection()
    if (moreSide.value === 'inline' || moreSection.value === name) return
    hoverSectionTimer = setTimeout(() => { hoverSectionTimer = null; moreSection.value = name }, 120)
}
// The Harness row reports whether it has anything to offer.
const harnessRowVisible = ref(false)
// Dropup (the sheet has its own backdrop): close on a tap outside it. Modals
// the menu opened are teleported elsewhere and close it via closeMore first.
function onMoreOutside(e: PointerEvent) {
    const target = e.target as Node
    if (morePanelRef.value?.contains(target) || moreButtonRef.value?.contains(target)) return
    closeMore()
}
function onMoreKey(e: KeyboardEvent) { if (e.key === 'Escape') closeMore() }
watch(moreOpen, (open) => {
    if (typeof document === 'undefined') return
    if (open) {
        document.addEventListener('pointerdown', onMoreOutside, true)
        document.addEventListener('keydown', onMoreKey)
    } else {
        document.removeEventListener('pointerdown', onMoreOutside, true)
        document.removeEventListener('keydown', onMoreKey)
    }
})
watch(foldRare, (c) => { if (!c) closeMore() })
// Hide "+" when it would open an empty menu (medium tier with nothing to fold).
const moreHasItems = computed(() => foldAll.value
    || connectorCount.value > 0
    || harnessRowVisible.value
    || !!(props.report_id || props.projectSelectable)
    || canUseTrainingMode.value
    || !props.hideScheduleButton
    || !!props.showContextIndicator)
const rootRef = ref<HTMLElement | null>(null)
let compactRO: ResizeObserver | null = null
const inlineMentions = ref<any[]>([])
const hasBootstrappedFromInitial = ref(selectedDataSources.value.length > 0)
const isDraggingFiles = ref(false)
const showQueryDropdown = ref(false)
const showScheduledDropdown = ref(false)
const isSubmitting = ref(false)
const showScheduledPromptModal = ref(false)
const scheduleDraftContent = ref('')
const scheduleDraftModel = ref('')

const openScheduleModal = () => {
    scheduleDraftContent.value = text.value
    scheduleDraftModel.value = selectedModel.value
    showScheduledPromptModal.value = true
}

const dayNames = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']
// One-time tasks carry their instant; the shared label formats it.
const { getCronLabel: sharedCronLabel } = useCronLabel()
function getCronLabel(cron: string): string {
    if (!cron) return ''
    if (cron === '@once') return t('scheduledPrompt.typeOnce')
    const p = cron.split(' ')
    if (p.length < 5) return cron
    const [min, hour, dom, , dow] = p
    const fmtHour = (h: string) => {
        const n = parseInt(h)
        if (n === 0) return '12 AM'
        if (n < 12) return `${n} AM`
        if (n === 12) return '12 PM'
        return `${n - 12} PM`
    }
    if (min.startsWith('*/')) return `Every ${min.slice(2)} min`
    if (hour.startsWith('*/')) return `Every ${hour.slice(2)} hr`
    if (dow === '1-5') return `Weekdays at ${fmtHour(hour)}`
    if (dom !== '*' && dow === '*') return `Monthly on the ${dom}${ordSuffix(+dom)} at ${fmtHour(hour)}`
    if (dow !== '*') return `${dayNames[+dow] || dow}s at ${fmtHour(hour)}`
    if (hour !== '*') return `Daily at ${fmtHour(hour)}`
    return `Hourly`
}
function ordSuffix(n: number): string {
    if (n >= 11 && n <= 13) return 'th'
    const r = n % 10
    return r === 1 ? 'st' : r === 2 ? 'nd' : r === 3 ? 'rd' : 'th'
}
let dragCounter = 0 // Track enter/leave for nested elements

// Thinking indicator: covers the whole run, from the moment the user submits
// (isSubmitting) through the in-progress completion reported by the parent.
const isThinking = computed(() => isSubmitting.value || !!props.latestInProgressCompletion)
const hasBackgroundTasks = computed(() => ((props.backgroundWaves as any[]) || []).some((w: any) =>
    ['collecting', 'running', 'firing'].includes(w?.status)
))

// Run is paused on a confirmation card — the agent isn't working, the user is.
const isAwaitingInput = computed(() => !!(props.latestInProgressCompletion as any)?.awaitingInput)

// Excel selection hint
const { isExcel, excelSelection } = useExcel()
const excelSelectionDismissed = ref(false)

const excelSelectionLabel = computed(() => {
    if (!excelSelection.value) return ''
    const addr = excelSelection.value.address.replace(/^.*!/, '') // strip sheet prefix from address
    const count = excelSelection.value.totalCellCount
    return `${addr} (${count} cell${count !== 1 ? 's' : ''})`
})

const excelSelectionTooltip = computed(() => {
    if (!excelSelection.value) return ''
    const s = excelSelection.value
    let tip = `${s.sheetName} ${s.address} — ${s.totalCellCount} cells`
    if (s.truncated) tip += ` (truncated to ${s.cellCount})`
    return tip + '\nClick to add to prompt'
})

// Re-show hint when selection changes
watch(excelSelection, () => {
    excelSelectionDismissed.value = false
})

function addExcelSelectionToPrompt() {
    if (!excelSelection.value) return
    const s = excelSelection.value
    const rows = s.selectionValues
    if (!rows || rows.length === 0) return

    // Build a compact markdown table
    const header = rows[0].map((v: any) => v == null ? '' : String(v))
    const separator = header.map(() => '---')
    const dataRows = rows.slice(1).map((row: readonly any[]) =>
        row.map((v: any) => v == null ? '' : String(v)).join(' | ')
    )
    const lines = [
        `[Excel: ${s.sheetName} ${s.address}]`,
        header.join(' | '),
        separator.join(' | '),
        ...dataRows
    ]
    if (s.truncated) lines.push(`... truncated (${s.totalCellCount} total cells)`)

    const snippet = lines.join('\n')
    text.value = text.value ? text.value + '\n\n' + snippet : snippet
    excelSelectionDismissed.value = true
}

// Watch for changes in initialSelectedDataSources (from agent selector)
// On landing page (no report_id): always sync with agent selector
// On report page: only bootstrap once, then use report's data sources
watch(() => props.initialSelectedDataSources, (newVal) => {
    if (!Array.isArray(newVal)) return

    // On landing page (no report_id), always sync with agent selector
    if (!props.report_id) {
        selectedDataSources.value = [...newVal]
        isHydratingDataSources.value = false
        return
    }
    
    // On report page, only bootstrap once
    if (hasBootstrappedFromInitial.value) return
    if (newVal.length === 0) return
    selectedDataSources.value = [...newVal]
    hasBootstrappedFromInitial.value = selectedDataSources.value.length > 0
    isHydratingDataSources.value = false
}, { deep: true })

type CompactionState = {
    tokens_compacted_total: number
    covered_turns: number
    last_compaction_at?: string | null
    can_compact: boolean
    last_method?: string | null
    degraded?: boolean
    last_tokens_before?: number | null
    last_tokens_after?: number | null
}

type CompletionContextEstimate = {
    model_id: string
    model_name?: string
    prompt_tokens: number
    model_limit?: number
    remaining_tokens?: number
    near_limit?: boolean
    context_usage_pct?: number
    compaction?: CompactionState | null
}

const contextEstimate = ref<CompletionContextEstimate | null>(null)
const isLoadingContextEstimate = ref(false)
const contextEstimateError = ref<string | null>(null)
const hasRequestedContextEstimate = ref(false)
const numberFormatter = new Intl.NumberFormat()
const {
    usageQuota,
    refreshQuotaIfStale,
    markQuotaStale,
} = useUsageQuota()
const isRefreshingQuota = ref(false)
const isUsagePopoverOpen = ref(false)

function formatTokenCountShort(value: number | null | undefined): string {
    if (value === null || value === undefined) return ''
    if (value >= 1_000_000) {
        return `${(value / 1_000_000).toFixed(1).replace(/\.0$/, '')}M`
    }
    if (value >= 1_000) {
        return `${(value / 1_000).toFixed(1).replace(/\.0$/, '')}K`
    }
    return `${value}`
}

const contextEstimateShort = computed(() => {
    return formatTokenCountShort(contextEstimate.value?.prompt_tokens)
})

const contextUsagePercent = computed(() => {
    const pct = contextEstimate.value?.context_usage_pct
    if (pct === null || pct === undefined) return ''
    return `${Math.round(pct)}%`
})

const contextUsageBarWidth = computed(() => {
    const pct = contextEstimate.value?.context_usage_pct
    if (pct === null || pct === undefined) return '0%'
    return `${Math.max(0, Math.min(100, Math.round(pct)))}%`
})

const contextUsageValue = computed(() => {
    if (isLoadingContextEstimate.value) return t('prompt.estimating')
    if (contextEstimateError.value || !contextEstimate.value) return t('prompt.estimateUnavailable')
    const used = contextEstimateShort.value || numberFormatter.format(contextEstimate.value.prompt_tokens || 0)
    if (contextEstimate.value.model_limit) {
        return `${used} / ${formatTokenCountShort(contextEstimate.value.model_limit)}`
    }
    return used
})

const contextEstimateTooltip = computed(() => {
    if (!props.showContextIndicator) return ''
    if (isLoadingContextEstimate.value) return t('prompt.estimatingContext')
    if (contextEstimateError.value) return contextEstimateError.value
    if (!contextEstimate.value) return ''
    const pct = contextUsagePercent.value
    const promptShort = contextEstimateShort.value
    if (pct && promptShort) {
        return t('prompt.contextSizeTokens', { pct, tokens: promptShort })
    }
    if (pct) {
        return t('prompt.contextSizePct', { pct })
    }
    if (promptShort) return t('prompt.contextSizeShort', { tokens: promptShort })
    return t('prompt.contextSizeUnavailable')
})

const quotaEnabled = computed(() => usageQuota.value?.enabled === true)

const usageIndicatorTooltip = computed(() => {
    if (quotaEnabled.value) return t('prompt.usageThisMonth')
    return contextEstimateTooltip.value || (isLoadingContextEstimate.value ? t('prompt.estimating') : t('prompt.estimateUnavailable'))
})

const quotaConnections = computed(() => {
    return (usageQuota.value?.connections || []).slice(0, 4)
})

const hiddenQuotaConnectionCount = computed(() => {
    return Math.max((usageQuota.value?.connections || []).length - quotaConnections.value.length, 0)
})

function formatQuotaMetric(metric: any, kind: 'count' | 'bytes' = 'count'): string {
    const used = kind === 'bytes' ? formatBytes(metric?.used || 0) : numberFormatter.format(metric?.used || 0)
    if (metric?.limit === null || metric?.limit === undefined) {
        return `${used} / ${t('prompt.unlimited')}`
    }
    const limit = kind === 'bytes' ? formatBytes(metric.limit) : numberFormatter.format(metric.limit)
    return `${used} / ${limit}`
}

function quotaMetricBarWidth(metric: any): string {
    if (metric?.percent === null || metric?.percent === undefined) return '0%'
    return `${Math.max(0, Math.min(100, Math.round(metric.percent)))}%`
}

function quotaMetricBarClass(metric: any): string {
    const pct = metric?.percent
    if (pct === null || pct === undefined) return 'bg-gray-300'
    if (pct >= 100) return 'bg-red-500'
    if (pct >= 80) return 'bg-amber-500'
    return 'bg-blue-500'
}

const contextIndicatorIcon = computed(() => {
    if (isLoadingContextEstimate.value) return 'i-heroicons-arrow-path'
    if (contextEstimateError.value) return 'i-heroicons-exclamation-triangle'
    return 'i-heroicons-information-circle'
})

// Popover state

// Mode computed properties
const modeLabel = computed(() => {
    switch (mode.value) {
        case 'chat': return t('prompt.chat')
        case 'training': return t('prompt.training')
        default: return t('prompt.chat')
    }
})

const modeIcon = computed(() => {
    switch (mode.value) {
        case 'chat': return 'heroicons-chat-bubble-left-right'
        case 'training': return 'heroicons-academic-cap'
        default: return 'heroicons-chat-bubble-left-right'
    }
})

const { isModelTrainingEnabled, isTrainingModeEnabled, isDemoDataEnabled, isVoiceInputEnabled } = useOrgSettings()
const folderScope = ref<string[]>(props.initialFolderIds || (props.initialFolderId ? [props.initialFolderId] : []))
watch(() => JSON.stringify(props.initialFolderIds ?? []), () => { folderScope.value = [...(props.initialFolderIds || [])] })
watch(folderScope, ids => emit('update:folderIds', ids), {immediate:true})
const canTrainSelection = computed(() => canEnterTraining(selectedDataSources.value.map(ds => ds.id), folderScope.value, isModelTrainingEnabled.value))
const canUseTrainingMode = computed(() => isTrainingModeEnabled.value && canTrainSelection.value)

// Model selector state - fetch from backend
const models = ref<any[]>([])
const { rememberModels } = useModelLabels()
const selectedModel = ref<string>('')
// 'auto' is a sentinel: no model pinned (send model_id=null); the backend
// resolves it per run — the Auto router when the org has it on, else the default.
// It's truthy so canSubmit passes; payloads map it back to null (see modelIdForPayload).
const AUTO = 'auto'
const routingOn = ref(false)
// What the unpinned pick is called. With the router off it always runs the
// caller's default, so name that model; "Auto" is kept for the router, and for
// when the settings could not be loaded and we don't know which applies.
const autoLabel = computed(() => {
    if (routingOn.value || permissionSettingsFailed.value) return t('prompt.modelAuto')
    const def = models.value.find(m => m.is_user_default) || models.value.find(m => m.is_inherited_default)
    return def?.name ? t('prompt.modelDefaultNamed', { name: def.name }) : t('prompts.modelDefault')
})
const selectedModelLabel = computed(() => {
    if (selectedModel.value === AUTO) return autoLabel.value
    const model = models.value.find(m => m.id === selectedModel.value)
    return model?.name || t('prompt.selectModel')
})
// Reasoning level picked with the model (null = Default). Stored on the report
// beside model_id and sent with every turn.
const selectedEffort = ref<string | null>(props.initialEffort || null)
const selectedModelTooltip = computed(() =>
    selectedEffort.value
        ? `${selectedModelLabel.value} · ${t('prompt.effort.title')}: ${t(`prompt.effort.levels.${selectedEffort.value}`)}`
        : selectedModelLabel.value
)
const selectedModelProvider = computed(() => {
    if (selectedModel.value === AUTO) return null
    const model = models.value.find(m => m.id === selectedModel.value)
    return model?.provider?.provider_type || null
})
// The model_id to send: null for Auto so the backend resolves it per run.
const modelIdForPayload = computed<string | null>(() =>
    selectedModel.value === AUTO ? null : (selectedModel.value || null)
)

async function loadRouting() {
    // useMyFetch reports HTTP failures in error, it does not throw.
    const { data, error } = await useMyFetch('/api/organization/settings')
    if (error?.value || !data.value) {
        // The mode the server applies is unknown: never show the Ask label for it.
        permissionSettingsFailed.value = true
        if (props.persistSelection) toast.add({ title: t('prompt.permissionMode.loadFailed'), color: 'red' })
        return
    }
    permissionSettingsFailed.value = false
    const cfg = (data.value as any)?.config
    routingOn.value = !!cfg?.model_routing?.value
    const pm = cfg?.tool_permission_mode?.value || {}
    allowAllEnabled.value = pm.allow_all_enabled === true
    // Allow all can be the org default only while its switch is on.
    const defaults = allowAllEnabled.value ? ['ask', 'auto', 'allow_all'] : ['ask', 'auto']
    orgPermissionDefault.value = (defaults.includes(pm.default_mode) ? pm.default_mode : 'ask')
}

// ── Permission mode (Ask / Auto / Allow all) ───────────────────────────────
// null = follow the org default (which may be Allow all while its switch is
// on). The landing page sends a mode only when the user picked one, so a new
// report starts from the default.
type PermissionMode = 'ask' | 'auto' | 'allow_all'
const PERMISSION_MODES = ['ask', 'auto', 'allow_all']
const asPermissionMode = (v: any): PermissionMode | null => (PERMISSION_MODES.includes(v) ? v : null)
const permissionMode = ref<PermissionMode | null>(asPermissionMode(props.initialPermissionMode))
const orgPermissionDefault = ref<PermissionMode>('ask')
const allowAllEnabled = ref(false)
// The org settings failed to load: the default and the switch are unknown.
const permissionSettingsFailed = ref(false)
// The strictest cap among the report's agents (ask | auto), else null. The
// run applies the strictest cap of its agents, so the chip and the banner
// show the capped mode. An Auto report has no agents attached here: no cap
// is shown for it.
// Whether this session offers a connection tool that is not read-only
// (POST /tools/session_summary: the run's own agents and tool catalog). The
// chip shows only then. Until the first answer it stays hidden, so sessions
// without tools never flash it; if the check fails it shows (the safe side).
// A later re-check keeps the previous answer on screen while it runs.
type ToolPresence = 'loading' | 'yes' | 'no' | 'unknown'
const sessionToolPresence = ref<ToolPresence>('loading')
const showPermissionChip = computed(() => sessionToolPresence.value === 'yes' || sessionToolPresence.value === 'unknown')
let toolPresenceSeq = 0
let toolPresenceTimer: ReturnType<typeof setTimeout> | null = null
async function refreshSessionToolPresence() {
    if (!props.persistSelection) return
    const seq = ++toolPresenceSeq
    try {
        const { data, error } = await useMyFetch('/tools/session_summary', {
            method: 'POST',
            body: {
                report_id: props.report_id || null,
                data_source_ids: (selectedDataSources.value || []).map((ds: any) => String(ds.id)),
            },
        })
        if (seq !== toolPresenceSeq) return
        const v = (data.value as any)?.has_non_read_tools
        sessionToolPresence.value = error.value || typeof v !== 'boolean' ? 'unknown' : (v ? 'yes' : 'no')
    } catch {
        if (seq === toolPresenceSeq) sessionToolPresence.value = 'unknown'
    }
}
watch(
    () => [props.report_id, (selectedDataSources.value || []).map((ds: any) => String(ds.id)).sort().join(','), folderScope.value.join(',')].join('|'),
    () => {
        if (toolPresenceTimer) clearTimeout(toolPresenceTimer)
        toolPresenceTimer = setTimeout(refreshSessionToolPresence, 250)
    },
    { immediate: true },
)
onBeforeUnmount(() => { if (toolPresenceTimer) clearTimeout(toolPresenceTimer) })
onBeforeUnmount(cancelHoverSection)

const agentPermissionCap = computed<'ask' | 'auto' | null>(() => {
    const caps = (selectedDataSources.value || []).map((ds: any) => ds?.max_permission_mode)
    return caps.includes('ask') ? 'ask' : caps.includes('auto') ? 'auto' : null
})
// The banner follows the mode the next run uses: the report's own, else the
// default. Never in a scheduled task's editor (persistSelection off): it edits
// no report, and its runs are unattended. If the settings failed to load, a
// report's own Allow all still shows it.
const allowAllActive = computed(() => {
    if (!props.persistSelection) return false
    // An agent of the report caps the mode below Allow all (the run applies it).
    if (agentPermissionCap.value) return false
    if (permissionSettingsFailed.value) return permissionMode.value === 'allow_all'
    return (permissionMode.value ?? orgPermissionDefault.value) === 'allow_all' && allowAllEnabled.value
})

// The last mode the server is known to hold for this report. Saves and
// read-backs go one at a time: a pick made while one is in flight is sent
// after it, so the server applies them in the order they were made and only
// the latest pick decides the chip.
let confirmedPermissionMode: PermissionMode | null = permissionMode.value
let permissionSavePending = false
let permissionReadPending = false
// The saves and reads in flight, as one promise: true when the last one
// worked. A prompt sent meanwhile waits for it (the run reads the stored
// mode), and is not sent if it failed.
let permissionSaveLoop: Promise<boolean> | null = null
// A save got no answer (a timeout, a network fault): the client gave up, but
// the server may still apply it. Until it is seen applied, or this long has
// passed, every send reads the stored mode first.
let unconfirmedPermissionSave: { wanted: PermissionMode | null, until: number } | null = null
const UNCONFIRMED_SAVE_WINDOW_MS = 120000
// The report's stored mode could not be read back after such a save: it is
// unknown, the chip says so, and nothing is sent until it is read or saved.
const storedPermissionModeUnknown = ref(false)
// The compact "+" button carries a dot while the mode in force is unknown
// (the chip that would show it in red is folded into the menu).
const permissionNeedsAttention = computed(() => !!props.persistSelection && showPermissionChip.value
    && (storedPermissionModeUnknown.value || (permissionSettingsFailed.value && permissionMode.value !== 'ask')))

function selectPermissionMode(m: PermissionMode | null) {
    permissionMode.value = m
    persistPermissionMode()
}

function persistPermissionMode() {
    // Landing page: there is no report yet; the choice rides on the create call.
    if (!props.report_id || !props.persistSelection) return
    permissionSavePending = true
    runPermissionSync()
}

function runPermissionSync(): Promise<boolean> {
    if (!permissionSaveLoop) {
        permissionSaveLoop = syncPermissionMode().finally(() => { permissionSaveLoop = null })
    }
    return permissionSaveLoop
}

async function syncPermissionMode(): Promise<boolean> {
    let ok = true
    while (permissionSavePending || permissionReadPending) {
        if (permissionSavePending) {
            permissionSavePending = false
            ok = await savePermissionMode()
        } else {
            permissionReadPending = false
            ok = await readStoredPermissionMode()
        }
    }
    return ok
}

// A save or read that hangs must not hold the composer: past this it has no answer.
const PERMISSION_SAVE_TIMEOUT_MS = 15000

async function savePermissionMode(): Promise<boolean> {
    const wanted = permissionMode.value
    let error: any = null
    try {
        const res = await useMyFetch(`/reports/${props.report_id}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ permission_mode: wanted || '' }),
            timeout: PERMISSION_SAVE_TIMEOUT_MS,
        })
        error = res.error?.value
    } catch (e) {
        // A throw (no organization, a network fault) is a failed save too.
        error = e
    }
    if (!error) {
        confirmedPermissionMode = wanted
        storedPermissionModeUnknown.value = false
        return true
    }
    const answered = !!(error?.statusCode || error?.status || error?.response?.status)
    if (!answered) {
        // No answer: the server may have applied the change, or may still
        // apply it. Read the stored mode back and show that.
        unconfirmedPermissionSave = { wanted, until: Date.now() + UNCONFIRMED_SAVE_WINDOW_MS }
        if (!await readStoredPermissionMode()) return false
        if (confirmedPermissionMode === wanted) return true  // it was applied
        if (!permissionSavePending) {
            toast.add({ title: t('prompt.permissionMode.saveFailed'), description: t('errors.network'), color: 'red' })
        }
        return false
    }
    if (!permissionSavePending) {
        // e.g. Allow all was switched off for the org meanwhile: show the
        // mode the server will actually use. (A newer pick still to be sent
        // decides instead.)
        permissionMode.value = confirmedPermissionMode
        toast.add({ title: t('prompt.permissionMode.saveFailed'), description: getErrorMessage(error), color: 'red' })
    }
    return false
}

// Read the report's stored mode and show it. False when it cannot be read:
// the chip then says the mode is unknown.
async function readStoredPermissionMode(): Promise<boolean> {
    let data: any = null
    let error: any = null
    try {
        const res = await useMyFetch(`/reports/${props.report_id}`, {
            method: 'GET',
            // Never an answer shared with a read that started before the save.
            query: { _: Date.now() },
            timeout: PERMISSION_SAVE_TIMEOUT_MS,
        })
        data = res.data?.value
        error = res.error?.value
    } catch (e) {
        error = e
    }
    if (error || !data) {
        storedPermissionModeUnknown.value = true
        if (!permissionSavePending) {
            toast.add({ title: t('prompt.permissionMode.loadFailed'), description: t('errors.network'), color: 'red' })
        }
        return false
    }
    const stored = asPermissionMode(data.permission_mode)
    storedPermissionModeUnknown.value = false
    confirmedPermissionMode = stored
    if (unconfirmedPermissionSave
        && (stored === unconfirmedPermissionSave.wanted || Date.now() > unconfirmedPermissionSave.until)) {
        unconfirmedPermissionSave = null
    }
    // A newer pick still to be sent decides the chip instead.
    if (!permissionSavePending) permissionMode.value = stored
    return true
}

function retryPermissionMode() {
    if (permissionSettingsFailed.value) loadRouting()
    if (storedPermissionModeUnknown.value && props.report_id && props.persistSelection) {
        permissionReadPending = true
        runPermissionSync()
    }
}

// Whether a prompt may be sent now, as far as the permission mode goes. Waits
// for a mode switch still being saved (false if it failed). While the stored
// mode is not known for sure (a save got no answer), it is read first: false
// if it cannot be read, or if it is not the mode the chip showed. The chip
// then shows the stored mode, a toast names it, and the next send goes out:
// a prompt is only ever sent under the mode the user saw.
async function permissionModeSettled(): Promise<boolean> {
    if (permissionSaveLoop && !await permissionSaveLoop) return false
    if (!props.report_id || !props.persistSelection) return true
    if (!storedPermissionModeUnknown.value && !unconfirmedPermissionSave) return true
    const wasUnknown = storedPermissionModeUnknown.value
    const shown = permissionMode.value
    permissionReadPending = true
    if (!await runPermissionSync()) return false
    if (wasUnknown || permissionMode.value !== shown) {
        const now = permissionMode.value ?? orgPermissionDefault.value
        toast.add({
            title: t('prompt.permissionMode.tooltip', { mode: t(`prompt.permissionMode.modes.${now}.label`) }),
            color: 'amber',
        })
        return false
    }
    return true
}

// Legacy popper (for current Nuxt UI stable)
// Use a small fixed skid so content hugs the left edge of the chip
// Use absolute strategy so transforms from split-screen don't affect placement
const popperLegacy = computed(() => ({ strategy: 'absolute' as const, placement: 'bottom-start' as const, offset: [ 0, 8 ] }))

// The user changed their personal default in the profile window (null = follow
// the organization), so the Default label must name the new one.
function onDefaultModelChanged(e: Event) {
    const id = (e as CustomEvent).detail?.modelId ?? null
    models.value = models.value.map(m => ({ ...m, is_user_default: m.id === id }))
}

let requestedModel = ''
async function loadModels() {
    try {
        await loadRouting()
        // `include` names the pinned model when it is a trained one: those are
        // left out of the general list.
        const { data } = await useMyFetch('/llm/models', { query: { is_enabled: true, include: props.initialModel || undefined } })
        requestedModel = props.initialModel
        if (data.value && Array.isArray(data.value)) {
            rememberModels(data.value)
            // Exclude image-generation models (e.g. gpt-image-2.5-sunburst) — not chat models.
            models.value = (data.value as any[]).filter(m => !m?.supports_image_generation)
            // An old report keeps the model stored on it (initialModel, also
            // applied by the watcher below once the report loads). Everything
            // else — home, the draft page, a report with nothing pinned —
            // opens on Auto: model_id=null, which the backend resolves per run
            // (the router when it's on, else report → user → org default).
            // Picking a concrete default here would pin it on the new report.
            if (!selectedModel.value && models.value.length > 0) {
                if (props.initialModel && models.value.find(m => m.id === props.initialModel)) {
                    selectedModel.value = props.initialModel
                } else {
                    selectedModel.value = AUTO
                }
            }
        }
    } catch (error) {
        console.error('Failed to load models:', error)
        // Fallback to hardcoded models
        models.value = [
            { id: 'default', name: 'Default Model', provider: { name: 'System' } }
        ]
        selectedModel.value = 'default'
    }
}

async function hydrateReportDataSources(reportId?: string, { showSpinner = true } = {}) {
    // A box that does not persist its selection (the scheduled-task form)
    // edits its caller's agents, not the report's: a task with its own agents
    // must open with them, and re-reading the report would silently swap them
    // for the report's on save.
    if (!props.persistSelection) {
        selectedDataSources.value = [...(props.initialSelectedDataSources || [])]
        hasBootstrappedFromInitial.value = selectedDataSources.value.length > 0
        isHydratingDataSources.value = false
        return
    }
    if (!reportId) {
        selectedDataSources.value = []
        if (showSpinner) isHydratingDataSources.value = false
        return
    }

    if (showSpinner) {
        isHydratingDataSources.value = true
    }
    try {
        const res = await useMyFetch(`/reports/${reportId}`, { method: 'GET' })
        const report = (res as any)?.data?.value as any
        folderScope.value = report?.agent_folder_ids || (report?.agent_folder_id ? [report.agent_folder_id] : [])
        if (report && Array.isArray(report.data_sources)) {
            selectedDataSources.value = report.data_sources
        } else {
            selectedDataSources.value = []
        }
        hasBootstrappedFromInitial.value = selectedDataSources.value.length > 0
    } catch (e) {
        console.error('Failed to hydrate data sources for report:', e)
    } finally {
        if (showSpinner) {
            isHydratingDataSources.value = false
        }
    }
}

async function refreshContextEstimate(force = false) {
    if (!props.showContextIndicator || !props.report_id) return
    if (!force && hasRequestedContextEstimate.value) return
    hasRequestedContextEstimate.value = true
    isLoadingContextEstimate.value = true
    contextEstimateError.value = null
    try {
        const response = await useMyFetch(`/reports/${props.report_id}/completions/estimate`, {
            method: 'POST',
            body: JSON.stringify({
                prompt: {
                    content: ' ',
                    mentions: [],
                    mode: mode.value,
                    model_id: modelIdForPayload.value || undefined
                },
                stream: false
            })
        })
        const errorValue = (response as any)?.error?.value
        if (errorValue) {
            throw errorValue
        }
        const estimate = (response as any)?.data?.value as CompletionContextEstimate | null
        contextEstimate.value = estimate
    } catch (err) {
        console.error('Failed to fetch context estimate:', err)
        contextEstimateError.value = t('prompt.estimateUnavailable')
    } finally {
        isLoadingContextEstimate.value = false
    }
}

const isCompacting = ref(false)
const compactionState = computed<CompactionState | null>(() => contextEstimate.value?.compaction || null)

// ── /compact ────────────────────────────────────────────────────────────
// One path for the composer command and the usage-popover button. The
// status chip above the composer is the user-visible receipt: pending (the
// agent is still running), running, then what it bought — or why not.
type CompactPhase = 'idle' | 'pending' | 'running' | 'done' | 'nothing' | 'error'
type ContextCommand = 'compact' | 'clear'
// A context command held while the agent runs (both are idle-only server-side).
type PendingContextAction = { command: 'compact', args: CompactArgs } | { command: 'clear' }
const compactStatus = ref<{ phase: CompactPhase, message?: string, degraded?: boolean, command?: ContextCommand }>({ phase: 'idle' })
const pendingCompact = ref<PendingContextAction | null>(null)
let compactStatusTimer: ReturnType<typeof setTimeout> | null = null

function setCompactStatus(phase: CompactPhase, message?: string, degraded = false, command: ContextCommand = 'compact') {
    if (compactStatusTimer) { clearTimeout(compactStatusTimer); compactStatusTimer = null }
    compactStatus.value = { phase, message, degraded, command }
    if (phase === 'done' || phase === 'nothing') {
        compactStatusTimer = setTimeout(() => {
            if (compactStatus.value.phase === phase) compactStatus.value = { phase: 'idle' }
        }, 12000)
    }
}

function dismissCompactStatus() {
    pendingCompact.value = null
    if (compactRetryTimer) { clearTimeout(compactRetryTimer); compactRetryTimer = null }
    compactRetryAttempt = 0
    setCompactStatus('idle')
}

async function compactContext(args: CompactArgs = {}) {
    if (!props.report_id) return
    if (isCompacting.value) {
        // Another context command is mid-request: hold this one, it fires
        // when that request settles (see the isCompacting watcher).
        pendingCompact.value = { command: 'compact', args }
        return
    }
    if (props.latestInProgressCompletion) {
        // The agent is mid-run: compacting now would race the run's own
        // context. Hold the command and fire it the moment the run ends.
        pendingCompact.value = { command: 'compact', args }
        setCompactStatus('pending')
        return
    }
    isCompacting.value = true
    setCompactStatus('running')
    const before = contextEstimate.value?.prompt_tokens ?? null
    try {
        const response = await useMyFetch(`/reports/${props.report_id}/context/compact`, {
            method: 'POST',
            body: JSON.stringify(args || {}),
        })
        const errorValue = (response as any)?.error?.value
        if (errorValue) {
            const status = errorValue?.statusCode || errorValue?.status || errorValue?.response?.status
            if (status === 409) {
                // The server still sees a run: either the next queued prompt
                // started, or the run that just ended is still wrapping up
                // server-side. Stay pending and retry — on the next idle
                // transition, and on a backoff while the composer is idle.
                pendingCompact.value = { command: 'compact', args }
                setCompactStatus('pending')
                scheduleCompactRetry()
                return
            }
            throw errorValue
        }
        compactRetryAttempt = 0
        const result = (response as any)?.data?.value
        if (result?.status === 'compacted') {
            // Tell the page so the transcript's watermark-anchored divider
            // moves with the manual compaction, not just on reload.
            emit('contextCompacted', result)
            await refreshContextEstimate(true)
            const after = contextEstimate.value?.prompt_tokens ?? null
            const turns = result.compacted_turns || 0
            const message = (before != null && after != null && after < before)
                ? t('prompt.slash.compact.doneContext', { turns, before: formatTokenCountShort(before), after: formatTokenCountShort(after) })
                : t('prompt.slash.compact.doneHistory', {
                    turns,
                    before: formatTokenCountShort(result.history_tokens_before),
                    after: formatTokenCountShort(result.history_tokens_after),
                })
            setCompactStatus('done', message, !!result.degraded)
        } else if (result?.status === 'already_running') {
            setCompactStatus('nothing', t('prompt.slash.compact.alreadyRunning'))
        } else {
            setCompactStatus('nothing', t('prompt.compactNothing'))
            await refreshContextEstimate(true)
        }
    } catch (err: any) {
        console.error('Failed to compact context:', err)
        const detail = err?.data?.detail || err?.message || ''
        setCompactStatus('error', t('prompt.slash.compact.failed'))
        toast.add({ title: t('prompt.slash.compact.failed'), description: detail || undefined, color: 'red' })
    } finally {
        isCompacting.value = false
    }
}

// ── /clear ──────────────────────────────────────────────────────────────
// A fresh agent context: earlier turns stay in the transcript behind a
// "Context cleared" divider, but the agent no longer sees them. No LLM call.
// Idle-only like /compact, and deferred the same way while a run streams.
async function clearContext() {
    if (!props.report_id) return
    if (isCompacting.value) {
        // A /compact (or another /clear) is mid-request. Dropping the command
        // here left the user believing the context was cleared: hold it, it
        // fires when that request settles (see the isCompacting watcher).
        pendingCompact.value = { command: 'clear' }
        return
    }
    if (props.latestInProgressCompletion) {
        pendingCompact.value = { command: 'clear' }
        setCompactStatus('pending', undefined, false, 'clear')
        return
    }
    isCompacting.value = true
    setCompactStatus('running', undefined, false, 'clear')
    try {
        const response = await useMyFetch(`/reports/${props.report_id}/context/clear`, { method: 'POST' })
        const errorValue = (response as any)?.error?.value
        if (errorValue) {
            const status = errorValue?.statusCode || errorValue?.status || errorValue?.response?.status
            if (status === 409) {
                pendingCompact.value = { command: 'clear' }
                setCompactStatus('pending', undefined, false, 'clear')
                scheduleCompactRetry()
                return
            }
            throw errorValue
        }
        compactRetryAttempt = 0
        const result = (response as any)?.data?.value
        if (result?.status === 'cleared') {
            // The page draws the divider and drops the compaction divider.
            emit('contextCleared', result)
            setCompactStatus('done', t('prompt.slash.clear.done'), false, 'clear')
        } else {
            setCompactStatus('nothing', t('prompt.slash.clear.nothing'), false, 'clear')
        }
        await refreshContextEstimate(true)
    } catch (err: any) {
        console.error('Failed to clear context:', err)
        const detail = err?.data?.detail || err?.message || ''
        setCompactStatus('error', t('prompt.slash.clear.failed'), false, 'clear')
        toast.add({ title: t('prompt.slash.clear.failed'), description: detail || undefined, color: 'red' })
    } finally {
        isCompacting.value = false
    }
}

// Fire a deferred /compact or /clear once the run that blocked it is over.
let compactRetryTimer: ReturnType<typeof setTimeout> | null = null
let compactRetryAttempt = 0
const COMPACT_RETRY_MAX = 8

function firePendingCompact() {
    if (props.latestInProgressCompletion || !pendingCompact.value || isCompacting.value) return
    const action = pendingCompact.value
    pendingCompact.value = null
    if (action.command === 'clear') clearContext()
    else compactContext(action.args)
}

function scheduleCompactRetry() {
    if (compactRetryTimer) clearTimeout(compactRetryTimer)
    if (compactRetryAttempt >= COMPACT_RETRY_MAX) {
        compactRetryAttempt = 0
        const command = pendingCompact.value?.command || 'compact'
        pendingCompact.value = null
        setCompactStatus('error', t(command === 'clear' ? 'prompt.slash.clear.failed' : 'prompt.slash.compact.failed'), false, command)
        return
    }
    const delay = Math.min(1500 * Math.pow(1.6, compactRetryAttempt), 15000)
    compactRetryAttempt++
    compactRetryTimer = setTimeout(() => { compactRetryTimer = null; firePendingCompact() }, delay)
}

watch(() => props.latestInProgressCompletion, (running) => {
    if (running || !pendingCompact.value) return
    compactRetryAttempt = 0
    // Give the server a beat to mark the execution finished.
    if (compactRetryTimer) clearTimeout(compactRetryTimer)
    compactRetryTimer = setTimeout(() => { compactRetryTimer = null; firePendingCompact() }, 800)
})

// A command held behind another context request runs as soon as that request
// settles. Not when a retry is already scheduled (409 backoff) — that timer
// owns the pending command.
watch(isCompacting, (busy) => {
    if (busy || !pendingCompact.value || compactRetryTimer) return
    firePendingCompact()
})

function runSlashCommand(cmd: ParsedSlashCommand) {
    if (cmd.name === 'compact') {
        text.value = ''
        compactContext(parseCompactArgs(cmd.args))
    } else if (cmd.name === 'clear') {
        text.value = ''
        clearContext()
    }
}

// Slash menu: suggests commands while the first word is being typed.
const slashIndex = ref(0)
const slashMenuDismissed = ref(false)
const slashMatches = computed<SlashCommandDef[]>(() => (props.report_id ? matchingSlashCommands(text.value) : []))
const slashMenuOpen = computed(() => slashMatches.value.length > 0 && !slashMenuDismissed.value)
watch(text, (v) => {
    if (!v || !v.trimStart().startsWith('/')) slashMenuDismissed.value = false
    slashIndex.value = 0
})

function placeCaretAtEnd() {
    nextTick(() => {
        const el = composerInputAreaRef.value?.querySelector('[contenteditable="true"]') as HTMLElement | null
        if (!el) return
        el.focus()
        const range = document.createRange()
        range.selectNodeContents(el)
        range.collapse(false)
        const sel = window.getSelection()
        sel?.removeAllRanges()
        sel?.addRange(range)
    })
}

function applySlashCommand(cmd: SlashCommandDef) {
    text.value = `/${cmd.name} `
    slashMenuDismissed.value = true
    placeCaretAtEnd()
}

function onComposerKeydown(e: KeyboardEvent) {
    if (!slashMenuOpen.value) return
    const total = slashMatches.value.length
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault(); e.stopPropagation()
        slashIndex.value = (slashIndex.value + (e.key === 'ArrowDown' ? 1 : total - 1)) % total
        return
    }
    if (e.key === 'Escape') {
        e.preventDefault(); e.stopPropagation()
        slashMenuDismissed.value = true
        return
    }
    if (e.key === 'Tab' || (e.key === 'Enter' && !e.shiftKey)) {
        const cmd = slashMatches.value[slashIndex.value]
        const typed = text.value.trim().slice(1).toLowerCase()
        // Enter on a fully typed command runs it; otherwise complete it first.
        if (cmd && (e.key === 'Tab' || typed !== cmd.name)) {
            e.preventDefault(); e.stopPropagation()
            applySlashCommand(cmd)
        }
    }
}

function selectModel(modelId: string) {
    selectedModel.value = modelId
    persistModel()
}

// ── Harness ────────────────────────────────────────────────────────────────
// The pick is stored on the conversation (report.harness_id), so every turn
// uses it without the payload carrying it. Before a report exists it is held
// here and sent with the report's creation.
const selectedHarness = ref<string>(props.initialHarness || '')
watch(() => props.initialHarness, (v) => { selectedHarness.value = v || '' })
const harnessAgentIds = computed<string[]>(() => (selectedDataSources.value || []).map((ds: any) => String(ds.id)))

async function persistHarness(harnessId: string) {
    if (!props.report_id || !props.persistSelection) return
    try {
        const { error } = await useMyFetch(`/reports/${props.report_id}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ harness_id: harnessId || '' })
        })
        if (error.value) throw error.value
    } catch (e) {
        console.error('Failed to persist harness:', e)
    }
}

async function persistModel() {
    // Persist the report-level LLM override. Only for real reports, not the
    // landing page (report_id is empty there). Sends the backend model id;
    // resolution precedence at run time is
    // prompt.model_id > report.model_id > user default > org default.
    if (!props.report_id || !props.persistSelection) return
    try {
        await useMyFetch(`/reports/${props.report_id}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ model_id: modelIdForPayload.value || '' })
        })
        // Surface the resulting llm_changed session-event strip (no websocket).
        window.dispatchEvent(new CustomEvent('report:mutated', { detail: { reportId: props.report_id, kind: 'model' } }))
    } catch (e) {
        console.error('Failed to persist model:', e)
    }
}

function selectEffort(effort: string | null) {
    selectedEffort.value = effort
    persistEffort()
}

async function persistEffort() {
    // Stored beside the report's model override; "" clears back to Default.
    if (!props.report_id || !props.persistSelection) return
    try {
        await useMyFetch(`/reports/${props.report_id}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ reasoning_effort: selectedEffort.value || '' })
        })
    } catch (e) {
        console.error('Failed to persist reasoning effort:', e)
    }
}

async function persistMode() {
    // Only persist for reports, not landing page
    if (!props.report_id) return
    try {
        await useMyFetch(`/reports/${props.report_id}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ mode: mode.value })
        })
    } catch (e) {
        console.error('Failed to persist mode:', e)
    }
}

function selectMode(m: 'chat' | 'training') {
    mode.value = m
    emit('update:mode', m)
    persistMode()
}

function handleMentionsUpdate(mentions: any[]) {
    inlineMentions.value = mentions
}

// Only count successfully uploaded files for submit eligibility
const successfullyUploadedFiles = computed(() => {
    return uploadedFiles.value.filter(f => f.status === 'uploaded')
})

const hasFilesUploading = computed(() => {
    return uploadedFiles.value.some(f => f.status === 'processing')
})

// What the selector says this user can pick. Under Auto nothing is selected —
// the backend resolves the scope per run — so "can this prompt go anywhere?"
// has to ask whether any agent is reachable, not whether one was pinned.
// Without this, choosing Auto would disable the send button.
const availableDataSources = ref<any[]>([])
function onAvailableDataSources(val: any[]) {
    availableDataSources.value = val || []
    emit('update:availableDataSources', val)
}

const hasDataSourceOrFile = computed(() => {
    // Inside the Excel add-in the live workbook itself is the data source —
    // the excel read/write tools need no connected agent, so don't block a
    // fresh workspace from asking about its own spreadsheet.
    return isExcel.value
        || folderScope.value.length > 0
        || selectedDataSources.value.length > 0
        || availableDataSources.value.length > 0
        || successfullyUploadedFiles.value.length > 0
        // A workspace with no data yet can still ask Training for a demo dataset.
        || (mode.value === 'training' && isDemoDataEnabled.value)
})

// Note: a running completion no longer blocks submission — submit() routes
// the prompt to the queue instead.
const canSubmit = computed(() => {
    if (props.report_id && parseSlashCommand(text.value)) return !isHydratingDataSources.value
    return text.value.trim().length > 0
        && !isHydratingDataSources.value
        && !hasFilesUploading.value  // Don't allow submit while files are uploading
        && !!selectedModel.value
        && hasDataSourceOrFile.value
})

const submitTooltip = computed(() => {
    if (!selectedModel.value && !hasDataSourceOrFile.value) {
        return t('prompt.connectLLMAndData')
    }
    if (!selectedModel.value) {
        return t('prompt.connectLLM')
    }
    if (!hasDataSourceOrFile.value) {
        return t('prompt.connectDataOrFile')
    }
    if (hasFilesUploading.value) {
        return t('prompt.waitingForFiles')
    }
    if (!text.value.trim()) {
        return t('prompt.enterMessage')
    }
    return ''
})

const mentionFolders = ref<{id:string, path:string}[]>([])

function buildSubmitPayload() {
    // Excel selection is delivered via prompt.platform_context on the parent
    // submit path (see onSubmitCompletion). It is intentionally NOT prepended
    // to the user-visible text here.

    // Organize inline mentions by type
    const mentionsByType = {
        data_sources: inlineMentions.value.filter(m => m.type === 'data_source'),
        tables: inlineMentions.value.filter(m => m.type === 'datasource_table'),
        files: inlineMentions.value.filter(m => m.type === 'file'),
        entities: inlineMentions.value.filter(m => m.type === 'entity'),
        instructions: inlineMentions.value.filter(m => m.type === 'instruction')
    }
    const folderMentions = inlineMentions.value.filter(m => m.type === 'folder')
    const foldersGroup = folderMentions.length ? [{name: 'FOLDERS', items: folderMentions}] : []
    // Get image files that have been successfully uploaded (for immediate display in chat)
    const imageFiles = successfullyUploadedFiles.value
        .filter(f => isImageFile(f))
        .map(f => ({ id: f.id, filename: f.filename, content_type: f.content_type }))

    return {
        text: text.value,
        mentions: [
            ...foldersGroup,
            { name: 'DATA SOURCES', items: mentionsByType.data_sources },
            { name: 'TABLES', items: mentionsByType.tables },
            { name: 'FILES', items: mentionsByType.files },
            { name: 'ENTITIES', items: mentionsByType.entities },
            { name: 'INSTRUCTIONS', items: mentionsByType.instructions }
        ],
        mode: mode.value,                 // 'chat' | 'training'
        model_id: modelIdForPayload.value,    // backend model id ('auto' → null → router engages)
        // The pick travels with the prompt too, so whatever stores the prompt
        // (a schedule, an automation) keeps the harness it was composed with.
        harness_id: selectedHarness.value || null,
        reasoning_effort: selectedEffort.value,  // null = Default
        permission_mode: permissionMode.value,   // null = the org default
        files: imageFiles                 // image files for immediate display in chat
    }
}

// ── Voice input ─────────────────────────────────────────────────────────────
// One press of the microphone is one "take". Whatever the user had typed
// before pressing it is kept as a prefix; the live transcript (interim words
// included) is appended after it so the text updates while they speak. A
// second press, or the browser ending the session, settles the take; the
// user still presses Send themselves — nothing is auto-submitted.
const voiceBaseText = ref('')
const {
    isSupported: isVoiceSupported,
    isListening,
    start: startVoiceInput,
    stop: stopVoiceInput,
    abort: abortVoiceInput,
} = useSpeechToText({
    lang: () => speechLangForLocale(locale.value),
    onTranscript: (transcript) => {
        const base = voiceBaseText.value
        text.value = base && transcript ? `${base} ${transcript}` : (base || transcript)
    },
    onError: (code) => {
        const key = code === 'not-allowed' ? 'permissionDenied'
            : code === 'no-speech' ? 'noSpeech'
            : code === 'audio-capture' ? 'noMicrophone'
            : code === 'network' ? 'network'
            : 'failed'
        toast.add({ title: t(`prompt.voiceInput.errors.${key}`), color: code === 'no-speech' ? 'orange' : 'red' })
    },
})
const showVoiceInput = computed(() => isVoiceInputEnabled.value && isVoiceSupported.value)

function toggleVoiceInput() {
    if (isListening.value) {
        stopVoiceInput()
        return
    }
    voiceBaseText.value = text.value.trim()
    startVoiceInput()
}

async function submit() {
    // Composer commands run here and never reach the agent.
    const slash = props.report_id ? parseSlashCommand(text.value) : null
    if (slash) {
        runSlashCommand(slash)
        return
    }
    if (!canSubmit.value || isSubmitting.value) return
    if (props.report_id && dataSourceSelectorRef.value && !await dataSourceSelectorRef.value.settleScope()) return
    if (isSubmitting.value || !canSubmit.value) return
    if (isListening.value) abortVoiceInput()

    // A permission-mode switch still being saved, or a stored mode that is
    // not known for sure: the run reads the stored mode, so wait for it; if
    // that failed or changed the chip (a toast says so) send nothing.
    if (props.report_id && (permissionSaveLoop || unconfirmedPermissionSave || storedPermissionModeUnknown.value)) {
        isSubmitting.value = true
        let saved = false
        try {
            saved = await permissionModeSettled()
        } finally {
            isSubmitting.value = false
        }
        if (!saved || !canSubmit.value) return
    }

    // A completion is running: Enter/arrow adds the prompt to the queue
    // instead of starting (or clobbering) a run.
    if (props.latestInProgressCompletion && props.report_id) {
        emit('queueCompletion', buildSubmitPayload())
        text.value = ''
        fileUploadRef.value?.clearImages?.()
        return
    }

    isSubmitting.value = true
    const payload = buildSubmitPayload()
    if (props.report_id) {
        // In-report behavior: emit to parent stream
        emit('submitCompletion', payload)
        text.value = ''
        // Clear images from prompt area - they're now part of the message
        // Backend will delete them after completion
        fileUploadRef.value?.clearImages?.()
    } else {
        // Landing page behavior: create a new report
        createReport()
    }
}

function onFilesUploaded(files: any[]) {
    const prevPersisted = uploadedFiles.value.filter((f: any) => f?.id).length
    uploadedFiles.value = files || []
    // A report-scoped upload/removal emits a silent session event server-side;
    // tell the parent so it can reload the timeline and surface the strip
    // (we don't rely on the websocket for this).
    const nowPersisted = uploadedFiles.value.filter((f: any) => f?.id).length
    if (props.report_id && nowPersisted !== prevPersisted) {
        emit('filesChanged')
    }
}

// Cap inline chips to one row's worth; the rest live behind a "+N more"
// chip that opens the files modal. Images sort first to match display order,
// so the hidden tail is always the last chips visually.
const MAX_INLINE_FILES = 2
const orderedInlineFiles = computed(() => {
    const files = uploadedFiles.value
    return [...files.filter(f => isImageFile(f)), ...files.filter(f => !isImageFile(f))]
})
const visibleInlineFiles = computed(() => orderedInlineFiles.value.slice(0, MAX_INLINE_FILES))
const hiddenInlineFileCount = computed(() => Math.max(0, orderedInlineFiles.value.length - MAX_INLINE_FILES))

function openFilesModal() {
    fileUploadRef.value?.open?.()
}

// Helper to check if a file is an image
function isImageFile(file: any): boolean {
    const contentType = file.content_type || file.type || ''
    return contentType.startsWith('image/')
}

// Remove a file from the inline display
function removeInlineFile(file: any) {
    fileUploadRef.value?.removeFile?.(file)
}

// Get local blob URL for image preview while uploading
const localImageUrls = new Map<string, string>()
function getLocalImageUrl(file: any): string {
    if (!file.file) return ''
    const key = file.id || file.filename
    if (localImageUrls.has(key)) {
        return localImageUrls.get(key)!
    }
    const url = URL.createObjectURL(file.file)
    localImageUrls.set(key, url)
    return url
}

// Drag & drop handlers for file upload
function handleDragEnter(e: DragEvent) {
    e.preventDefault()
    dragCounter++
    if (e.dataTransfer?.types.includes('Files')) {
        isDraggingFiles.value = true
    }
}

function handleDragLeave(e: DragEvent) {
    e.preventDefault()
    dragCounter--
    if (dragCounter === 0) {
        isDraggingFiles.value = false
    }
}

function handleDragOver(e: DragEvent) {
    e.preventDefault()
}

function handleDrop(e: DragEvent) {
    e.preventDefault()
    dragCounter = 0
    isDraggingFiles.value = false

    const files = e.dataTransfer?.files
    if (files && files.length > 0) {
        fileUploadRef.value?.uploadFiles?.(files)
    }
}

// Paste handler for images (Cmd+V / Ctrl+V)
function handlePaste(e: ClipboardEvent) {
    const items = e.clipboardData?.items
    if (!items) return

    const imageFiles: File[] = []
    for (const item of items) {
        if (item.type.startsWith('image/')) {
            const file = item.getAsFile()
            if (file) imageFiles.push(file)
        }
    }

    if (imageFiles.length > 0) {
        e.preventDefault()  // Don't paste as text
        fileUploadRef.value?.uploadFiles?.(imageFiles)
    }
    // If no images, let normal text paste happen
}

const fileUploadRef = ref<any | null>(null)
const instructionsListModalRef = ref<any | null>(null)
const imagePreviewModalRef = ref<InstanceType<typeof ImagePreviewModal> | null>(null)

const instance = getCurrentInstance()

function openInstructions() {
    if (instance?.vnode.props?.onOpenInstructions) {
        emit('openInstructions')
    } else {
        const dataSourceIds = selectedDataSources.value.map((ds: any) => ds.id)
        instructionsListModalRef.value?.openModal?.(dataSourceIds)
    }
}

function openImagePreview(file: any) {
    if (file.id) {
        imagePreviewModalRef.value?.open(file)
    }
}

// Escape closes what is open first; it stops the run only when nothing is.
// Overlays may close before the event reaches the window, so what is open is
// read on the way down (capture) and acted on once they had their say.
let escapeHasOverlay = false
function noteOverlays(e: KeyboardEvent) {
    if (e.key === 'Escape') escapeHasOverlay = isOverlayOpen()
}

function handleEscKey(e: KeyboardEvent) {
    if (e.key !== 'Escape' || e.isComposing || e.defaultPrevented || escapeHasOverlay) return
    if (props.latestInProgressCompletion && !props.isStopping) {
        e.preventDefault()
        emit('stopGeneration')
    }
}

// Handle prompt prefill event from other components (e.g., ArtifactFrame)
function handlePromptPrefill(event: Event) {
    const detail = (event as CustomEvent).detail
    if (detail?.text) {
        // An action elsewhere (Fix Error, Polish, Generate dashboard, a Clarify
        // answer) borrows the box to send its own prompt; whatever the user
        // was typing comes back once that prompt is on its way.
        const draft = text.value
        text.value = detail.text
        // Auto-submit if requested (after a brief delay to ensure text is set)
        if (detail.autoSubmit) {
            setTimeout(async () => {
                if (!canSubmit.value) return
                await submit()
                // submit() empties the box once the prompt is sent or queued;
                // a box that still holds it means it did not go out.
                if (draft.trim() && !text.value) text.value = draft
            }, 50)
        }
    }
}

onMounted(async () => {
    // Listen for prompt prefill events
    window.addEventListener('prompt:prefill', handlePromptPrefill)
    window.addEventListener('default-model:changed', onDefaultModelChanged)
    window.addEventListener('keydown', noteOverlays, true)
    window.addEventListener('keydown', handleEscKey)

    await loadModels()
    await refreshContextEstimate(false)
    if (props.report_id) {
        const shouldShowSpinner = selectedDataSources.value.length === 0
        await hydrateReportDataSources(props.report_id, { showSpinner: shouldShowSpinner })
        if (!shouldShowSpinner) {
            isHydratingDataSources.value = false
        }
    } else {
        isHydratingDataSources.value = false
    }
    // Compact mode: if the prompt box itself is narrow, hide the mode/model
    // labels (icon-only) so the bottom toolbar can't overflow. Measure THIS
    // component's own root — a bare document.querySelector('.flex-shrink-0')
    // returns the first such element in the whole page (e.g. a wide header
    // container), which on mobile reports left isCompactPrompt false and pushed
    // the send button outside the box.
    const root = rootRef.value
    if (root) {
        compactRO = new ResizeObserver(() => {
            const w = root.clientWidth || 0
            toolbarWidth.value = w
        })
        compactRO.observe(root)
    }
})

onBeforeUnmount(() => {
    window.removeEventListener('prompt:prefill', handlePromptPrefill)
    window.removeEventListener('default-model:changed', onDefaultModelChanged)
    window.removeEventListener('keydown', noteOverlays, true)
    window.removeEventListener('keydown', handleEscKey)
    if (compactRO) { compactRO.disconnect(); compactRO = null }
    closeMore()
})

watch(() => props.report_id, async (newId, oldId) => {
    if (newId !== oldId) {
        selectedDataSources.value = [...(props.initialSelectedDataSources || [])]
        hasBootstrappedFromInitial.value = selectedDataSources.value.length > 0
        const shouldShowSpinner = selectedDataSources.value.length === 0
        await hydrateReportDataSources(newId, { showSpinner: shouldShowSpinner })
        if (!shouldShowSpinner) {
            isHydratingDataSources.value = false
        }
        if (props.showContextIndicator && newId) {
            hasRequestedContextEstimate.value = false
            await refreshContextEstimate(false)
        }
    }
})

watch(() => props.showContextIndicator, async (newVal, oldVal) => {
    if (!newVal) {
        hasRequestedContextEstimate.value = false
        return
    }
    await refreshContextEstimate(false)
})

watch(() => props.latestInProgressCompletion, (newVal, oldVal) => {
    if (newVal) {
        isSubmitting.value = false
    }
    if (oldVal && !newVal) {
        markQuotaStale()
    }
})

watch(isUsagePopoverOpen, async (isOpen) => {
    if (!isOpen || !quotaEnabled.value) return
    isRefreshingQuota.value = true
    try {
        await refreshQuotaIfStale({ maxAgeMs: 60_000 })
    } finally {
        isRefreshingQuota.value = false
    }
})

watch(selectedModel, async (newModel, oldModel) => {
    if (!props.showContextIndicator) return
    hasRequestedContextEstimate.value = false
    await refreshContextEstimate(true)
})

defineExpose({
    refreshContextEstimate: () => refreshContextEstimate(true),
    // Refresh files list after completion (when backend deletes images)
    refreshFiles: () => fileUploadRef.value?.refresh?.(),
    // Expose current state for external save (e.g. ScheduledPromptModal)
    getText: () => text.value,
    // The draft page picks a dashboard before any prompt is sent: the same
    // report a send would create, with no message in it.
    createEmptyReport: () => postReport(buildSubmitPayload()),
    getMode: () => mode.value,
    // Return the payload-ready model id: the 'auto' sentinel maps to null so
    // the backend router engages. Returning the raw sentinel makes callers
    // (triggers, saved/scheduled prompts) POST model_id='auto', which the
    // server rejects with "Model not found".
    getModel: () => modelIdForPayload.value,
    // Reasoning level paired with the model (null = Default).
    getEffort: () => selectedEffort.value,
    getMentions: () => inlineMentions.value,
    getFolderIds: () => [...folderScope.value],
    getDataSources: () => selectedDataSources.value,
    // Toggle one agent through the selector itself, so an external picker gets
    // the same auto-mode handling and report persistence as the dropdown rows.
    chooseAuto: () => dataSourceSelectorRef.value?.toggleAutoMode(),
    chooseFolder: (id: string) => dataSourceSelectorRef.value?.chooseFolder(id),
    toggleDataSource: (ds: any) => dataSourceSelectorRef.value?.toggleDataSource?.(ds),
    getProject: () => currentProject.value?.id || null,
    // Rerun (a control outside the box) passes the send button's gates, minus
    // the text check: nothing uploading, a usable model, a settled agent scope.
    // Returns null when the prompt can't be sent now, else the model to send:
    // the earlier turn's model while this user can still pick it, otherwise
    // the box's current choice (an explicit model id has no server fallback).
    prepareRerun: async (modelId?: string | null): Promise<{ model_id: string | null } | null> => {
        if (isSubmitting.value || isHydratingDataSources.value || hasFilesUploading.value
            || !selectedModel.value || !hasDataSourceOrFile.value) return null
        if (props.report_id && dataSourceSelectorRef.value && !await dataSourceSelectorRef.value.settleScope()) return null
        // A mode switch still being saved: the run reads the stored mode.
        if (!await permissionModeSettled()) return null
        if (!modelId) return { model_id: null }
        const known = models.value.some(m => String(m.id) === String(modelId))
        return { model_id: known ? modelId : modelIdForPayload.value }
    },
    // A control outside the box that sends a prompt itself (starter and
    // follow-up questions) waits for a mode switch still being saved; false
    // if that save failed (its toast says so): send nothing then.
    permissionModeSettled,
    // Send a prompt on behalf of a control outside the box (the empty state's
    // starter questions), through the same gating as the send button.
    submitPrompt: async (value: string) => {
        text.value = value
        await nextTick()
        submit()
    },
})

// Keep local text in sync with parent-provided content (landing page)
watch(() => props.textareaContent, (newVal) => {
    if (typeof newVal === 'string' && newVal !== text.value) {
        text.value = newVal
    }
}, { immediate: true })

// Keep mode in sync with initialMode prop (from report data)
watch(() => props.initialMode, (newVal) => {
    if (newVal && newVal !== mode.value) {
        mode.value = newVal
    }
}, { immediate: true })

// Adopt the report's saved permission mode when it arrives (hydrate only, never
// persist back).
watch(() => props.initialPermissionMode, (v) => {
    const next = asPermissionMode(v)
    confirmedPermissionMode = next
    if (next !== permissionMode.value) permissionMode.value = next
})

// Adopt the report's saved reasoning level when it arrives (same rule as the
// model below: hydrate the ref directly so it never persists back).
watch(() => props.initialEffort, (v) => {
    const next = v || null
    if (next !== selectedEffort.value) selectedEffort.value = next
})

// Adopt the report's saved model when it arrives (report data often loads
// after loadModels() has already picked a user/org default). Only apply a
// known, enabled model; ignore a stale/absent id so a deleted or restricted
// report model degrades to the default the selector already holds. Sets the
// ref directly (not selectModel) so hydrating from the report never triggers
// a persist back.
watch([() => props.initialModel, models], ([newModel, list]) => {
    if (!newModel) return
    if (newModel === selectedModel.value) return
    if (Array.isArray(list) && list.find((m: any) => m.id === newModel)) {
        selectedModel.value = newModel
    } else if (list?.length && requestedModel !== newModel) {
        // The report arrived after the list: ask again, naming its model.
        void loadModels()
    }
}, { immediate: true })

const router = useRouter()

// The new report's row, from everything picked in the box. Throws a readable message.
async function postReport(payload: ReturnType<typeof buildSubmitPayload>) {
    // Project context comes from the route (a project page, or the draft
    // page's ?project=), and the picker overrides it once the user has
    // touched it — including a deliberate "No project", which has to clear
    // the inherited id rather than fall back to it.
    const body: Record<string, any> = {
        title: 'untitled report',
        files: successfullyUploadedFiles.value?.map((file: any) => file.id) || [],
        // Persist the picker's mode on the report itself. The query
        // param below only shapes the FIRST completion; without this
        // the report loads as chat and the picker snaps back.
        mode: payload.mode,
        ...newReportPayload(selectedDataSources.value?.map((ds: any) => String(ds.id)) || []),
        ...(folderScope.value.length ? {agent_folder_ids: folderScope.value, data_sources: selectedDataSources.value.map(ds => ds.id)} : {}),
        ...(selectedHarness.value ? { harness_id: selectedHarness.value } : {})
    }
    // And the model, for exactly the same reason the mode is here: the query
    // param steers the first completion only, so without this the report row
    // keeps a null override and the picker snaps back to the user/org default
    // as soon as we navigate. Auto is null — no override to store, the
    // backend router resolves it per run — so omit the key entirely rather
    // than sending an empty string, which is the update route's "clear it"
    // sentinel and means nothing on create.
    if (props.broadcastDelivery?.id) body.broadcast_delivery_id = props.broadcastDelivery.id
    if (payload.model_id) body.model_id = payload.model_id
    if (payload.reasoning_effort) body.reasoning_effort = payload.reasoning_effort
    if (payload.permission_mode) body.permission_mode = payload.permission_mode
    if (projectExplicitlyPicked.value) {
        if (currentProject.value?.id) body.project_id = currentProject.value.id
        else delete body.project_id
    }
    const response = await useMyFetch('/reports', {
        method: 'POST',
        body: JSON.stringify(body)
    })
    const err = (response as any)?.error?.value
    if (err) {
        // FastAPI's `detail` is a string for our own HTTPExceptions but a
        // list of objects for a validation error — only show the readable
        // kind, otherwise the toast would read "[object Object]".
        const detail = err?.data?.detail
        throw new Error(
            (typeof detail === 'string' && detail)
            || err?.message
            || t('prompt.createReportFailed')
        )
    }
    const data = (response as any)?.data?.value as any
    if (!data?.id) throw new Error(t('prompt.createReportFailed'))
    return data
}

async function createReport() {
    try {
        if (!text.value.trim()) {
            isSubmitting.value = false
            return
        }
        // One payload, same as an in-report send. This used to be hand-rolled a
        // second time here and drifted from buildSubmitPayload — that is how the
        // model pick came to be dropped on create while mode was persisted.
        const payload = buildSubmitPayload()
        // Let the draft page show the prompt right away; creating the report
        // and opening it takes a few round-trips before the answer streams.
        emit('reportCreating', { text: payload.text, mentions: payload.mentions, files: payload.files })
        const data = await postReport(payload)
        // The create response is the same ReportSchema the report page loads,
        // so hand it over: the page can draw the conversation at once instead
        // of a "Loading report" spinner while it fetches the row again.
        useState<any>('bow.createdReport').value = data
        router.push({
            path: `/reports/${data.id}`,
            query: {
                new_message: payload.text,
                mode: payload.mode,
                // Map the 'auto' sentinel back to '' (→ null on the report page)
                // so the backend router engages; sending the raw 'auto' string
                // is not a real model id and 400s the first completion.
                model_id: payload.model_id || '',
                reasoning_effort: payload.reasoning_effort || '',
                mentions: encodeURIComponent(JSON.stringify(payload.mentions)),
                // Attached images, so the first user bubble renders its chips
                // the way every later turn does. They are already on the
                // report (body.files above); this is display only.
                ...(payload.files?.length
                    ? { files: encodeURIComponent(JSON.stringify(payload.files)) }
                    : {})
            }
        })
        text.value = ''
    } catch (error: any) {
        console.error('Failed to create report:', error)
        // The draft page has no other channel for this. Without it a rejected
        // create (the training-mode gate, project access, a model the user may
        // not use) just re-arms the send button and shows nothing at all.
        toast.add({ title: error?.message || t('prompt.createReportFailed'), color: 'red' })
        isSubmitting.value = false
        emit('reportCreateFailed')
    }
}

// Refresh the agent selection when a tool mutates report.data_sources mid-run
// (e.g. an approved set_report_agents expansion) so DataSourceSelector shows
// the newly added agent immediately. Re-hydrating after our own persists is a
// harmless no-op (state already matches).
function onReportAgentsMutated(ev: any) {
    const kind = ev?.detail?.kind
    if ((kind === 'data_sources' || kind === 'agent_focus') && props.report_id) {
        hydrateReportDataSources(props.report_id, { showSpinner: false })
    }
}
onMounted(() => window.addEventListener('report:mutated', onReportAgentsMutated as EventListener))
onBeforeUnmount(() => window.removeEventListener('report:mutated', onReportAgentsMutated as EventListener))
</script>

<style scoped>
.placeholder-gray-400::placeholder { color: #9ca3af; }

.thinking-fade-enter-active, .thinking-fade-leave-active { transition: opacity 0.2s ease, transform 0.2s ease; }
.thinking-fade-enter-from, .thinking-fade-leave-to { opacity: 0; transform: translateY(2px); }
</style>
