<template>
    <UModal v-model="isOpen" :ui="{ width: modalWidth }">
        <UCard :ui="{ body: { padding: 'px-5 py-4 sm:p-5' }, header: { padding: 'px-5 py-3 sm:px-5 sm:py-3' }, footer: { padding: 'px-5 py-3 sm:px-5 sm:py-3' } }">
            <template #header>
                <div class="flex items-center justify-between">
                    <div class="min-w-0">
                        <h3 class="text-sm font-semibold text-gray-900 dark:text-white">
                            {{ viewMode ? $t('scheduledPrompt.viewTitle') : (isEditing ? $t('scheduledPrompt.editTitle') : $t('scheduledPrompt.newTitle')) }}
                        </h3>
                        <NuxtLink
                            v-if="isEditing && reportId"
                            :to="`/reports/${reportId}`"
                            class="mt-0.5 inline-flex items-center gap-1 text-2xs text-blue-500 hover:text-blue-600"
                            @click="isOpen = false"
                        >
                            <Icon name="heroicons:chat-bubble-left-right" class="w-3 h-3" />
                            {{ reportTitle }}
                        </NuxtLink>
                    </div>
                    <UButton color="gray" variant="ghost" icon="i-heroicons-x-mark-20-solid" size="xs" @click="isOpen = false" />
                </div>
            </template>

            <!-- Two columns while viewing: the task on the left, its history and
                 provenance on the right. Editing collapses to one column so the
                 prompt box keeps its full width. -->
            <div :class="viewMode ? 'grid grid-cols-1 md:grid-cols-5 gap-5' : ''">
            <div :class="viewMode ? 'md:col-span-3 min-w-0' : ''">

            <!-- ── Read-only summary ─────────────────────────────────────── -->
            <template v-if="viewMode">
                <div class="text-sm font-medium text-gray-900 dark:text-white" data-testid="view-title">
                    {{ taskTitle || $t('scheduled.untitledTask') }}
                </div>
                <div class="prompt-markdown mt-2 max-h-[50vh] overflow-y-auto rounded-lg border border-gray-100 dark:border-gray-800 bg-gray-50/60 dark:bg-gray-900/40 px-3 py-2 text-sm text-gray-700 dark:text-gray-300" dir="auto" data-testid="view-prompt">
                    <MarkdownRender v-if="promptText" :content="promptText" :final="true" :typewriter="false" :render-code-blocks-as-pre="true" />
                    <span v-else>{{ $t('scheduled.untitledTask') }}</span>
                </div>

                <dl class="mt-4 space-y-2.5">
                    <div class="flex items-start gap-2">
                        <dt class="w-24 shrink-0 text-xs text-ink-muted">{{ $t('scheduledPrompt.schedule') }}</dt>
                        <dd class="text-xs text-gray-700 dark:text-gray-300">{{ getCronLabel(props.scheduledPrompt?.cron_schedule, props.scheduledPrompt?.run_once_at) }}</dd>
                    </div>
                    <div class="flex items-start gap-2">
                        <dt class="w-24 shrink-0 text-xs text-ink-muted">{{ $t('scheduledPrompt.agents') }}</dt>
                        <dd class="text-xs text-gray-700 dark:text-gray-300" data-testid="view-agents">
                            <span v-if="viewAgents.length">{{ viewAgents.map((a) => a.name).join(', ') }}</span>
                            <span v-else class="text-ink-muted">{{ $t('scheduledPrompt.noAgents') }}</span>
                            <span
                                v-if="!hasOwnAgents"
                                class="block text-ink-muted"
                                data-testid="view-agents-inherited"
                            >{{ $t('scheduledPrompt.agentsFromReport') }}</span>
                        </dd>
                    </div>
                    <div v-if="viewAttachedFiles.length || viewGeneratedCount" class="flex items-start gap-2">
                        <dt class="w-24 shrink-0 text-xs text-ink-muted">{{ $t('scheduledPrompt.files') }}</dt>
                        <dd class="text-xs text-ink-2">
                            <span v-if="viewAttachedFiles.length">{{ viewAttachedFiles.map((f) => f.filename || f.name).join(', ') }}</span>
                            <NuxtLink
                                v-if="viewGeneratedCount"
                                to="/files"
                                class="block text-ink-muted hover:underline"
                                data-testid="scheduled-tool-output-count"
                            >{{ $t(viewGeneratedCount === 1 ? 'scheduledPrompt.toolOutputFilesOne' : 'scheduledPrompt.toolOutputFilesMany', { count: viewGeneratedCount }) }}</NuxtLink>
                        </dd>
                    </div>
                    <div class="flex items-start gap-2">
                        <dt class="w-24 shrink-0 text-xs text-ink-muted">{{ $t('scheduledPrompt.model') }}</dt>
                        <dd class="text-xs text-gray-700 dark:text-gray-300" data-testid="view-model">{{ viewModelLabel }}</dd>
                    </div>
                    <div class="flex items-start gap-2">
                        <dt class="w-24 shrink-0 text-xs text-ink-muted">{{ $t('scheduledPrompt.outputLabel') }}</dt>
                        <dd class="text-xs text-gray-700 dark:text-gray-300">
                            {{ spawnNewReport ? $t('scheduledPrompt.outputNewReport') : $t('scheduledPrompt.outputSameReport') }}
                        </dd>
                    </div>
                    <div v-if="smtpEnabled" class="flex items-start gap-2">
                        <dt class="w-24 shrink-0 text-xs text-ink-muted">{{ $t('scheduledPrompt.emailLabel') }}</dt>
                        <dd class="text-xs text-gray-700 dark:text-gray-300">
                            <template v-if="subscribers.length">
                                {{ subscribers.map((s) => s.type === 'user' ? getMemberName(s.id) : s.address).join(', ') }}
                            </template>
                            <span v-else class="text-ink-muted">{{ $t('scheduledPrompt.notifyNobody') }}</span>
                        </dd>
                    </div>
                    <div v-if="sharedDef" class="flex items-start gap-2" data-testid="view-shared-with">
                        <dt class="w-24 shrink-0 text-xs text-ink-muted">{{ $t('sharedTasks.sharedWithLabel') }}</dt>
                        <dd class="text-xs text-gray-700 dark:text-gray-300">
                            {{ sharedWithLabel }}
                            <span class="block text-ink-muted">{{ $t('sharedTasks.enrolledCount', { n: sharedDef.enrolled_count || 0 }) }}</span>
                        </dd>
                    </div>
                    <div class="flex items-center gap-2">
                        <dt class="w-24 shrink-0 text-xs text-ink-muted">{{ $t('scheduledPrompt.active') }}</dt>
                        <dd>
                            <button
                                @click="toggleActiveInPlace"
                                :disabled="isSaving || onceExpired"
                                :title="onceExpired ? $t('scheduled.onceSpent') : undefined"
                                data-testid="view-active"
                                class="relative inline-flex h-4 w-7 items-center rounded-full transition-colors disabled:opacity-50"
                                :class="isActive ? 'bg-blue-500' : 'bg-gray-300 dark:bg-gray-700'"
                                :aria-pressed="isActive"
                            >
                                <span class="inline-block h-3 w-3 rounded-full bg-surface transition-transform" :class="isActive ? 'translate-x-3.5 rtl:-translate-x-3.5' : 'translate-x-0.5 rtl:-translate-x-0.5'" />
                            </button>
                        </dd>
                    </div>
                </dl>
                <!-- A shared task I manage: hand it to another admin -->
                <AutomationsTransferOwnership
                    v-if="sharedDef"
                    automation-type="scheduled_task"
                    :automation-id="sharedDef.id"
                    :owner-id="sharedDef.created_by || currentUserId"
                    :shared="true"
                    testid-prefix="task-transfer"
                    class="mt-4 pt-3 border-t border-gray-100 dark:border-gray-800"
                />
                <!-- Someone else's shared task: only its owner edits it -->
                <p v-if="isForeignCopy" class="mt-3 flex items-center gap-1.5 text-2xs text-ink-muted" data-testid="view-foreign-copy">
                    <Icon name="heroicons:user-group" class="w-3.5 h-3.5" />
                    {{ $t('sharedTasks.managedByOwner') }}
                </p>
            </template>

            <!-- ── Edit form ─────────────────────────────────────────────── -->
            <template v-else>

            <!-- Title -->
            <div class="mb-3">
                <div class="text-xs text-gray-500 dark:text-gray-400 mb-1.5">{{ $t('scheduledPrompt.titleLabel') }}</div>
                <input v-text-dir
                    v-model="taskTitle"
                    type="text"
                    maxlength="120"
                    :placeholder="$t('scheduledPrompt.titlePlaceholder')"
                    class="w-full text-sm border border-gray-200 dark:border-gray-700 rounded px-3 py-2 bg-white dark:bg-gray-900 dark:text-gray-100 dark:placeholder-gray-500 focus:outline-none focus:ring-1 focus:ring-blue-500 focus:border-blue-500"
                    data-testid="scheduled-task-title"
                />
            </div>

            <!-- Prompt input -->
            <PromptBoxV2
                ref="promptBoxRef"
                :report_id="reportId"
                :initialSelectedDataSources="initialDataSources"
                :initial-folder-ids="initialTaskFolders"
                :initialMode="initialMode"
                :initialModel="initialModel"
                :initialEffort="initialEffort"
                :persistSelection="false"
                :textareaContent="initialContent"
                :hideScheduleButton="true"
                :hideSubmitButton="true"
                :flush="true"
                :rows="5"
                @submitCompletion="handlePromptSubmit"
                @update:modelValue="onPromptTextChange"
            />

            <!-- Schedule -->
            <div class="mt-3">
                <div class="text-xs text-gray-500 dark:text-gray-400 mb-1.5">{{ $t('scheduledPrompt.schedule') }}</div>

                <div class="flex gap-0.5 p-0.5 bg-gray-100 dark:bg-gray-800 rounded w-fit mb-2">
                    <button
                        v-for="t in scheduleTypes"
                        :key="t.value"
                        class="px-2 py-0.5 text-2xs rounded transition-colors"
                        :class="scheduleType === t.value ? 'bg-white dark:bg-gray-900 text-gray-900 dark:text-white shadow-sm font-medium' : 'text-ink-muted hover:text-ink-2'"
                        @click="scheduleType = t.value; scheduleDirty = true"
                    >
                        {{ t.label }}
                    </button>
                </div>

                <!-- A saved one-time task keeps its instant; the delay input only
                     appears once the user chooses to change it. -->
                <div v-if="scheduleType === 'once' && savedRunOnceAt && !scheduleDirty" class="flex items-center gap-2 text-xs text-gray-600 dark:text-gray-400" data-testid="once-saved-at">
                    <span>{{ getCronLabel(undefined, savedRunOnceAt) }}</span>
                    <button type="button" class="text-blue-500 hover:text-blue-600" data-testid="once-change" @click="scheduleDirty = true">
                        {{ $t('scheduledPrompt.changeTime') }}
                    </button>
                </div>
                <div v-else-if="scheduleType === 'once'" class="flex items-center gap-1.5 text-xs text-gray-600 dark:text-gray-400">
                    <span>{{ $t('scheduledPrompt.runIn') }}</span>
                    <input v-model.number="delayAmount" type="number" min="1" class="w-14 rounded border border-gray-200 dark:border-gray-700 px-1.5 py-1 text-xs text-center" @input="scheduleDirty = true" />
                    <select v-model="delayUnit" class="rounded border border-gray-200 dark:border-gray-700 px-1.5 py-1 text-xs" @change="scheduleDirty = true">
                        <option value="minutes">{{ $t('scheduledPrompt.unitMinutes') }}</option>
                        <option value="hours">{{ $t('scheduledPrompt.unitHours') }}</option>
                        <option value="days">{{ $t('scheduledPrompt.unitDays') }}</option>
                    </select>
                </div>

                <div v-else class="flex items-center gap-1.5 text-xs text-gray-600 dark:text-gray-400 flex-wrap">
                    <span>{{ $t('scheduledPrompt.every') }}</span>
                    <template v-if="recurInterval === 'minutes' || recurInterval === 'hours'">
                        <input v-model.number="recurEveryN" type="number" min="1" :max="recurInterval === 'minutes' ? 59 : 23"
                            class="w-12 rounded border border-gray-200 dark:border-gray-700 px-1 py-1 text-xs text-center" @input="scheduleDirty = true" />
                    </template>
                    <select v-model="recurInterval" class="rounded border border-gray-200 dark:border-gray-700 px-1.5 py-1 text-xs" @change="scheduleDirty = true">
                        <option value="minutes">{{ $t('scheduledPrompt.intervalMinutes') }}</option>
                        <option value="hours">{{ $t('scheduledPrompt.intervalHours') }}</option>
                        <option value="day">{{ $t('scheduledPrompt.intervalDay') }}</option>
                        <option value="weekdays">{{ $t('scheduledPrompt.intervalWeekdays') }}</option>
                        <option value="week">{{ $t('scheduledPrompt.intervalWeek') }}</option>
                        <option value="month">{{ $t('scheduledPrompt.intervalMonth') }}</option>
                    </select>
                    <template v-if="recurInterval === 'day' || recurInterval === 'weekdays' || recurInterval === 'week' || recurInterval === 'month'">
                        <span>{{ $t('scheduledPrompt.at') }}</span>
                        <select v-model="recurHour" class="rounded border border-gray-200 dark:border-gray-700 px-1.5 py-1 text-xs" @change="scheduleDirty = true">
                            <option v-for="h in 24" :key="h - 1" :value="h - 1">{{ String(h - 1).padStart(2, '0') }}:00</option>
                        </select>
                    </template>
                    <template v-if="recurInterval === 'week'">
                        <span>{{ $t('scheduledPrompt.on') }}</span>
                        <div class="flex items-center gap-1">
                            <button
                                v-for="d in weekdays"
                                :key="d.value"
                                type="button"
                                @click="toggleRecurDay(d.value)"
                                :title="d.label"
                                :aria-pressed="recurDays.includes(d.value)"
                                class="flex items-center justify-center w-6 h-6 rounded-full text-2xs font-medium border transition-colors"
                                :class="recurDays.includes(d.value)
                                    ? 'bg-blue-600 text-white border-blue-500'
                                    : 'bg-white dark:bg-gray-900 text-gray-500 dark:text-gray-400 border-gray-200 dark:border-gray-700 hover:border-gray-300 dark:hover:border-gray-600'"
                            >
                                {{ d.short }}
                            </button>
                        </div>
                    </template>
                    <template v-if="recurInterval === 'month'">
                        <span>{{ $t('scheduledPrompt.onDay') }}</span>
                        <select v-model="recurDayOfMonth" class="rounded border border-gray-200 dark:border-gray-700 px-1.5 py-1 text-xs" @change="scheduleDirty = true">
                            <option v-for="d in 28" :key="d" :value="d">{{ d }}</option>
                        </select>
                    </template>
                </div>
            </div>

            <!-- Output routing: run in this report vs a fresh report per run.
                 A shared task always gets a fresh report per run. -->
            <div v-if="!isShared" class="mt-3">
                <div class="text-xs text-gray-500 dark:text-gray-400 mb-1.5">{{ $t('scheduledPrompt.outputLabel') }}</div>
                <div class="flex gap-0.5 p-0.5 bg-gray-100 dark:bg-gray-800 rounded w-fit" data-testid="output-routing">
                    <button
                        type="button"
                        class="inline-flex items-center gap-1 px-2 py-0.5 text-2xs rounded transition-colors"
                        :class="!spawnNewReport ? 'bg-white dark:bg-gray-900 text-gray-900 dark:text-white shadow-sm font-medium' : 'text-ink-muted hover:text-ink-2'"
                        data-testid="routing-same-report"
                        @click="spawnNewReport = false"
                    >
                        <Icon name="heroicons:chat-bubble-left-right" class="w-3 h-3" />
                        {{ $t('scheduledPrompt.outputSameReport') }}
                    </button>
                    <button
                        type="button"
                        class="inline-flex items-center gap-1 px-2 py-0.5 text-2xs rounded transition-colors"
                        :class="spawnNewReport ? 'bg-white dark:bg-gray-900 text-gray-900 dark:text-white shadow-sm font-medium' : 'text-ink-muted hover:text-ink-2'"
                        data-testid="routing-new-report"
                        @click="spawnNewReport = true"
                    >
                        <Icon name="heroicons:document-plus" class="w-3 h-3" />
                        {{ $t('scheduledPrompt.outputNewReport') }}
                    </button>
                </div>
                <p class="mt-1 text-2xs text-ink-muted">
                    {{ spawnNewReport ? $t('scheduledPrompt.outputNewReportHint') : $t('scheduledPrompt.outputSameReportHint') }}
                </p>
            </div>

            <!-- Active toggle (edit mode) -->
            <div v-if="isEditing" class="mt-3 flex items-center justify-between">
                <span class="text-xs text-gray-500 dark:text-gray-400">{{ $t('scheduledPrompt.active') }}</span>
                <button
                    @click="isActive = !isActive"
                    :disabled="onceExpired"
                    :title="onceExpired ? $t('scheduled.onceSpent') : undefined"
                    class="relative inline-flex h-4 w-7 items-center rounded-full transition-colors disabled:opacity-50"
                    :class="isActive ? 'bg-blue-500' : 'bg-gray-300'"
                >
                    <span class="inline-block h-3 w-3 rounded-full bg-surface transition-transform" :class="isActive ? 'translate-x-3.5 rtl:-translate-x-3.5' : 'translate-x-0.5 rtl:-translate-x-0.5'" />
                </button>
            </div>

            <!-- Sharing (admins): who else can turn this task on for themselves -->
            <div v-if="isAdmin && ownsTask" class="border-t border-gray-100 dark:border-gray-800 pt-3 mt-3" data-testid="task-sharing">
                <div class="text-xs text-gray-500 dark:text-gray-400 mb-1.5">{{ $t('sharedTasks.fieldAudience') }}</div>
                <AutomationsAudiencePicker
                    v-model:mode="shareMode"
                    v-model:user-ids="shareUserIds"
                    v-model:group-ids="shareGroupIds"
                    :member-options="memberOptions"
                    :group-options="groupOptions"
                />
                <p v-if="isShared" class="mt-1.5 text-2xs text-ink-muted">{{ $t('sharedTasks.sharedNote') }}</p>
                <p v-else-if="wasShared" class="mt-1.5 text-2xs text-amber-600">{{ $t('sharedTasks.stopSharingNote') }}</p>
                <div v-if="shareBlocker" class="mt-2 flex items-start gap-1.5 rounded border border-amber-200 bg-amber-50 dark:border-amber-900 dark:bg-amber-950/40 px-2 py-1.5 text-2xs text-amber-800 dark:text-amber-200" data-testid="share-blocker">
                    <Icon name="heroicons:exclamation-triangle" class="w-3.5 h-3.5 shrink-0" />
                    <span>{{ shareBlocker }}</span>
                </div>
                <p v-else-if="droppedRecipients" class="mt-1.5 text-2xs text-amber-600">{{ $t('sharedTasks.recipientsDropped') }}</p>
            </div>

            <!-- Notification subscribers (a shared task sends each person their own results) -->
            <div v-if="smtpEnabled && !isShared" class="border-t border-gray-100 dark:border-gray-800 pt-3 mt-3">
                <label class="flex items-start gap-2 cursor-pointer select-none">
                    <UCheckbox v-model="sendSummaryEmail" @change="userTouchedEmailToggle = true" class="mt-0.5" />
                    <span class="flex items-center gap-1.5 text-xs text-gray-600 dark:text-gray-400">
                        <Icon name="heroicons:envelope" class="w-3 h-3" />
                        {{ $t('scheduledPrompt.notifyAfterRun') }}
                    </span>
                </label>
                <p v-if="promptMentionsEmail" class="text-2xs text-amber-600 mt-1 ms-6">
                    {{ $t('scheduledPrompt.promptSendsEmailHint') }}
                </p>
                <div v-if="sendSummaryEmail" class="flex flex-wrap items-center gap-1 border border-gray-200 dark:border-gray-700 rounded px-2 py-1 min-h-[30px] mt-2 ms-6 focus-within:ring-1 focus-within:ring-blue-500 focus-within:border-blue-500 bg-white dark:bg-gray-900">
                    <span v-for="(sub, idx) in subscribers" :key="idx"
                        class="inline-flex items-center gap-0.5 bg-gray-100 dark:bg-gray-800 text-gray-600 dark:text-gray-400 text-2xs px-1.5 py-0.5 rounded-full">
                        {{ sub.type === 'user' ? getMemberName(sub.id) : sub.address }}
                        <button @click="removeSubscriber(idx)" class="hover:text-red-500 outline-none">
                            <Icon name="heroicons:x-mark" class="w-2.5 h-2.5" />
                        </button>
                    </span>
                    <div class="relative flex-1 min-w-[120px]">
                        <input ref="inputRef" v-model="inputValue" type="text"
                            class="w-full border-none outline-none text-xs bg-transparent p-0"
                            :placeholder="$t('scheduledPrompt.emailOrMemberPlaceholder')"
                            @keydown.enter.prevent="handleEnter"
                            @keydown.,.prevent="handleComma"
                            @keydown.backspace="handleBackspace"
                            @input="onMemberInput"
                            @focus="showMemberDropdown = true"
                            @blur="onBlur" />
                        <div v-if="showMemberDropdown && filteredMembers.length > 0"
                            class="absolute start-0 top-full mt-1 w-56 bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-700 rounded shadow-lg z-50 max-h-32 overflow-y-auto">
                            <button v-for="member in filteredMembers" :key="member.id"
                                class="w-full text-start px-2 py-1.5 text-xs hover:bg-gray-50 dark:hover:bg-gray-800 flex flex-col"
                                @mousedown.prevent="addMember(member)">
                                <span class="text-gray-900 dark:text-white">{{ member.name || member.email }}</span>
                                <span v-if="member.name" class="text-2xs text-ink-muted">{{ member.email }}</span>
                            </button>
                        </div>
                    </div>
                </div>
            </div>

            </template>
            </div>

            <!-- ── History + provenance (view mode only) ─────────────────── -->
            <aside v-if="viewMode" class="md:col-span-2 min-w-0 md:border-s md:ps-5 border-gray-100 dark:border-gray-800" data-testid="runs-column">
                <div class="flex items-baseline justify-between">
                    <h4 class="text-2xs font-semibold uppercase tracking-wider text-ink-muted">{{ $t('scheduledPrompt.previousRuns') }}</h4>
                    <span v-if="runsTotal" class="text-2xs text-ink-muted">{{ runsTotal }}</span>
                </div>

                <div v-if="runsLoading" class="mt-2 text-2xs text-ink-muted inline-flex items-center">
                    <Spinner class="me-1 w-3 h-3" /> {{ $t('scheduled.loading') }}
                </div>
                <template v-else>
                    <!-- Host-report mode appends every run to one report, so
                         there is no per-run history to list. -->
                    <p v-if="!runsSpawnReports" class="mt-2 text-2xs text-ink-muted leading-relaxed">
                        {{ $t('scheduledPrompt.runsInHostReport') }}
                    </p>
                    <ul v-else-if="runs.length" class="mt-1.5 -mx-2">
                        <li v-for="run in runs" :key="run.report_id">
                            <NuxtLink
                                :to="`/reports/${run.report_id}`"
                                class="flex items-center gap-2 px-2 py-1.5 rounded hover:bg-gray-50 dark:hover:bg-gray-800/60"
                                @click="isOpen = false"
                            >
                                <AutomationsRunStatusDot :report-id="run.report_id" :status="run.status" />
                                <span class="flex-1 min-w-0 truncate text-xs text-gray-700 dark:text-gray-300">{{ run.title || $t('scheduled.untitledReport') }}</span>
                                <span class="shrink-0 text-2xs text-ink-muted">{{ formatRunDate(run.created_at) }}</span>
                            </NuxtLink>
                        </li>
                    </ul>
                    <p v-else class="mt-2 text-2xs text-ink-muted">{{ $t('scheduledPrompt.noRuns') }}</p>

                    <NuxtLink
                        v-if="runsSpawnReports && runsTotal > runs.length"
                        :to="`/reports/${reportId}`"
                        class="mt-2 inline-block text-2xs text-blue-500 hover:text-blue-600"
                        @click="isOpen = false"
                    >{{ $t('scheduledPrompt.runsMore', { n: runsTotal - runs.length }) }}</NuxtLink>
                </template>

                <!-- Provenance -->
                <dl class="mt-5 pt-4 border-t border-gray-100 dark:border-gray-800 space-y-2">
                    <div v-if="nextRunLabel" class="flex items-start gap-2">
                        <dt class="w-20 shrink-0 text-2xs text-ink-muted">{{ $t('scheduledPrompt.nextRun') }}</dt>
                        <dd class="text-2xs text-gray-600 dark:text-gray-300">{{ nextRunLabel }}</dd>
                    </div>
                    <!-- Only where the runs list cannot show it: in host-report
                         mode every run appends to one report, so there are no
                         dated rows above to read the last run from. -->
                    <div v-if="!runsSpawnReports" class="flex items-start gap-2">
                        <dt class="w-20 shrink-0 text-2xs text-ink-muted">{{ $t('scheduledPrompt.lastRun') }}</dt>
                        <dd class="text-2xs text-gray-600 dark:text-gray-300">
                            {{ props.scheduledPrompt?.last_run_at ? formatRunDate(props.scheduledPrompt.last_run_at) : $t('scheduledPrompt.never') }}
                        </dd>
                    </div>
                    <div class="flex items-start gap-2">
                        <dt class="w-20 shrink-0 text-2xs text-ink-muted">{{ $t('scheduledPrompt.created') }}</dt>
                        <dd class="text-2xs text-gray-600 dark:text-gray-300">{{ formatRunDate(props.scheduledPrompt?.created_at) }}</dd>
                    </div>
                    <div v-if="props.scheduledPrompt?.user_name" class="flex items-start gap-2">
                        <dt class="w-20 shrink-0 text-2xs text-ink-muted">{{ $t('scheduledPrompt.createdBy') }}</dt>
                        <dd class="text-2xs text-gray-600 dark:text-gray-300 truncate">{{ props.scheduledPrompt.user_name }}</dd>
                    </div>
                </dl>
            </aside>
            </div>

            <template #footer>
                <div class="flex items-center justify-between gap-2">
                    <UButton
                        v-if="isEditing && !isForeignCopy"
                        color="red"
                        variant="ghost"
                        size="xs"
                        icon="i-heroicons-trash"
                        :loading="isDeleting"
                        @click="deleteScheduledPrompt"
                    >{{ $t('scheduledPrompt.delete') }}</UButton>
                    <span v-else />
                    <div class="flex justify-end gap-2">
                        <UButton color="gray" variant="ghost" size="xs" @click="onCancel">{{ $t('scheduledPrompt.cancel') }}</UButton>
                        <UButton
                            color="gray"
                            variant="soft"
                            size="xs"
                            icon="i-heroicons-play"
                            :loading="isRunning"
                            :disabled="isSaving || !!shareBlocker"
                            @click="runNow"
                        >{{ $t('scheduledPrompt.runNow') }}</UButton>
                        <UButton v-if="viewMode && !isForeignCopy" color="blue" size="xs" icon="i-heroicons-pencil-square" data-testid="view-edit" @click="viewMode = false">
                            {{ $t('scheduledPrompt.edit') }}
                        </UButton>
                        <UButton v-else-if="!viewMode" color="blue" size="xs" :loading="isSaving" :disabled="isRunning || !!shareBlocker" data-testid="scheduled-save" @click="saveFromCurrentState">{{ isEditing ? $t('scheduledPrompt.update') : $t('scheduledPrompt.scheduleAction') }}</UButton>
                    </div>
                </div>
            </template>
        </UCard>
    </UModal>
</template>

<script lang="ts" setup>
import Spinner from '@/components/Spinner.vue'
import { MarkdownRender } from 'markstream-vue'
import PromptBoxV2 from '@/components/prompt/PromptBoxV2.vue'
import { buildRecurringCron, parseRecurringCron, type RecurInterval } from '@/composables/useScheduleBuilder'

const { t } = useI18n()
const toast = useToast()
const { smtpEnabled } = useAppSettings()
const { data: currentUser } = useAuth()
const currentUserId = computed(() => String((currentUser.value as any)?.id || ''))

const props = defineProps<{
    reportId: string
    scheduledPrompt?: any
    initialFolderIds?: string[]
    initialDataSources?: any[]
    draftContent?: string
    draftModel?: string
    // The shared task this task is my copy of, when I manage it (an admin's
    // own shared task). Saving then edits the shared task.
    sharedTask?: any
}>()

// keep-report: true as a new task starts being saved to the report, false if
// that failed. Until then the report holds nothing.
const emit = defineEmits(['saved', 'deleted', 'keep-report'])

const isOpen = defineModel<boolean>({ default: false })
const isSaving = ref(false)
const isRunning = ref(false)
const isDeleting = ref(false)
const promptBoxRef = ref<InstanceType<typeof PromptBoxV2> | null>(null)

const isEditing = computed(() => !!props.scheduledPrompt)
const reportTitle = computed(() => props.scheduledPrompt?.report?.title || t('scheduledPrompt.viewReport'))

const initialContent = computed(() => props.scheduledPrompt?.prompt?.content || props.draftContent || '')
const initialMode = computed(() => (props.scheduledPrompt?.prompt?.mode as 'chat' | 'training') || 'chat')
const initialModel = computed(() => props.scheduledPrompt?.prompt?.model_id || props.draftModel || '')
// A new task starts at Default: the host report's level is not copied, so a
// scheduled run's cost is chosen here on purpose.
const initialEffort = computed(() => props.scheduledPrompt?.prompt?.reasoning_effort || '')
// A task with its own agents opens with them; one without starts from the
// report's (what its runs use until it gets its own).
const reportFolders = ref<string[]>([])
const initialTaskFolders = computed(() => props.scheduledPrompt?.agent_folder_ids?.length || props.scheduledPrompt?.data_source_ids?.length
    ? props.scheduledPrompt.agent_folder_ids || []
    : props.initialFolderIds || reportFolders.value)
const initialDataSources = computed(() => taskAgents.value ?? (props.initialDataSources || []))

const taskTitle = ref<string>(props.scheduledPrompt?.title || '')
const isActive = ref(props.scheduledPrompt?.is_active ?? true)

// An existing task opens read-only — you usually come here to check on it, not
// to change it. A new one goes straight to the form.
const viewMode = ref(!!props.scheduledPrompt)

// UModal (Nuxt UI v2) re-applies the transition's hidden `enterFrom` classes
// to the dialog panel whenever a class in the `ui` prop changes while the
// modal is open, leaving the panel stuck at opacity-0. So the width cannot
// follow viewMode reactively: freeze it per open — wide when opening on an
// existing task (two-column summary), narrow when opening straight into the
// form — and keep it until the modal closes.
const modalWidth = ref(viewMode.value ? 'sm:max-w-4xl' : 'sm:max-w-2xl')
const { getCronLabel } = useCronLabel()
// Handles naive-UTC strings and renders in the org's timezone.
const { formatDateTime, toDate } = useFormatDate()

// ── Previous runs: the reports this schedule produced ──────────────────────
const { fetchActivity } = useReportActivity()
const runs = ref<any[]>([])
const runsTotal = ref(0)
const runsSpawnReports = ref(true)
const runsLoading = ref(false)

async function fetchRuns() {
    const sp = props.scheduledPrompt
    if (!sp?.id || !props.reportId) { runs.value = []; runsTotal.value = 0; return }
    runsLoading.value = true
    try {
        const { data } = await useMyFetch(`/reports/${props.reportId}/scheduled-prompts/${sp.id}/runs`)
        const d = data.value as any
        runs.value = d?.runs || []
        runsTotal.value = d?.total || 0
        runsSpawnReports.value = d?.spawns_reports !== false
        // Track these reports so a run that is executing right now shows a
        // spinner instead of the verdict of its previous turn.
        fetchActivity(runs.value.map((r: any) => r.report_id))
    } catch {
        runs.value = []; runsTotal.value = 0
    } finally {
        runsLoading.value = false
    }
}

function formatRunDate(value?: string): string {
    return value ? formatDateTime(value) : ''
}

// ── Run spec shown as facts in the summary ─────────────────────────────────
// Agents are the task's own when it has them, else the report's; files live
// on the report; mode and model live on the prompt (they are what actually
// executes), falling back to the report's own defaults.
const viewAgents = ref<any[]>([])
// The task's own agents as objects (null = it runs on the report's agents).
const taskAgents = ref<any[] | null>(null)
const hasOwnAgents = computed(() => !!(props.scheduledPrompt?.data_source_ids?.length || props.scheduledPrompt?.agent_folder_ids?.length))

async function fetchTaskAgents() {
    const ids: string[] = props.scheduledPrompt?.data_source_ids || []
    if (!ids.length) { taskAgents.value = props.scheduledPrompt?.agent_folder_ids?.length ? [] : null; return }
    const { data } = await useMyFetch('/data_sources/active').catch(() => ({ data: ref(null) }) as any)
    const byId = new Map(((data?.value as any[]) || []).map((d: any) => [String(d.id), d]))
    // An agent the owner can no longer use is skipped by the run too.
    taskAgents.value = ids.map((id) => byId.get(String(id)) || {id})
}
const viewFiles = ref<any[]>([])
// Files the user attached are listed by name. Tool output saved by earlier runs
// (one file per API call per run) is only counted: on a daily schedule it runs
// to hundreds of names.
const isGeneratedFile = (f: any) => (f?.source_kind || 'upload') !== 'upload'
const viewAttachedFiles = computed(() => viewFiles.value.filter((f) => !isGeneratedFile(f)))
const viewGeneratedCount = computed(() => viewFiles.value.filter(isGeneratedFile).length)
const viewModels = ref<any[]>([])
const viewReportMode = ref<string>('')
const viewReportModelId = ref<string>('')

async function fetchViewDetails() {
    if (!props.reportId) return
    const [rep, files, models] = await Promise.all([
        useMyFetch(`/reports/${props.reportId}`).catch(() => null),
        useMyFetch(`/reports/${props.reportId}/files`).catch(() => null),
        viewModels.value.length ? Promise.resolve(null) : useMyFetch('/llm/models?is_enabled=true').catch(() => null),
    ])
    const r = (rep as any)?.data?.value
    reportFolders.value = r?.agent_folder_ids || []
    await fetchTaskAgents()
    const scope = initialTaskFolders.value
    const folders = scope.length ? await loadAgentFolderOptions() : []
    viewAgents.value = [...scope.map((id: string) => ({name: folders.find(f => f.id === id)?.path || t('sharedFolders.title')})),
        ...(taskAgents.value ?? (r?.data_sources || []))]
    viewReportMode.value = r?.mode || ''
    viewReportModelId.value = r?.model_id || ''
    viewFiles.value = ((files as any)?.data?.value as any[]) || []
    const m = (models as any)?.data?.value
    if (m) viewModels.value = (m as any[]) || []
}


const viewModelLabel = computed(() => {
    const id = props.scheduledPrompt?.prompt?.model_id || viewReportModelId.value
    if (!id) return t('scheduledPrompt.modelAuto')
    const m = viewModels.value.find((x: any) => x.id === id)
    return m?.name || t('scheduledPrompt.modelAuto')
})

const nextRunLabel = computed(() => {
    const next = props.scheduledPrompt?.next_run_at
    if (!next || !isActive.value) return ''
    return formatRunDate(next)
})

// Pausing from the read-only view is a one-field write — no need to enter the
// form for it.
async function toggleActiveInPlace() {
    const sp = props.scheduledPrompt
    if (!sp?.id || isSaving.value) return
    const next = !isActive.value
    isSaving.value = true
    isActive.value = next
    try {
        const res = await useMyFetch(`/api/reports/${props.reportId}/scheduled-prompts/${sp.id}`, {
            method: 'PUT', body: { is_active: next },
        })
        if ((res as any).error?.value) throw new Error('update failed')
        emit('saved')
    } catch {
        isActive.value = !next
        toast.add({ title: t('scheduledPrompt.toastError'), color: 'red', description: t('scheduledPrompt.toastSaveFailed') })
    } finally {
        isSaving.value = false
    }
}

// Cancel returns to the summary when editing an existing task; otherwise closes.
function onCancel() {
    if (!viewMode.value && props.scheduledPrompt) { viewMode.value = true; return }
    isOpen.value = false
}
// Output routing: false = run in this report (keeps cross-run memory),
// true = spawn a fresh, dated report per run (clean snapshots).
const spawnNewReport = ref<boolean>(props.scheduledPrompt?.spawn_new_report ?? false)

// ---- Summary-email toggle + prompt-intent heuristic ----
// Phrases that signal the prompt itself asks to email/notify the user. When the
// prompt expresses email intent, the agent's send_email tool delivers the
// message during the run, so we default the static summary email OFF to avoid
// sending two emails for one run. The user can always override the checkbox.
const EMAIL_INTENT_RE = /\b(e-?mail\s+(me|us|to\s+me)|(send|mail|notify|alert|ping|message|text)\s+(me|us)\b|let\s+(me|us)\s+know|(send|shoot|drop)\s+.{0,40}?\be-?mail\b|\be-?mail\b.{0,40}?\b(summary|report|results?|me|us)\b)/i

const promptText = ref(initialContent.value)
const userTouchedEmailToggle = ref(isEditing.value)
const sendSummaryEmail = ref(
    isEditing.value
        ? (props.scheduledPrompt?.notification_subscribers || []).length > 0
        : !EMAIL_INTENT_RE.test(initialContent.value)
)

const promptMentionsEmail = computed(() => EMAIL_INTENT_RE.test(promptText.value))

function onPromptTextChange(text: string) {
    promptText.value = text || ''
    // Until the user manually toggles the checkbox, keep it in sync with intent.
    if (!userTouchedEmailToggle.value) {
        sendSummaryEmail.value = !promptMentionsEmail.value
    }
}

// Schedule type: one-time or recurring
const scheduleTypes = computed(() => [
    { value: 'once' as const, label: t('scheduledPrompt.typeOnce') },
    { value: 'recurring' as const, label: t('scheduledPrompt.typeRecurring') },
])
const scheduleType = ref<'once' | 'recurring'>(props.scheduledPrompt?.run_once_at ? 'once' : 'recurring')
const delayAmount = ref(1)
const delayUnit = ref<'minutes' | 'hours' | 'days'>('hours')
// Set only by the user touching a schedule control. An untouched schedule is
// left out of the update, so saving a task never rewrites when it runs — the
// form cannot represent every saved cron, nor a one-time instant as a delay.
const scheduleDirty = ref(false)
const savedRunOnceAt = computed<string | null>(() => props.scheduledPrompt?.run_once_at || null)
const savedOncePassed = computed(() => !!savedRunOnceAt.value && toDate(savedRunOnceAt.value).getTime() < Date.now())
// A one-time task whose instant has passed cannot be resumed; pick a new time.
const onceExpired = computed(() => savedOncePassed.value && !scheduleDirty.value && !isActive.value)
// Picking a new schedule for a spent one-time task means "run it again".
watch(scheduleDirty, (dirty) => {
    if (dirty && savedOncePassed.value && !isActive.value) isActive.value = true
})

// Recurring structured inputs
const recurInterval = ref<RecurInterval>('day')
const recurEveryN = ref(15)
const recurHour = ref(8)
const recurDays = ref<number[]>([1])
const recurDayOfMonth = ref(1)
const weekdays = computed(() => [
    { value: 0, label: t('scheduledPrompt.dowSun'), short: t('scheduledPrompt.dowSunShort') },
    { value: 1, label: t('scheduledPrompt.dowMon'), short: t('scheduledPrompt.dowMonShort') },
    { value: 2, label: t('scheduledPrompt.dowTue'), short: t('scheduledPrompt.dowTueShort') },
    { value: 3, label: t('scheduledPrompt.dowWed'), short: t('scheduledPrompt.dowWedShort') },
    { value: 4, label: t('scheduledPrompt.dowThu'), short: t('scheduledPrompt.dowThuShort') },
    { value: 5, label: t('scheduledPrompt.dowFri'), short: t('scheduledPrompt.dowFriShort') },
    { value: 6, label: t('scheduledPrompt.dowSat'), short: t('scheduledPrompt.dowSatShort') },
])

function toggleRecurDay(value: number) {
    scheduleDirty.value = true
    const idx = recurDays.value.indexOf(value)
    if (idx === -1) {
        recurDays.value = [...recurDays.value, value].sort((a, b) => a - b)
    } else if (recurDays.value.length > 1) {
        // Keep at least one day selected so the cron stays valid.
        recurDays.value = recurDays.value.filter((d) => d !== value)
    }
}

function parseCronToStructured(cron: string) {
    const patch = parseRecurringCron(cron)
    if (!patch) return
    if (patch.interval !== undefined) recurInterval.value = patch.interval
    if (patch.everyN !== undefined) recurEveryN.value = patch.everyN
    if (patch.hour !== undefined) recurHour.value = patch.hour
    if (patch.days !== undefined) recurDays.value = patch.days
    if (patch.dayOfMonth !== undefined) recurDayOfMonth.value = patch.dayOfMonth
}

// Hydrate the schedule form from the existing cron on setup. The watch below is
// not `immediate` (and can't be — its callback touches refs declared further
// down), so without this the first mount would keep the default schedule and
// show e.g. "day at 08:00" instead of the task's saved time.
if (props.scheduledPrompt?.cron_schedule) {
    parseCronToStructured(props.scheduledPrompt.cron_schedule)
}

// Reset form when scheduledPrompt changes
// Refresh the run history whenever the modal opens on a task.
watch(isOpen, (open) => {
    if (open) {
        viewMode.value = !!props.scheduledPrompt
        modalWidth.value = viewMode.value ? 'sm:max-w-4xl' : 'sm:max-w-2xl'
        if (props.scheduledPrompt) { fetchRuns(); fetchViewDetails() }
    }
}, { immediate: true })

watch(() => props.scheduledPrompt, (sp) => {
    taskTitle.value = sp?.title || ''
    isActive.value = sp?.is_active ?? true
    viewMode.value = !!sp
    if (sp && isOpen.value) { fetchRuns(); fetchViewDetails() }
    spawnNewReport.value = sp?.spawn_new_report ?? false
    subscribers.value = (sp?.notification_subscribers || []).map((s: any) => ({ ...s }))
    promptText.value = sp?.prompt?.content || props.draftContent || ''
    if (sp) {
        // Editing an existing task: honor its saved email setting, don't re-guess.
        sendSummaryEmail.value = (sp.notification_subscribers || []).length > 0
        userTouchedEmailToggle.value = true
    } else {
        userTouchedEmailToggle.value = false
        sendSummaryEmail.value = !EMAIL_INTENT_RE.test(promptText.value)
    }
    scheduleType.value = sp?.run_once_at ? 'once' : 'recurring'
    scheduleDirty.value = false
    if (sp?.cron_schedule) {
        parseCronToStructured(sp.cron_schedule)
    } else {
        recurInterval.value = 'day'
        recurEveryN.value = 15
        recurHour.value = 8
        recurDays.value = [1]
        recurDayOfMonth.value = 1
    }
})

// ---- Handle PromptBoxV2 submit (for new scheduled prompts) ----

async function handlePromptSubmit(payload: { text: string; mentions: any[]; mode: string; model_id: string; reasoning_effort?: string | null; files?: any[] }) {
    await saveScheduledPrompt({
        content: payload.text,
        mentions: payload.mentions,
        mode: payload.mode,
        model_id: payload.model_id,
        reasoning_effort: payload.reasoning_effort || null,
    })
}

function getCurrentPrompt(): { content: string; mentions?: any[]; mode?: string; model_id?: string; reasoning_effort?: string | null } {
    const box = promptBoxRef.value
    const fallback = props.scheduledPrompt?.prompt || {}
    return {
        content: box?.getText?.() || fallback.content || '',
        mentions: box?.getMentions?.() || fallback.mentions,
        mode: box?.getMode?.() || fallback.mode || 'chat',
        // Trust the box when mounted — its getModel() maps Auto to null. Use
        // `??` so a deliberate Auto (null) isn't overridden by the saved model.
        model_id: box ? (box.getModel?.() ?? undefined) : fallback.model_id,
        // Paired with the model; null = Default.
        reasoning_effort: box ? (box.getEffort?.() ?? null) : (fallback.reasoning_effort ?? null),
    }
}

async function saveFromCurrentState() {
    await saveScheduledPrompt(getCurrentPrompt())
}

// Persist the current state (create or update) and run it once immediately.
// We save first so the on-demand run uses the latest prompt/schedule, then hit
// the trigger endpoint and take the user to the report to watch it run.
async function runNow() {
    if (isRunning.value || isSaving.value) return
    const prompt = getCurrentPrompt()
    if (!prompt.content?.trim()) {
        toast.add({ title: t('scheduledPrompt.toastError'), color: 'red', description: t('scheduledPrompt.runNeedsPrompt') })
        return
    }
    isRunning.value = true
    try {
        // One-time + Run now = this run only: record it as run now and leave
        // nothing scheduled behind it. A shared task saves through the shared
        // task and runs my copy of it.
        const saved = isForeignCopy.value
            ? { id: props.scheduledPrompt.id }
            : (isShared.value || wasShared.value)
            ? { id: await saveShared(prompt) }
            : (await persistScheduledPrompt(prompt, scheduleType.value === 'once'
                ? { run_once_at: new Date().toISOString(), is_active: false }
                : {})).data.value as any
        if (!saved?.id) {
            toast.add({ title: t('scheduledPrompt.toastError'), color: 'red', description: t('scheduledPrompt.toastSaveFailed') })
            return
        }
        const triggerRes = await useMyFetch(`/api/reports/${props.reportId}/scheduled-prompts/${saved.id}/trigger`, {
            method: 'POST',
        })
        if ((triggerRes as any).error?.value) throw new Error('Trigger failed')
        toast.add({ title: t('scheduledPrompt.toastRunStarted'), color: 'green' })
        isOpen.value = false
        emit('saved')
        await navigateTo(`/reports/${props.reportId}`)
    } catch {
        toast.add({ title: t('scheduledPrompt.toastError'), color: 'red', description: t('scheduledPrompt.toastRunFailed') })
    } finally {
        isRunning.value = false
    }
}

// The schedule part of the save body. One-time sends the absolute instant
// (UTC ISO), so the server needs no timezone to know when to run it.
function computeScheduleFields(): { cron_schedule?: string; run_once_at?: string } {
    if (isEditing.value && !scheduleDirty.value) return {}
    if (scheduleType.value === 'once') {
        const multiplier = delayUnit.value === 'minutes' ? 1 : delayUnit.value === 'hours' ? 60 : 1440
        const target = new Date(Date.now() + delayAmount.value * multiplier * 60_000)
        return { run_once_at: target.toISOString() }
    }
    return {
        cron_schedule: buildRecurringCron({
            interval: recurInterval.value,
            everyN: recurEveryN.value,
            hour: recurHour.value,
            days: recurDays.value,
            dayOfMonth: recurDayOfMonth.value,
        }),
    }
}

function buildNotificationSubscribers(): Subscriber[] | null {
    // About to be shared: each person gets their own results, nobody else's.
    if (isShared.value) return null
    if (!smtpEnabled.value || !sendSummaryEmail.value) return null
    if (subscribers.value.length > 0) return subscribers.value
    // Checkbox on but no explicit recipients: default to the current user.
    const me = currentUser.value as any
    if (me?.id) return [{ type: 'user', id: String(me.id) }]
    if (me?.email) return [{ type: 'email', address: String(me.email) }]
    return null
}

// The agents picked in the form belong to this task: its runs use them, and
// the report's own agents (what chats and other tasks use) stay as they are.
// An empty pick means "the report's agents". Run now in the summary saves with
// no form open: that is no pick at all (undefined), and the saved agents stay.
function taskFolderIds() {
    if (!promptBoxRef.value) return undefined
    const picked = promptBoxRef.value.getFolderIds?.() ?? initialTaskFolders.value
    const inherited = props.initialFolderIds || reportFolders.value
    if (!hasOwnAgents.value && !props.scheduledPrompt?.agent_folder_ids?.length &&
        picked.length === inherited.length && picked.every((id: string) => inherited.includes(id))) return undefined
    return picked
}
function selectedAgentIds(): string[] | undefined {
    const box = promptBoxRef.value
    if (!box) return undefined
    return ((box.getDataSources?.() as any[]) || []).map((d: any) => d?.id).filter(Boolean)
}

// A task that follows the report's agents keeps following them when the pick
// is left as the report's: a later change on the report then still reaches it.
function taskAgentsField(): { data_source_ids?: string[] } {
    const picked = selectedAgentIds()
    if (!picked) return {}
    const reportIds = (props.initialDataSources || []).map((d: any) => d?.id).filter(Boolean)
    const same = picked.length === reportIds.length && picked.every((id) => reportIds.includes(id))
    if (!hasOwnAgents.value && same && !taskFolderIds()?.length) return {}
    return { data_source_ids: picked }
}

// Persist the current form state (create or update) and return the raw fetch
// response. Side-effect free so both the Save button and Run now can reuse it.
function persistBody(
    prompt: { content: string; mentions?: any[]; mode?: string; model_id?: string; reasoning_effort?: string | null },
    overrides: { run_once_at?: string; is_active?: boolean } = {},
) {
    return {
        prompt,
        // Always a string: empty clears the title (falls back to report title).
        title: taskTitle.value.trim(),
        ...computeScheduleFields(),
        // Only a change the user made: a modal left open while the task ran
        // would otherwise resend the stale "active" and re-arm it.
        ...(!isEditing.value || isActive.value !== props.scheduledPrompt?.is_active ? { is_active: isActive.value } : {}),
        spawn_new_report: spawnNewReport.value,
        notification_subscribers: buildNotificationSubscribers(),
        ...taskAgentsField(),
        agent_folder_ids: taskFolderIds(),
        ...overrides,
    }
}

async function persistScheduledPrompt(
    prompt: { content: string; mentions?: any[]; mode?: string; model_id?: string; reasoning_effort?: string | null },
    overrides: { run_once_at?: string; is_active?: boolean } = {},
) {
    const body: any = persistBody(prompt, overrides)

    if (isEditing.value) {
        return await useMyFetch(`/api/reports/${props.reportId}/scheduled-prompts/${props.scheduledPrompt.id}`, {
            method: 'PUT',
            body,
        })
    }
    emit('keep-report', true)
    const res = await useMyFetch(`/api/reports/${props.reportId}/scheduled-prompts`, {
        method: 'POST',
        body,
    })
    if ((res as any).error?.value) emit('keep-report', false)
    return res
}

async function saveScheduledPrompt(prompt: { content: string; mentions?: any[]; mode?: string; model_id?: string; reasoning_effort?: string | null }) {
    if (isShared.value || wasShared.value) {
        isSaving.value = true
        try {
            await saveShared(prompt)
            toast.add({ title: isEditing.value ? t('scheduledPrompt.toastUpdated') : t('scheduledPrompt.toastScheduled'), color: 'green' })
            isOpen.value = false
            emit('saved')
        } catch (e: any) {
            toast.add({ title: t('scheduledPrompt.toastError'), color: 'red', description: e?.message || t('scheduledPrompt.toastSaveFailed') })
        } finally {
            isSaving.value = false
        }
        return
    }
    isSaving.value = true
    try {
        const response = await persistScheduledPrompt(prompt)

        if (response.data.value) {
            toast.add({
                title: isEditing.value ? t('scheduledPrompt.toastUpdated') : t('scheduledPrompt.toastScheduled'),
                color: 'green',
            })
            isOpen.value = false
            emit('saved')
        } else {
            toast.add({ title: t('scheduledPrompt.toastError'), color: 'red', description: t('scheduledPrompt.toastSaveFailed') })
        }
    } catch {
        toast.add({ title: t('scheduledPrompt.toastError'), color: 'red', description: t('scheduledPrompt.toastSaveFailed') })
    } finally {
        isSaving.value = false
    }
}

async function deleteScheduledPrompt() {
    if (!isEditing.value || isDeleting.value) return
    if (!confirm(wasShared.value ? t('sharedTasks.deleteConfirm') : t('scheduledPrompt.deleteConfirm'))) return
    isDeleting.value = true
    try {
        const response = wasShared.value
            // Stops it for everyone and removes my copy too.
            ? await useMyFetch(`/shared-scheduled-tasks/${sharedDef.value.id}`, { method: 'DELETE' })
            : await useMyFetch(`/api/reports/${props.reportId}/scheduled-prompts/${props.scheduledPrompt.id}`, {
                method: 'DELETE',
            })
        if ((response as any).error?.value) throw new Error('Delete failed')
        toast.add({ title: t('scheduledPrompt.toastDeleted'), color: 'green' })
        isOpen.value = false
        emit('deleted', props.scheduledPrompt.id)
        emit('saved')
    } catch {
        toast.add({ title: t('scheduledPrompt.toastError'), color: 'red', description: t('scheduledPrompt.toastDeleteFailed') })
    } finally {
        isDeleting.value = false
    }
}

// ---- Subscriber management ----

type Subscriber = { type: 'user'; id: string } | { type: 'email'; address: string }

const subscribers = ref<Subscriber[]>(
    (props.scheduledPrompt?.notification_subscribers || []).map((s: any) => ({ ...s }))
)

const inputRef = ref<HTMLInputElement | null>(null)
const inputValue = ref('')
const showMemberDropdown = ref(false)

const members = ref<{ id: string; name: string; email: string }[]>([])
const fetchMembers = async () => {
    try {
        const res = await useMyFetch('/organization/members')
        if (res.data.value) {
            members.value = (res.data.value as any[]).map((u: any) => ({
                id: u.id,
                name: u.name || '',
                email: u.email,
            }))
        }
    } catch {}
}
fetchMembers()

const getMemberName = (userId: string | undefined) => {
    if (!userId) return t('scheduledPrompt.unknownMember')
    const m = members.value.find((m) => m.id === userId)
    return m ? (m.name || m.email) : userId
}

const subscriberEmails = computed(() => {
    return subscribers.value.map((s) => {
        if (s.type === 'email') return s.address
        const m = members.value.find((m) => m.id === (s as any).id)
        return m?.email
    })
})

const filteredMembers = computed(() => {
    const q = inputValue.value.toLowerCase().trim()
    if (!q) return []
    return members.value.filter(
        (m) =>
            !subscriberEmails.value.includes(m.email) &&
            (m.email.toLowerCase().includes(q) || m.name.toLowerCase().includes(q))
    ).slice(0, 5)
})

const isValidEmail = (email: string) => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)

const addEmail = (email: string) => {
    const clean = email.trim().toLowerCase()
    if (clean && isValidEmail(clean) && !subscriberEmails.value.includes(clean)) {
        subscribers.value.push({ type: 'email', address: clean })
        inputValue.value = ''
    }
}

const addMember = (member: { id: string; name: string; email: string }) => {
    if (!subscribers.value.some((s) => s.type === 'user' && (s as any).id === member.id)) {
        subscribers.value.push({ type: 'user', id: member.id })
    }
    inputValue.value = ''
    showMemberDropdown.value = false
}

const removeSubscriber = (idx: number) => {
    subscribers.value.splice(idx, 1)
}

const handleEnter = () => {
    if (filteredMembers.value.length > 0) {
        addMember(filteredMembers.value[0])
    } else {
        addEmail(inputValue.value)
    }
}

const handleComma = () => {
    addEmail(inputValue.value)
}

const handleBackspace = () => {
    if (!inputValue.value && subscribers.value.length > 0) {
        subscribers.value.pop()
    }
}

const onMemberInput = () => {
    showMemberDropdown.value = true
}

const onBlur = () => {
    setTimeout(() => {
        showMemberDropdown.value = false
        if (inputValue.value && isValidEmail(inputValue.value)) {
            addEmail(inputValue.value)
        }
    }, 200)
}

// ---- Sharing (admins) ----
// "Only me" is an ordinary task. Sharing it makes it a shared task: everyone it
// is shared with can turn it on for themselves and it runs as each of them;
// this task stays mine and keeps running for me. Switching back to "Only me"
// stops the sharing and leaves it an ordinary task of mine.

const permissions = usePermissions()
const isAdmin = computed(() => permissions.value.includes('full_admin_access'))
type ShareMode = 'private' | 'shared' | 'internal'
const shareModeFor = (d: any): ShareMode => (d ? (d.visibility === 'internal' ? 'internal' : 'shared') : 'private')
// The shared task behind this copy: passed in by the Scheduled tab, or looked
// up here when the window is opened elsewhere (e.g. from the report page).
const fetchedShared = ref<any | null>(null)
const sharedDef = computed<any | null>(() => props.sharedTask || fetchedShared.value)
const isCopy = computed(() => !!props.scheduledPrompt?.template_id)
// A copy of someone else's shared task: on/off and run now only.
const isForeignCopy = computed(() => isCopy.value && !sharedDef.value)
const shareMode = ref<ShareMode>(shareModeFor(props.sharedTask))
const shareUserIds = ref<string[]>([...(props.sharedTask?.user_ids || [])])
const shareGroupIds = ref<string[]>([...(props.sharedTask?.group_ids || [])])
// Saved as shared already (this task is my copy of a shared task I manage).
const wasShared = computed(() => !!sharedDef.value && isCopy.value)
// Only my own task can be shared: an admin editing someone else's task (from
// that person's report) gets no sharing section, as the server refuses it.
const ownsTask = computed(() => !isEditing.value || wasShared.value
    || String(props.scheduledPrompt?.user_id || '') === String((currentUser.value as any)?.id || ''))
const isShared = computed(() => isAdmin.value && ownsTask.value && !isForeignCopy.value && shareMode.value !== 'private')

async function resolveSharedDef() {
    fetchedShared.value = null
    const tid = props.scheduledPrompt?.template_id
    if (!tid || props.sharedTask || !isAdmin.value) return
    try {
        const res = await useMyFetch('/shared-scheduled-tasks', { query: { view: 'mine' } })
        fetchedShared.value = (((res.data.value as any)?.tasks) || []).find((x: any) => x.id === tid) || null
        hydrateSharing()
    } catch { /* stays a foreign copy: read-only */ }
}

const memberOptions = computed(() => members.value
    .filter((m) => m.id !== String((currentUser.value as any)?.id || ''))
    .map((m) => ({ id: m.id, label: m.name ? `${m.name} (${m.email})` : m.email })))
const groupOptions = ref<{ id: string; label: string }[]>([])
const sharedWithLabel = computed(() => {
    const d = sharedDef.value
    if (!d) return ''
    if (d.visibility === 'internal') return t('share.visibilityInternal')
    const names = [
        ...(d.user_ids || []).map((id: string) => getMemberName(id)),
        ...(d.group_ids || []).map((id: string) => groupOptions.value.find((g) => g.id === id)?.label || id),
    ]
    return names.join(', ') || t('sharedTasks.sharedWithNobody')
})

// The schedule this save would store, as a cron (null for one-time).
function effectiveCron(): string | null {
    if (scheduleType.value === 'once') return null
    if (isEditing.value && !scheduleDirty.value) return props.scheduledPrompt?.cron_schedule || null
    return computeScheduleFields().cron_schedule || null
}

// What stops this task from being shared as it is (the server refuses it too).
const shareBlocker = computed<string | null>(() => {
    if (!isShared.value) return null
    if (scheduleType.value === 'once' || (isEditing.value && !scheduleDirty.value && props.scheduledPrompt?.run_once_at)) {
        return t('sharedTasks.blockOnce')
    }
    const parts = String(effectiveCron() || '').trim().split(/\s+/)
    const fixed = parts.length === 5 && /^\d{1,2}$/.test(parts[0]) && /^\d{1,2}$/.test(parts[1])
    return fixed ? null : t('sharedTasks.blockTime')
})
// Email recipients other than me are removed when the task is shared.
const droppedRecipients = computed(() => {
    if (!isShared.value || wasShared.value) return false
    const me = String((currentUser.value as any)?.id || '')
    return subscribers.value.some((x: any) => !(x.type === 'user' && String(x.id) === me))
})

function sharedBody(prompt: any, cron: string | null) {
    const folders = taskFolderIds()
    const agents = selectedAgentIds()
    return {
        title: taskTitle.value.trim() || String(prompt.content || '').slice(0, 120) || t('scheduled.untitledTask'),
        prompt,
        ...(cron ? { cron_schedule: cron } : {}),
        ...(agents !== undefined ? { data_source_ids: agents } : {}),
        ...(folders !== undefined ? { agent_folder_ids: folders } : {}),
        visibility: shareMode.value === 'internal' ? 'internal' : 'shared',
        user_ids: shareMode.value === 'shared' ? shareUserIds.value : [],
        group_ids: shareMode.value === 'shared' ? shareGroupIds.value : [],
    }
}

function fetchError(res: any): Error | null {
    const err = res?.error?.value
    if (!err) return null
    const detail = err?.data?.detail
    return new Error(typeof detail === 'string' ? detail : t('scheduledPrompt.toastSaveFailed'))
}

// Save through the shared task. Returns the id of my copy (the task to run).
async function saveShared(prompt: any): Promise<string> {
    const tid = sharedDef.value?.id
    // Shared → only me: one call stops sharing and saves the edits, or does
    // neither if the edits are refused.
    if (wasShared.value && !isShared.value) {
        const res = await useMyFetch(`/shared-scheduled-tasks/${tid}/stop-sharing`, { method: 'POST', body: persistBody(prompt) })
        const e = fetchError(res); if (e) throw e
        return props.scheduledPrompt.id
    }
    // Already shared: edit the shared task; my on/off goes through my copy.
    if (wasShared.value) {
        const dirty = !isEditing.value || scheduleDirty.value
        const res = await useMyFetch(`/shared-scheduled-tasks/${tid}`, { method: 'PUT', body: sharedBody(prompt, dirty ? effectiveCron() : null) })
        const e1 = fetchError(res); if (e1) throw e1
        if (isActive.value !== props.scheduledPrompt?.is_active) {
            const en = await useMyFetch(`/shared-scheduled-tasks/${tid}/enrollment`, { method: 'PUT', body: { is_active: isActive.value } })
            const e2 = fetchError(en); if (e2) throw e2
        }
        return props.scheduledPrompt.id
    }
    // Ordinary → shared, existing task: one call shares it with the window's
    // edits (title, prompt, schedule, agents); nothing changes if refused.
    if (isEditing.value) {
        const id = props.scheduledPrompt.id
        const res = await useMyFetch(`/shared-scheduled-tasks/from-task/${id}`, { method: 'POST', body: sharedBody(prompt, effectiveCron()) })
        const e1 = fetchError(res); if (e1) throw e1
        if (isActive.value !== props.scheduledPrompt?.is_active) {
            const tidNew = (res.data.value as any)?.id
            const en = await useMyFetch(`/shared-scheduled-tasks/${tidNew}/enrollment`, { method: 'PUT', body: { is_active: isActive.value } })
            const e2 = fetchError(en); if (e2) throw e2
        }
        return id
    }
    // A brand-new task created shared: create it, then share it. If sharing
    // fails, the task exists unshared and the message says so.
    const res = await persistScheduledPrompt(prompt)
    const e1 = fetchError(res); if (e1) throw e1
    const saved = res.data.value as any
    const shared = await useMyFetch(`/shared-scheduled-tasks/from-task/${saved.id}`, {
        method: 'POST', body: sharedBody(prompt, saved.cron_schedule),
    })
    const e2 = fetchError(shared)
    if (e2) throw new Error(t('sharedTasks.savedNotShared', { reason: e2.message }))
    return saved.id
}

function hydrateSharing() {
    shareMode.value = shareModeFor(sharedDef.value)
    shareUserIds.value = [...(sharedDef.value?.user_ids || [])]
    shareGroupIds.value = [...(sharedDef.value?.group_ids || [])]
}
watch(() => [props.scheduledPrompt, props.sharedTask], () => { hydrateSharing(); resolveSharedDef() })
watch(isOpen, (open) => { if (open) { hydrateSharing(); resolveSharedDef(); markSharedSeen() } })

// Opening my copy of a shared task means I have seen it as it is now: clears
// the "Updated" badge in the Scheduled list. Best effort, nothing to show.
async function markSharedSeen() {
    const tid = props.scheduledPrompt?.template_id
    if (!tid) return
    try {
        await useMyFetch(`/shared-scheduled-tasks/${tid}/enrollment`, { method: 'PUT', body: { seen: true } })
    } catch { /* the badge just stays */ }
}

async function fetchGroups() {
    if (!isAdmin.value) return
    try {
        const res = await useMyFetch('/organization/groups')
        groupOptions.value = ((res.data.value as any[]) || []).map((g: any) => ({ id: g.id, label: g.name || '' }))
    } catch {}
}
fetchGroups()
</script>

<style scoped>
/* Prompt-scale markdown — MarkdownRender's defaults are far too large in this card */
.prompt-markdown :deep(p) { margin: 0.4rem 0; }
.prompt-markdown :deep(p:first-child) { margin-top: 0; }
.prompt-markdown :deep(p:last-child) { margin-bottom: 0; }
/* Indentation comes from rtl.css (`.markstream-vue li { margin-inline-start }`),
   so only touch the block margins here or the bullets get clipped. */
.prompt-markdown :deep(ul) { list-style: disc; margin: 0.4rem 0; }
.prompt-markdown :deep(ol) { list-style: decimal; margin: 0.4rem 0; }
.prompt-markdown :deep(li) { margin-block: 0.1rem; }
.prompt-markdown :deep(h1) { font-size: 0.9375rem; font-weight: 600; margin: 0.9rem 0 0.35rem; }
.prompt-markdown :deep(h2) { font-size: 0.875rem; font-weight: 600; margin: 0.8rem 0 0.3rem; }
.prompt-markdown :deep(h3) { font-size: 0.8125rem; font-weight: 600; margin: 0.7rem 0 0.25rem; }
.prompt-markdown :deep(h1:first-child), .prompt-markdown :deep(h2:first-child), .prompt-markdown :deep(h3:first-child) { margin-top: 0; }
.prompt-markdown :deep(code) { font-size: 0.8125rem; background: rgb(243 244 246); border-radius: 0.25rem; padding: 0.05rem 0.3rem; }
.dark .prompt-markdown :deep(code) { background: rgb(var(--color-gray-800, 31 41 55)); }
</style>
