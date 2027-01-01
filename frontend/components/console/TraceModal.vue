<template>
    <UModal v-model="isOpen" :ui="modalUi">
        <UCard :ui="cardUi">
            <!-- Header: conversation identity + roll-up -->
            <template #header>
                <div class="flex flex-wrap md:flex-nowrap items-start justify-between gap-x-4 gap-y-2">
                    <div class="min-w-0 flex-1 md:flex-initial order-1">
                        <h3 class="text-base font-semibold text-gray-900 dark:text-white truncate">
                            {{ conversation?.report_title || (conversation?.private_turns ? $t('traceModal.privateContent.conversationTitle') : $t('traceModal.title')) }}
                        </h3>
                        <div class="flex items-center gap-2 mt-1 text-xs text-gray-500 dark:text-gray-400 min-w-0">
                            <span v-if="conversation?.user_name" class="inline-flex items-center gap-1 min-w-0">
                                <UIcon name="i-heroicons-user-circle" class="w-3.5 h-3.5 flex-shrink-0" />
                                <span class="truncate">{{ conversation.user_name }}</span>
                            </span>
                            <span v-if="conversation?.user_email" class="hidden md:inline text-ink-muted">{{ conversation.user_email }}</span>
                            <span v-if="platformBadge" class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full text-2xs font-medium bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-300">
                                <img v-if="platformBadge.img" :src="platformBadge.img" class="h-3 w-3 inline" :alt="platformBadge.label" />
                                <UIcon v-else-if="platformBadge.icon" :name="platformBadge.icon" class="w-3 h-3" />
                                {{ platformBadge.label }}
                            </span>
                        </div>
                    </div>
                    <div class="contents md:flex md:order-2 items-center gap-3 flex-shrink-0">
                        <!-- Conversation roll-up: plain text. Own full-width row on mobile. -->
                        <div v-if="conversation" class="order-3 md:order-none w-full md:w-auto flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-gray-500 dark:text-gray-400" data-testid="trace-rollup">
                            <span>{{ conversation.total_turns }} {{ conversation.total_turns === 1 ? 'turn' : 'turns' }}</span>
                            <span v-if="conversation.failed_turns" class="text-red-500">{{ conversation.failed_turns }} failed</span>
                            <span v-if="conversation.sub_agent_runs" class="inline-flex items-center gap-1 text-indigo-600 dark:text-indigo-300" data-testid="trace-rollup-sub-agents">
                                <UIcon name="i-heroicons-user-group" class="w-3.5 h-3.5" />
                                {{ $t('traceModal.subAgents.runsCount', { count: conversation.sub_agent_runs }, conversation.sub_agent_runs) }}
                            </span>
                            <span v-if="conversation.negative_feedback_turns" class="text-amber-600">{{ conversation.negative_feedback_turns }} negative</span>
                            <span v-if="problemTurns" class="text-red-700 dark:text-red-400" data-testid="trace-rollup-problems">{{ $t(problemTurns === 1 ? 'judge.turnsWithProblemsOne' : 'judge.turnsWithProblemsMany', { n: problemTurns }) }}</span>
                            <span v-if="conversation.total_llm_tokens" class="inline-flex items-center gap-1" :title="$t('traceModal.llmUsageTooltip')">
                                <UIcon name="i-heroicons-cpu-chip" class="w-3.5 h-3.5" />
                                {{ $t('traceModal.tokensCount', { count: formatTokens(conversation.total_llm_tokens) }) }}
                            </span>
                            <span v-if="conversation.total_llm_cost_usd" class="font-medium text-gray-600 dark:text-gray-300" :title="$t('traceModal.llmUsageTooltip')">
                                {{ formatCost(conversation.total_llm_cost_usd) }}
                            </span>
                        </div>
                        <div class="order-2 md:order-none flex items-center gap-1 md:gap-3 flex-shrink-0">
                        <UDropdown
                            v-if="conversation"
                            :items="exportItems"
                            :popper="{ placement: 'bottom-end' }"
                            :ui="{ width: 'w-64', item: { size: 'text-xs', padding: 'px-3 py-2' } }"
                        >
                            <UButton
                                color="gray"
                                variant="ghost"
                                size="xs"
                                :icon="isExporting ? undefined : 'i-heroicons-arrow-down-tray'"
                                :loading="isExporting"
                                :aria-label="$t('traceModal.export.button')"
                                data-testid="trace-export-button"
                            ><span class="hidden md:inline">{{ $t('traceModal.export.button') }}</span></UButton>
                        </UDropdown>
                        <UButton
                            color="gray"
                            variant="ghost"
                            icon="i-heroicons-x-mark-20-solid"
                            data-testid="trace-close-button"
                            @click="closeModal"
                        />
                        </div>
                    </div>
                </div>
            </template>

            <!-- Content: conversation rail + per-turn detail.
                 Cap to the viewport (header ≈ 70px + modal margins) so the card
                 never outgrows the screen — otherwise UModal's overlay becomes
                 scrollable and the whole modal scrolls like a page. -->
            <!-- Mobile: one pane at a time, switched by these tabs. -->
            <div class="md:hidden flex border-b border-gray-200 dark:border-gray-800" role="tablist" data-testid="trace-mobile-tabs">
                <button v-for="tab in mobileTabs" :key="tab.key" type="button" role="tab"
                        :aria-selected="mobilePane === tab.key"
                        :data-testid="`trace-tab-${tab.key}`"
                        :class="['flex-1 py-2.5 text-xs font-medium border-b-2 -mb-px transition-colors',
                                 mobilePane === tab.key ? 'border-blue-500 text-blue-600 dark:text-blue-400' : 'border-transparent text-gray-500 dark:text-gray-400']"
                        @click="mobilePane = tab.key">
                    {{ tab.label }}
                </button>
            </div>
            <div class="flex-1 min-h-0 md:flex-none md:h-[620px] md:max-h-[calc(100vh-180px)] flex pb-[env(safe-area-inset-bottom)] md:pb-0">
                <!-- Pane A: whole conversation, rendered like the chat -->
                <div :class="['w-full md:w-[40%] flex-shrink-0 md:border-e border-gray-200 dark:border-gray-800 flex-col min-h-0 md:flex', mobilePane === 'chat' ? 'flex' : 'hidden']">
                    <div class="hidden md:flex px-4 py-2.5 border-b border-gray-200 dark:border-gray-800 text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400 items-center justify-between">
                        <span>Conversation</span>
                        <span v-if="conversation" class="text-ink-muted normal-case tracking-normal">{{ conversation.total_turns }}</span>
                    </div>
                    <div v-if="isConvLoading" class="flex-1 flex items-center justify-center">
                        <Spinner class="w-5 h-5 text-ink-muted" />
                    </div>
                    <div v-else ref="railEl" class="relative flex-1 min-h-0 overflow-y-auto overscroll-contain px-4 py-4 space-y-5">
                        <div v-for="(turn, i) in turns" :key="turn.completion_id || i"
                             :data-completion-id="turn.completion_id || ''"
                             :class="['rounded-lg px-1.5 py-1.5 transition-colors', turn.completion_id === selectedCompletionId ? 'bg-blue-50/40 dark:bg-blue-950/20 ring-1 ring-blue-100 dark:ring-blue-900' : (selectedParentTurn && selectedParentTurn.completion_id === turn.completion_id ? 'ring-1 ring-indigo-100 dark:ring-indigo-500/30' : '')]">
                            <!-- Machine turn (e.g. agent check-in): the prompt is the
                                 hidden trigger, not something the user typed. -->
                            <div v-if="turn.trigger_source" class="flex items-center gap-1.5 mb-1.5 text-2xs text-indigo-600 dark:text-indigo-300" :data-testid="`trace-machine-turn-${turn.trigger_source}`">
                                <UIcon :name="machineTurnIcon(turn)" class="w-3.5 h-3.5" />
                                <span class="font-medium">{{ machineTurnLabel(turn) }}</span>
                            </div>
                            <!-- The turn used a private connection and belongs to
                                 someone else: which tools ran, not what was said. -->
                            <div v-if="turn.content_withheld" data-testid="trace-private-turn"
                                 class="mb-2 rounded-lg border border-dashed border-line-strong bg-surface-subtle px-3 py-2.5 cursor-pointer"
                                 @click="selectTurn(turn)">
                                <div class="flex items-start gap-2">
                                    <UIcon name="i-heroicons-lock-closed" class="w-4 h-4 flex-shrink-0 mt-px text-ink-muted" />
                                    <div class="min-w-0">
                                        <div class="text-xs font-medium text-ink">{{ $t('traceModal.privateContent.title') }}</div>
                                        <div class="mt-0.5 text-2xs text-ink-muted leading-snug">{{ $t('traceModal.privateContent.turnHint') }}</div>
                                        <div v-if="(turn.tool_names || []).length" class="mt-1.5 flex flex-wrap gap-1" data-testid="trace-private-turn-tools">
                                            <span v-for="name in turn.tool_names" :key="name" class="px-1.5 py-0.5 rounded bg-surface border border-line text-2xs font-mono text-ink-2" dir="ltr">{{ name }}</span>
                                        </div>
                                    </div>
                                </div>
                            </div>
                            <!-- User bubble -->
                            <div v-else class="flex justify-end mb-2">
                                <div :class="['max-w-[88%] rounded-xl px-3 py-2 text-sm whitespace-pre-line break-words', turn.trigger_source ? 'bg-indigo-50/60 dark:bg-indigo-500/10 text-gray-600 dark:text-gray-300 line-clamp-4' : 'bg-gray-100 dark:bg-gray-800 text-gray-900 dark:text-gray-100']" dir="auto">{{ turn.user_prompt || '—' }}</div>
                            </div>
                            <!-- Assistant blocks -->
                            <div class="space-y-2">
                                <div v-for="block in chatBlocks(turn)" :key="block.id"
                                     @click="onChatBlockClick(turn, block)"
                                     :class="[
                                        'rounded-lg border px-3 py-2 cursor-pointer transition-colors',
                                        selectedItem?.id === block.id && turn.completion_id === selectedCompletionId
                                            ? 'border-blue-300 dark:border-blue-700 bg-blue-50/60 dark:bg-blue-950/40'
                                            : 'border-gray-200 dark:border-gray-800 hover:border-gray-300 dark:hover:border-gray-700'
                                     ]">
                                    <div class="flex items-center gap-1.5">
                                        <UIcon :name="getStatusIcon(block.status)" :class="getStatusIconClass(traceBlockStatus(block))" />
                                        <span class="text-xs font-medium text-gray-800 dark:text-gray-200 truncate">{{ chatBlockTitle(block) }}</span>
                                        <span v-if="traceBlockStatus(block) === AWAITING_APPROVAL" class="ms-auto text-2xs text-amber-700 dark:text-amber-400 flex-shrink-0" data-testid="trace-awaiting-approval">{{ $t('traceModal.awaitingApproval') }}</span>
                                        <span v-else-if="chatBlockDurationMs(block) != null" class="ms-auto text-2xs text-ink-muted font-mono flex-shrink-0">{{ formatDuration(chatBlockDurationMs(block) || 0) }}</span>
                                    </div>
                                    <div v-if="block.reasoning" v-text-dir.align class="text-2xs text-ink-muted mt-1 line-clamp-3 leading-snug whitespace-pre-line">{{ block.reasoning }}</div>
                                    <div v-if="block.content" class="mt-1.5 text-xs text-gray-700 dark:text-gray-300 markdown-wrapper">
                                        <MarkdownRender :content="stripCitations(block.content)" :final="true" :typewriter="false" :render-code-blocks-as-pre="true" class="markdown-content" />
                                    </div>
                                    <div v-if="block.tool_execution" class="mt-2 min-w-0 overflow-x-auto" @click.stop="onChatBlockClick(turn, block)">
                                        <component
                                            v-if="shouldUseToolComponent(block.tool_execution)"
                                            :is="getToolComponent(block.tool_execution.tool_name)"
                                            :tool-execution="block.tool_execution"
                                            v-bind="block.tool_execution.tool_name === 'decision' ? { showUnchanged: true } : {}"
                                            @editQuery="openQueryEditor"
                                        />
                                        <GenericTool v-else :tool-execution="block.tool_execution" />
                                    </div>
                                </div>
                                <!-- Sub-agents this turn launched, grouped by wave. Each
                                     child is its own run; click opens its trace. -->
                                <div v-for="wave in wavesForTurn(turn)" :key="wave.id" class="rounded-lg border border-indigo-100 dark:border-indigo-500/30 bg-indigo-50/30 dark:bg-indigo-500/5 px-2 py-1.5" :data-testid="`trace-sub-agent-wave-${wave.number}`">
                                    <div class="flex items-center gap-1.5 px-1 pb-1 text-2xs font-medium text-indigo-700 dark:text-indigo-300">
                                        <UIcon name="i-heroicons-user-group" class="w-3.5 h-3.5" />
                                        <span>{{ $t('traceModal.subAgents.wave', { n: wave.number, count: wave.children.length }, wave.children.length) }}</span>
                                    </div>
                                    <button v-for="child in wave.children" :key="String(child.completion_id || child.agent_execution_id)" type="button"
                                            data-testid="trace-sub-agent-row"
                                            :data-completion-id="child.completion_id || ''"
                                            :class="['w-full text-start flex items-center gap-1.5 rounded-md ps-3 pe-2 py-1 text-xs transition-colors border',
                                                     child.completion_id === selectedCompletionId ? 'border-blue-300 bg-blue-50/70 dark:bg-blue-950/40' : 'border-transparent hover:bg-white/70 dark:hover:bg-gray-800/60']"
                                            @click="selectTurn(child)">
                                        <UIcon :name="getStatusIcon(childStatus(child))" :class="getStatusIconClass(childStatus(child))" />
                                        <bdi class="truncate font-medium text-gray-800 dark:text-gray-200">{{ child.sub_agent?.title || '—' }}</bdi>
                                        <span v-if="child.sub_agent?.outcome" :class="['flex-shrink-0 px-1.5 rounded text-2xs font-medium', outcomeChipClass(child.sub_agent.outcome)]">{{ $t(`tools.delegate.outcomes.${child.sub_agent.outcome}`, child.sub_agent.outcome) }}<template v-if="typeof child.sub_agent.confidence === 'number'"> · {{ Math.round(child.sub_agent.confidence * 100) }}%</template></span>
                                        <span v-else class="flex-shrink-0 text-2xs text-ink-muted">{{ $t(`tools.delegate.status.${child.sub_agent?.status}`, child.sub_agent?.status || child.status) }}</span>
                                        <span class="ms-auto flex-shrink-0 text-2xs text-ink-muted font-mono" dir="ltr">
                                            <template v-if="child.sub_agent?.steps_used != null">{{ child.sub_agent.steps_used }}<template v-if="child.sub_agent?.max_steps">/{{ child.sub_agent.max_steps }}</template> · </template>{{ child.total_duration_ms != null ? formatDuration(child.total_duration_ms) : '—' }}
                                        </span>
                                    </button>
                                </div>
                                <!-- Turn meta -->
                                <div class="flex items-center gap-1.5 ps-1 text-2xs text-ink-muted">
                                    <span :class="statusTextClass(traceTurnStatus(turn))">{{ statusLabel(traceTurnStatus(turn)) }}</span>
                                    <template v-if="turn.total_duration_ms != null"><span>·</span><span>{{ formatDuration(turn.total_duration_ms) }}</span></template>
                                    <template v-if="turn.feedback_status !== 'none'"><span>·</span><span :class="turn.feedback_status === 'positive' ? 'text-green-600' : 'text-red-500'">{{ turn.feedback_status }}</span></template>
                                    <template v-if="turnProblems(turn)"><span>·</span><span class="inline-flex items-center gap-0.5 text-red-700 dark:text-red-400" data-testid="turn-judge-flag"><UIcon name="i-heroicons-flag" class="w-3 h-3" />{{ $t(turnProblems(turn) === 1 ? 'judge.issuesOne' : 'judge.issuesMany', { n: turnProblems(turn) }) }}</span></template>
                                </div>
                                <!-- Agent check-ins this turn planned (or declined) -->
                                <CheckinTraceCard v-for="c in checkinsForTurn(turn)" :key="c.id" :checkin="c" />
                            </div>
                        </div>
                        <!-- Scoped agent manager: turns from the first one that
                             reached an agent they don't manage are withheld. -->
                        <div v-if="conversation?.hidden_turns" data-testid="trace-hidden-turns"
                             class="flex items-start gap-2 rounded-lg border border-dashed border-gray-300 dark:border-gray-700 px-3 py-2 text-xs text-ink-muted">
                            <UIcon name="i-heroicons-eye-slash" class="w-4 h-4 flex-shrink-0 mt-px" />
                            <span>{{ $t('traceModal.hiddenTurns', { count: conversation.hidden_turns }, conversation.hidden_turns) }}</span>
                        </div>
                        <div v-if="!turns.length && !conversation?.hidden_turns" class="text-xs text-ink-muted text-center py-8">No turns yet</div>
                    </div>
                </div>

                <!-- Pane B: timeline (focused turn) -->
                <div :class="['w-full md:w-[260px] flex-shrink-0 md:border-e border-gray-200 dark:border-gray-800 flex-col min-h-0 md:flex', mobilePane === 'timeline' ? 'flex' : 'hidden']">
                    <div class="hidden md:block px-4 py-2.5 border-b border-gray-200 dark:border-gray-800 text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400">Timeline</div>
                    <div v-if="isLoading" class="flex-1 flex items-center justify-center"><Spinner class="w-5 h-5 text-ink-muted" /></div>
                    <div v-else-if="!visibleLeftItems.length" class="flex-1 flex items-center justify-center text-xs text-ink-muted px-4 text-center">Select a turn</div>
                    <div v-else class="relative flex-1 min-h-0 overflow-y-auto overscroll-contain p-3 space-y-1">
                        <template v-for="item in visibleLeftItems" :key="item.id">
                            <div v-if="item.kind === 'section'"
                                 class="px-1 py-1 flex items-center gap-1 cursor-pointer text-2xs text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-300 select-none"
                                 @click="toggleHarnessCollapsed()">
                                <UIcon :name="harnessCollapsed ? 'i-heroicons-chevron-right-20-solid' : 'i-heroicons-chevron-down-20-solid'" class="w-3 h-3 rtl-flip" />
                                <span>{{ item.title }}</span><span class="text-ink-muted">· {{ harnessCount }}</span>
                            </div>
                            <div v-else-if="item.kind === 'label'" class="px-1 py-1 flex items-center gap-1 text-2xs text-ink-muted select-none" data-testid="trace-prehook-header">
                                <UIcon name="i-heroicons-bolt" class="w-3 h-3" />
                                <span>{{ item.title }}</span><span>· {{ item.count }}</span>
                            </div>
                            <div v-else-if="item.kind === 'timing'" class="px-2 py-1.5" :data-testid="'timing-row-' + item.id">
                                <div class="flex items-center gap-1.5">
                                    <UIcon name="i-heroicons-cog-6-tooth" class="w-4 h-4 text-ink-muted" />
                                    <span class="text-2xs text-gray-500 dark:text-gray-400 truncate flex-1" :title="$t('traceModal.setupTooltip')">{{ item.title }}</span>
                                    <span class="text-2xs text-ink-muted font-mono flex-shrink-0">{{ formatDuration(item.durationMs) }}</span>
                                </div>
                                <div class="mt-1 h-1.5 rounded bg-gray-100 dark:bg-gray-800 overflow-hidden relative">
                                    <div v-for="(seg, si) in item.segments" :key="si" :class="['absolute inset-y-0', segmentClass(seg)]" :style="segmentStyle(seg)"></div>
                                </div>
                            </div>
                            <button v-else type="button" @click="selectLeftItem(item)"
                                :class="[
                                    'w-full text-start rounded-md px-2 py-1.5 border',
                                    selectedItem?.id === item.id ? 'border-blue-400 bg-blue-50 dark:bg-blue-950' : 'border-transparent hover:bg-gray-50 dark:hover:bg-gray-800/50',
                                    (item.phase === 'knowledge_harness' || item.phase === 'prehook') ? 'ms-3' : ''
                                ]">
                                <div class="flex items-center gap-1.5">
                                    <UIcon :name="getLeftItemIcon(item)" :class="getLeftItemIconClass(item)" />
                                    <span class="text-2xs text-gray-700 dark:text-gray-300 truncate flex-1">{{ item.title }}</span>
                                    <span v-if="getItemDurationMs(item) !== null" class="text-2xs text-ink-muted font-mono flex-shrink-0">{{ formatDuration(getItemDurationMs(item) || 0) }}</span>
                                </div>
                                <div v-if="stepTimingFor(item)" class="mt-1 h-1.5 rounded bg-gray-100 dark:bg-gray-800 overflow-hidden relative" data-testid="step-timing-bar">
                                    <div v-for="(seg, si) in stepTimingFor(item)!.segments" :key="si"
                                         :class="['absolute inset-y-0', segmentClass(seg)]" :style="segmentStyle(seg)"
                                         :title="`${$t('traceModal.segment_' + seg.kind)} · ${formatDuration(seg.ms)}`"></div>
                                </div>
                                <div v-if="stepTimingFor(item)" class="mt-0.5 flex items-center gap-2 text-2xs text-ink-muted font-mono">
                                    <span v-if="stepTimingFor(item)!.plannerMs != null">{{ $t('traceModal.plannerShort') }} {{ formatDuration(stepTimingFor(item)!.plannerMs || 0) }}</span>
                                    <span v-if="stepTimingFor(item)!.toolMs != null">{{ $t('traceModal.toolShort') }} {{ formatDuration(stepTimingFor(item)!.toolMs || 0) }}</span>
                                </div>
                                <!-- The rate sits at the row's end, and wraps to a line of its own when the row is too narrow (long units, e.g. Hebrew). -->
                                <div v-if="stepTimingFor(item)?.inTokens != null" class="flex flex-wrap items-baseline gap-x-2 text-2xs text-ink-muted font-mono" data-testid="step-tokens-short">
                                    <span class="truncate" :title="$t('traceModal.stepTokensTooltip')">{{ $t('traceModal.tokensInOut', { input: formatTokens(stepTimingFor(item)!.inTokens || 0), output: formatTokens(stepTimingFor(item)!.outTokens || 0) }) }}</span>
                                    <span v-if="stepTimingFor(item)!.tokensPerSec != null" class="ms-auto whitespace-nowrap" :title="$t('traceModal.outputSpeedTooltip')" data-testid="step-speed-short">{{ $t('traceModal.tokensPerSecond', { rate: formatSpeed(stepTimingFor(item)!.tokensPerSec) }) }}</span>
                                </div>
                            </button>
                        </template>
                        <!-- Unplaced time, so the rows reconcile with the run total -->
                        <div v-if="overheadMs" class="px-2 py-1.5" data-testid="timing-overhead-row">
                            <div class="flex items-center gap-1.5">
                                <UIcon name="i-heroicons-ellipsis-horizontal-circle" class="w-4 h-4 text-ink-muted" />
                                <span class="text-2xs text-gray-500 dark:text-gray-400 truncate flex-1" :title="$t('traceModal.overheadTooltip')">{{ $t('traceModal.overhead') }}</span>
                                <span class="text-2xs text-ink-muted font-mono flex-shrink-0">{{ formatDuration(overheadMs) }}</span>
                            </div>
                        </div>
                        <!-- Legend -->
                        <div v-if="stepTimings.size" class="px-2 pt-2 mt-1 border-t border-gray-100 dark:border-gray-800 flex flex-wrap items-center gap-x-3 gap-y-1 text-2xs text-gray-500 dark:text-gray-400">
                            <span class="inline-flex items-center gap-1"><span class="w-2 h-2 rounded-sm bg-purple-400"></span>{{ $t('traceModal.segment_planner') }}</span>
                            <span class="inline-flex items-center gap-1"><span class="w-2 h-2 rounded-sm bg-purple-200 dark:bg-purple-300/60"></span>{{ $t('traceModal.segment_tool_llm') }}</span>
                            <span class="inline-flex items-center gap-1"><span class="w-2 h-2 rounded-sm bg-amber-400"></span>{{ $t('traceModal.segment_tool_exec') }}</span>
                        </div>
                    </div>
                </div>

                <!-- Pane C: expanded block -->
                <div :class="['flex-1 min-w-0 flex-col min-h-0 md:flex', mobilePane === 'detail' ? 'flex' : 'hidden']">
                    <!-- Per-turn summary strip -->
                    <div v-if="selectedTurn" class="px-4 md:px-5 py-2.5 border-b border-gray-200 dark:border-gray-800 flex items-center gap-2 flex-wrap">
                        <span :class="['inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs font-medium', statusChipClass(selectedTurn.status)]" data-testid="trace-turn-status">
                            <UIcon :name="getStatusIcon(selectedTurn.status)" class="w-3.5 h-3.5" />
                            {{ traceTurnStatus(selectedTurn) === AWAITING_APPROVAL ? $t('traceModal.awaitingApproval') : selectedTurn.status }}
                        </span>
                        <span v-if="selectedTurn.total_tools" class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-gray-100 dark:bg-gray-800 text-xs text-gray-600 dark:text-gray-400">
                            <UIcon name="i-heroicons-wrench" class="w-3.5 h-3.5" />
                            {{ selectedTurn.total_successful_tools }}/{{ selectedTurn.total_tools }} tools
                        </span>
                        <span v-if="traceData?.timing_breakdown?.total_duration_ms != null" class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-gray-100 dark:bg-gray-800 text-xs text-gray-600 dark:text-gray-400">
                            <UIcon name="i-heroicons-clock" class="w-3.5 h-3.5" />
                            {{ formatDuration(traceData.timing_breakdown.total_duration_ms) }}
                        </span>
                        <span v-if="selectedTurnSplit" class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-gray-100 dark:bg-gray-800 text-xs text-gray-600 dark:text-gray-400 nums" :title="selectedTurnSplit.full ? $t('traceModal.turnUsageTooltip') : $t('traceModal.turnTokensTooltip')" data-testid="turn-tokens-split">
                            <UIcon name="i-heroicons-cpu-chip" class="w-3.5 h-3.5" />
                            {{ $t('traceModal.tokensInOut', { input: formatTokens(selectedTurnSplit.input), output: formatTokens(selectedTurnSplit.output) }) }}
                        </span>
                        <span v-else-if="selectedTurnTokens" class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-gray-100 dark:bg-gray-800 text-xs text-gray-600 dark:text-gray-400" :title="selectedTurnHasFullUsage ? $t('traceModal.turnUsageTooltip') : $t('traceModal.turnTokensTooltip')">
                            <UIcon name="i-heroicons-cpu-chip" class="w-3.5 h-3.5" />
                            {{ $t('traceModal.tokensCount', { count: formatTokens(selectedTurnTokens) }) }}
                        </span>
                        <button v-if="traceData" type="button" data-testid="turn-model"
                                class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-gray-100 dark:bg-gray-800 text-xs text-gray-600 dark:text-gray-400 disabled:cursor-default"
                                :disabled="!runModels.length" :aria-expanded="showRunModels"
                                :title="noAgentStep ? $t('traceModal.noAgentStepTooltip') : primaryModelId ? $t('traceModal.modelsHeading') : $t('traceModal.modelUnknownTooltip')"
                                @click="showRunModels = !showRunModels">
                            <UIcon name="i-heroicons-sparkles" class="w-3.5 h-3.5" />
                            <span v-if="noAgentStep">{{ $t('traceModal.noAgentStep') }}</span>
                            <span v-else class="font-mono" dir="ltr">{{ primaryModelId || $t('traceModal.modelUnknown') }}</span>
                            <span v-if="!noAgentStep && runModels.length > 1" class="text-ink-muted">{{ $t('traceModal.modelsMore', { count: runModels.length - 1 }) }}</span>
                            <span v-if="traceData.auto_routed" class="px-1.5 rounded-full bg-amber-100 dark:bg-amber-900/40 text-amber-800 dark:text-amber-300 text-2xs font-medium"
                                  :title="routedModel ? $t('traceModal.autoRoutedTooltip', { model: routedModel.model_id, baseline: routedModel.baseline_model_id || '—' }) : $t('traceModal.autoRoutedRunTooltip')"
                                  data-testid="turn-model-routed">{{ $t('traceModal.autoRouted') }}</span>
                            <UIcon v-if="runModels.length" :name="showRunModels ? 'i-heroicons-chevron-up' : 'i-heroicons-chevron-down'" class="w-3 h-3" />
                        </button>
                        <span v-for="a in traceData?.agents || []" :key="a.id" data-testid="turn-agent" :title="a.name"
                              class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-gray-100 dark:bg-gray-800 text-xs text-gray-600 dark:text-gray-400 max-w-[180px]">
                            <DataSourceIcon :type="a.type" :connector-key="a.connector_key" :icon="a.icon" class="h-3.5 w-3.5 flex-shrink-0" />
                            <span v-text-dir class="truncate">{{ a.name }}</span>
                        </span>
                        <span v-if="selectedTurn.llm_cost_usd" class="inline-flex items-center px-2 py-0.5 rounded-full bg-gray-100 dark:bg-gray-800 text-xs font-medium text-gray-600 dark:text-gray-400" :title="$t('traceModal.turnUsageTooltip')">
                            {{ formatCost(selectedTurn.llm_cost_usd) }}
                        </span>
                        <span v-if="selectedTurn.feedback_status !== 'none'"
                              :class="['inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-xs', selectedTurn.feedback_status === 'positive' ? 'bg-green-50 dark:bg-green-950 text-green-700 dark:text-green-300' : 'bg-red-50 dark:bg-red-950 text-red-700 dark:text-red-300']">
                            <UIcon :name="selectedTurn.feedback_status === 'positive' ? 'i-heroicons-hand-thumb-up' : 'i-heroicons-hand-thumb-down'" class="w-3.5 h-3.5" />
                            {{ selectedTurn.feedback_status }}
                        </span>
                        <!-- AI scoring: the judge's verdict, or the earlier judge's three scores -->
                        <JudgePill v-if="selectedTurn.judgement" :judgement="selectedTurn.judgement" class="ms-auto" />
                        <div v-else-if="isJudgeEnabled && hasTurnScores(selectedTurn)" class="flex items-center gap-1.5 ms-auto">
                            <span v-if="selectedTurn.instructions_effectiveness != null" class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border text-xs bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300 border-blue-200 dark:border-blue-800">
                                <span>Inst</span><span class="font-semibold">{{ selectedTurn.instructions_effectiveness }}/5</span>
                            </span>
                            <span v-if="selectedTurn.context_effectiveness != null" class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border text-xs bg-purple-50 dark:bg-purple-950 text-purple-700 dark:text-purple-300 border-purple-200 dark:border-purple-800">
                                <span>Ctx</span><span class="font-semibold">{{ selectedTurn.context_effectiveness }}/5</span>
                            </span>
                            <span v-if="selectedTurn.response_score != null" class="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border text-xs bg-green-50 dark:bg-green-950 text-green-700 dark:text-green-300 border-green-200 dark:border-green-800">
                                <span>Resp</span><span class="font-semibold">{{ selectedTurn.response_score }}/5</span>
                            </span>
                        </div>
                    </div>
                    <div v-if="selectedTurn && showRunModels && runModels.length" class="px-4 md:px-5 py-2 border-b border-gray-200 dark:border-gray-800 bg-surface-subtle" data-testid="turn-models">
                        <div class="text-2xs uppercase tracking-wide text-ink-muted mb-1">{{ $t('traceModal.modelsHeading') }}</div>
                        <div v-for="m in runModels" :key="m.model_id + (m.provider || '')" class="flex items-center gap-2 text-2xs text-ink-2 py-0.5 nums">
                            <span class="font-mono text-ink truncate min-w-0" dir="ltr" :title="m.model_id">{{ m.model_id }}</span>
                            <span v-if="m.provider" class="text-ink-muted flex-shrink-0">{{ m.provider }}</span>
                            <span v-if="!noAgentStep && m.model_id === primaryModelId" class="flex-shrink-0 px-1.5 rounded-full bg-blue-50 dark:bg-blue-950 text-blue-700 dark:text-blue-300">{{ $t('traceModal.primaryModel') }}</span>
                            <span v-if="m.routed" class="flex-shrink-0 px-1.5 rounded-full bg-amber-100 dark:bg-amber-900/40 text-amber-800 dark:text-amber-300" :title="$t('traceModal.autoRoutedTooltip', { model: m.model_id, baseline: m.baseline_model_id || '—' })">{{ $t('traceModal.autoRouted') }}</span>
                            <span class="ms-auto flex-shrink-0">{{ $t('traceModal.modelCalls', { count: m.calls }, m.calls) }}</span>
                            <span class="font-mono flex-shrink-0">{{ $t('traceModal.tokensInOut', { input: formatTokens(m.input_tokens), output: formatTokens(m.output_tokens) }) }}</span>
                            <span class="font-mono flex-shrink-0">{{ formatCost(m.cost_usd) }}</span>
                        </div>
                    </div>

                    <!-- Private connection, someone else's run: say what is shown and
                         what is not; a full admin may reveal it when the org allows. -->
                    <div v-if="traceData?.content_withheld" data-testid="trace-private-banner"
                         class="px-4 md:px-5 py-2.5 border-b border-amber-200 dark:border-amber-900/60 bg-amber-50/70 dark:bg-amber-950/30 flex items-start gap-2">
                        <UIcon name="i-heroicons-lock-closed" class="w-4 h-4 flex-shrink-0 mt-0.5 text-amber-700 dark:text-amber-400" />
                        <div class="min-w-0 flex-1">
                            <div class="text-xs font-medium text-ink">{{ $t('traceModal.privateContent.title') }}</div>
                            <div class="mt-0.5 text-2xs text-ink-2 leading-snug">{{ $t('traceModal.privateContent.traceHint') }}</div>
                            <div v-if="revealError" class="mt-1 text-2xs text-red-600 dark:text-red-400" role="alert">{{ revealError }}</div>
                        </div>
                        <UButton v-if="traceData.can_reveal && selectedTurn" size="xs" color="amber" variant="soft"
                                 icon="i-heroicons-eye" :loading="isRevealing" data-testid="trace-reveal-button"
                                 :title="$t('traceModal.privateContent.revealHint')"
                                 @click="revealTurn(selectedTurn)">
                            {{ $t('traceModal.privateContent.reveal') }}
                        </UButton>
                    </div>
                    <div v-else-if="selectedTurn && revealed[selectedTurn.completion_id || '']" data-testid="trace-revealed-banner"
                         class="px-4 md:px-5 py-2 border-b border-amber-200 dark:border-amber-900/60 bg-amber-50/70 dark:bg-amber-950/30 flex items-center gap-2 text-2xs text-ink-2">
                        <UIcon name="i-heroicons-eye" class="w-4 h-4 flex-shrink-0 text-amber-700 dark:text-amber-400" />
                        <span>{{ $t('traceModal.privateContent.revealed') }}</span>
                    </div>

                    <div class="relative flex-1 min-h-0 overflow-y-auto overscroll-contain p-4 md:p-5">
                        <!-- Sub-agent run: where it sits in the conversation, what it
                             was asked, its budget and how it ended. -->
                        <template v-if="selectedTurn?.sub_agent">
                            <nav class="mb-3 flex flex-wrap items-center gap-1 text-xs text-ink-muted" data-testid="trace-sub-agent-breadcrumb">
                                <button v-if="selectedParentTurn" type="button" class="hover:text-blue-600 hover:underline" @click="selectTurn(selectedParentTurn)">{{ $t('traceModal.subAgents.turnN', { n: turnNumber(selectedParentTurn) }) }}</button>
                                <UIcon name="i-heroicons-chevron-right-20-solid" class="w-3.5 h-3.5 rtl-flip" />
                                <button v-if="selectedParentTurn" type="button" class="hover:text-blue-600 hover:underline inline-flex items-center gap-1" @click="openDelegateBlock(selectedTurn)">
                                    <span class="font-mono">delegate</span><bdi class="font-medium text-gray-700 dark:text-gray-300">“{{ selectedTurn.sub_agent.title }}”</bdi>
                                </button>
                                <UIcon name="i-heroicons-chevron-right-20-solid" class="w-3.5 h-3.5 rtl-flip" />
                                <span class="text-gray-900 dark:text-gray-100 font-medium">{{ $t('traceModal.subAgents.run') }}</span>
                            </nav>
                            <div class="mb-4 rounded-lg border border-indigo-100 dark:border-indigo-500/30 bg-indigo-50/40 dark:bg-indigo-500/5 px-3 py-2.5 space-y-2" data-testid="trace-sub-agent-card">
                                <div class="flex flex-wrap items-center gap-1.5 text-xs">
                                    <UIcon name="i-heroicons-user-group" class="w-3.5 h-3.5 text-indigo-500" />
                                    <bdi class="font-semibold text-gray-900 dark:text-gray-100">{{ selectedTurn.sub_agent.title }}</bdi>
                                    <span v-if="selectedTurn.sub_agent.outcome" :class="['px-1.5 rounded text-2xs font-medium', outcomeChipClass(selectedTurn.sub_agent.outcome)]">{{ $t(`tools.delegate.outcomes.${selectedTurn.sub_agent.outcome}`, selectedTurn.sub_agent.outcome) }}<template v-if="typeof selectedTurn.sub_agent.confidence === 'number'"> · {{ Math.round(selectedTurn.sub_agent.confidence * 100) }}%</template></span>
                                    <span class="px-1.5 rounded bg-white/70 dark:bg-gray-800 text-2xs text-ink-2">{{ $t('traceModal.subAgents.waveShort', { n: selectedTurn.sub_agent.wave_number || 1 }) }}</span>
                                </div>
                                <dl class="grid grid-cols-[auto,1fr] gap-x-3 gap-y-1 text-xs">
                                    <dt class="text-ink-muted">{{ $t('traceModal.subAgents.profile') }}</dt><dd class="text-gray-800 dark:text-gray-200">{{ selectedTurn.sub_agent.profile }}</dd>
                                    <template v-if="selectedTurn.sub_agent.model"><dt class="text-ink-muted">{{ $t('traceModal.subAgents.model') }}</dt><dd class="font-mono text-gray-800 dark:text-gray-200" dir="ltr">{{ selectedTurn.sub_agent.model }}</dd></template>
                                    <dt class="text-ink-muted">{{ $t('traceModal.subAgents.steps') }}</dt><dd class="font-mono text-gray-800 dark:text-gray-200" dir="ltr">{{ selectedTurn.sub_agent.steps_used ?? '—' }}<template v-if="selectedTurn.sub_agent.max_steps"> / {{ selectedTurn.sub_agent.max_steps }}</template></dd>
                                    <dt class="text-ink-muted">{{ $t('traceModal.subAgents.ended') }}</dt>
                                    <dd class="text-gray-800 dark:text-gray-200">
                                        {{ $t(`tools.delegate.status.${selectedTurn.sub_agent.status}`, selectedTurn.sub_agent.status) }}<template v-if="selectedTurn.sub_agent.exit_reason"> · <span class="font-mono">{{ selectedTurn.sub_agent.exit_reason }}</span></template>
                                        <span v-if="selectedTurn.sub_agent.synthesized" class="ms-1 px-1.5 rounded bg-amber-100 dark:bg-amber-900/40 text-2xs text-amber-800 dark:text-amber-300" :title="$t('tools.delegate.synthesized')">{{ $t('traceModal.subAgents.synthesized') }}</span>
                                    </dd>
                                </dl>
                                <div>
                                    <div class="text-2xs uppercase tracking-wide text-ink-muted mb-0.5">{{ $t('traceModal.subAgents.goal') }}</div>
                                    <p class="text-xs text-gray-800 dark:text-gray-200 whitespace-pre-wrap break-words" dir="auto">{{ selectedTurn.sub_agent.goal }}</p>
                                </div>
                                <details v-if="selectedTurn.sub_agent.context" class="text-xs">
                                    <summary class="cursor-pointer text-2xs uppercase tracking-wide text-ink-muted">{{ $t('traceModal.subAgents.context') }}</summary>
                                    <p class="mt-1 text-gray-700 dark:text-gray-300 whitespace-pre-wrap break-words" dir="auto">{{ selectedTurn.sub_agent.context }}</p>
                                </details>
                                <div v-if="selectedTurn.sub_agent.record" class="pt-1 border-t border-indigo-100 dark:border-indigo-500/30">
                                    <div class="text-2xs uppercase tracking-wide text-ink-muted mb-1 mt-1.5">{{ $t('traceModal.subAgents.record') }}</div>
                                    <SubAgentRecord :record="selectedTurn.sub_agent.record" />
                                </div>
                            </div>
                        </template>
                        <!-- Check-in run: why the judge ran it, before the usual trace -->
                        <div v-if="selectedTurnCheckin" class="mb-4 rounded-lg border border-indigo-100 dark:border-indigo-500/30 bg-indigo-50/40 dark:bg-indigo-500/5 px-3 py-2.5" data-testid="trace-checkin-judge-panel">
                            <div class="flex items-center gap-1.5 text-xs font-medium text-gray-800 dark:text-gray-200">
                                <UIcon name="i-heroicons-scale" class="w-3.5 h-3.5 text-indigo-500" />
                                {{ $t('traceModal.checkin.whyRun') }}
                            </div>
                            <p class="mt-1 text-xs text-gray-700 dark:text-gray-300" dir="auto">{{ selectedTurnCheckin.judge_reason || '—' }}</p>
                            <p v-if="selectedTurnCheckin.judge_focus" class="mt-1 text-xs text-gray-500 dark:text-gray-400" dir="auto"><span class="font-medium">{{ $t('traceModal.checkin.focus') }}:</span> {{ selectedTurnCheckin.judge_focus }}</p>
                        </div>
                        <!-- Loading -->
                        <div v-if="isLoading" class="h-full flex items-center justify-center">
                            <div class="text-center">
                                <Spinner class="w-8 h-8 mx-auto mb-4 text-ink-muted" />
                                <p class="text-sm text-gray-500 dark:text-gray-400">{{ $t('traceModal.loading') }}</p>
                            </div>
                        </div>
                        <!-- Empty -->
                        <div v-else-if="!selectedItem" class="flex items-center justify-center h-full text-gray-500 dark:text-gray-400">
                            <div class="text-center">
                                <UIcon name="i-heroicons-cursor-arrow-rays" class="w-12 h-12 mx-auto mb-4 text-ink-muted" />
                                <p class="text-xs">{{ $t('traceModal.selectItem') }}</p>
                            </div>
                        </div>

                        <div v-else>
                            <!-- Item Header -->
                            <div class="mb-4 flex-shrink-0">
                                <div class="flex flex-wrap items-center gap-y-1.5 mb-2">
                                    <UIcon :name="getSelectedItemIcon()" class="w-4 h-4 me-2 text-gray-600 dark:text-gray-400" />
                                    <h4 class="text-sm font-medium text-gray-900 dark:text-white">{{ getSelectedItemTitle() }}</h4>
                                    <span v-if="selectedItemDataSources.length" class="flex flex-wrap items-center gap-1.5 ms-2">
                                        <span v-for="ds in selectedItemDataSources" :key="ds.id" class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-gray-100 dark:bg-gray-800 text-2xs text-gray-600 dark:text-gray-400">
                                            <DataSourceIcon :type="ds.type" :icon-token="ds.icon_token" :icon="ds.icon" class="w-3.5 h-3.5" />
                                            <span>{{ ds.name || ds.type }}</span>
                                        </span>
                                    </span>
                                </div>
                                <div class="text-xs text-gray-500 dark:text-gray-400">
                                    {{ formatDate(selectedItem.created_at) }}
                                </div>
                            </div>
                            <!-- Block Details (minimal) -->
                            <div class="space-y-4">

                                <!-- Overview: prompt + assessment (judge) + context -->
                                <template v-if="selectedItem.id === 'overview'">
                                    <p v-if="traceData?.folder_names?.length || traceData?.folder_name || traceData?.used_agents?.length" class="mb-2 flex flex-wrap items-center gap-2 text-xs text-ink-muted">
                                        <UIcon name="i-heroicons-folder" /><span>{{ traceData.folder_names?.join(' · ') || traceData.folder_name }}</span>
                                        <span v-for="name in traceData.used_agents" :key="name" class="rounded bg-gray-100 px-2 dark:bg-gray-800">{{ name }}</span>
                                    </p>
                                    <!-- User prompt -->
                                    <div class="text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-1">{{ $t('traceModal.userPrompt') }}</div>
                                    <pre v-text-dir.align class="text-xs text-gray-900 dark:text-gray-100 font-sans whitespace-pre-wrap break-words" style="unicode-bidi: plaintext; text-align: start;">{{ traceData?.head_prompt_snippet || '—' }}</pre>

                                    <!-- Assessment (judge) -->
                                    <TraceJudgement
                                        v-if="selectedTurn?.judgement"
                                        :judgement="selectedTurn.judgement"
                                        :steps="judgeSteps"
                                        :has-next="!!nextTurn"
                                        @open-step="openJudgedStep"
                                        @open-next="nextTurn && selectTurn(nextTurn)"
                                    />
                                    <div v-else-if="isJudgeEnabled && assessmentRows.length" class="mt-4">
                                        <div class="text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-2">{{ $t('judge.earlier') }}</div>
                                        <p class="text-xs text-ink-muted -mt-1 mb-2">{{ $t('judge.earlierHint') }}</p>
                                        <div class="space-y-2.5">
                                            <div v-for="row in assessmentRows" :key="row.key">
                                                <div class="flex items-center gap-2 text-xs">
                                                    <span class="w-24 md:w-28 text-gray-500 dark:text-gray-400 flex-shrink-0">{{ row.label }}</span>
                                                    <div class="flex-1 h-1.5 rounded bg-gray-100 dark:bg-gray-800 overflow-hidden">
                                                        <div class="h-full" :class="row.bar" :style="{ width: (row.score / 5 * 100) + '%' }"></div>
                                                    </div>
                                                    <span class="font-semibold w-7 text-end" :class="row.text">{{ row.score }}/5</span>
                                                </div>
                                                <div v-if="row.reasoning" v-text-dir.align class="text-2xs text-gray-500 dark:text-gray-400 mt-1 ps-[6.5rem] md:ps-[7.5rem] leading-snug">{{ row.reasoning }}</div>
                                            </div>
                                        </div>
                                    </div>

                                    <!-- User memory for this turn: injected entries, memory tool calls,
                                         refusals. Entry text only when the viewer owns the memory. -->
                                    <div v-if="selectedTurn?.memory" class="mt-4" data-testid="trace-memory">
                                        <div class="text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-2 flex items-center gap-1.5">
                                            <UIcon name="i-heroicons-bookmark" class="w-3.5 h-3.5" />
                                            {{ $t('traceModal.memory.title') }}
                                            <span class="normal-case tracking-normal text-ink-muted">· {{ $t('traceModal.memory.summary', { injected: selectedTurn.memory.injected.length, total: selectedTurn.memory.total_entries, chars: selectedTurn.memory.chars }) }}</span>
                                        </div>
                                        <p v-if="!selectedTurn.memory.owner_view" class="text-2xs text-ink-muted mb-2 flex items-center gap-1">
                                            <UIcon name="i-heroicons-lock-closed" class="w-3 h-3" />{{ $t('traceModal.memory.privateNote') }}
                                        </p>
                                        <div class="space-y-1">
                                            <div v-for="(m, mi) in selectedTurn.memory.injected" :key="'inj' + mi" class="flex items-start gap-2 text-xs px-2 py-1 rounded bg-gray-50 dark:bg-gray-900">
                                                <span class="font-mono text-2xs text-ink-muted shrink-0 mt-px">[{{ m.handle }}]</span>
                                                <span class="text-2xs px-1.5 py-0.5 rounded shrink-0" :class="m.tier === 'matched' ? 'bg-blue-100 dark:bg-blue-950 text-blue-700 dark:text-blue-300' : 'bg-green-100 dark:bg-green-950 text-green-700 dark:text-green-300'">{{ $t(`traceModal.memory.tier.${m.tier === 'matched' ? 'matched' : 'always'}`) }}</span>
                                                <UIcon v-if="m.dated" name="i-heroicons-calendar" class="w-3 h-3 text-ink-muted shrink-0 mt-0.5" />
                                                <span v-if="m.text" class="text-gray-700 dark:text-gray-300 break-words" dir="auto">{{ m.text }}</span>
                                            </div>
                                            <div v-for="(c, ci) in selectedTurn.memory.tool_calls" :key="'call' + ci" class="flex items-start gap-2 text-xs px-2 py-1 rounded bg-gray-50 dark:bg-gray-900">
                                                <UIcon :name="c.success ? 'i-heroicons-check-circle' : 'i-heroicons-x-circle'" :class="['w-3.5 h-3.5 shrink-0 mt-px', c.success ? 'text-green-500' : 'text-red-500']" />
                                                <span class="font-mono text-2xs text-gray-600 dark:text-gray-400 shrink-0 mt-px">{{ c.tool }}<template v-if="c.action">·{{ c.action }}</template></span>
                                                <span v-if="c.handle" class="font-mono text-2xs text-ink-muted shrink-0 mt-px">[{{ c.handle }}]</span>
                                                <span v-if="c.text" class="text-gray-700 dark:text-gray-300 break-words" dir="auto">{{ c.text }}</span>
                                            </div>
                                            <div v-for="(r, ri) in selectedTurn.memory.refusals" :key="'ref' + ri" class="flex items-start gap-2 text-xs px-2 py-1 rounded bg-amber-50 dark:bg-amber-950/40">
                                                <UIcon name="i-heroicons-no-symbol" class="w-3.5 h-3.5 shrink-0 mt-px text-amber-600" />
                                                <span class="text-2xs text-amber-700 dark:text-amber-400 shrink-0 mt-px">{{ $t('traceModal.memory.refused') }} · {{ r.code }}</span>
                                                <span v-if="r.text" class="text-gray-700 dark:text-gray-300 break-words" dir="auto">{{ r.text }}</span>
                                            </div>
                                        </div>
                                    </div>

                                    <!-- Context (schemas / instructions / observations) -->
                                    <div v-if="traceData?.head_context_snapshot" class="mt-4">
                                        <div class="text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-2">{{ $t('traceModal.context') }}</div>
                                        <ContextBrowser
                                            :context-data="traceData.head_context_snapshot.context_view_json || {}"
                                            :build="traceData?.build"
                                        />
                                    </div>
                                </template>

                                <!-- Instructions summary detail -->
                                <template v-else-if="selectedItem.kind === 'instructions'">
                                    <div v-if="instructionsSummaryItems.length">
                                        <!-- Summary counts -->
                                        <div class="flex items-center gap-3 mb-3 text-xs text-gray-600 dark:text-gray-400">
                                            <span class="font-medium">{{ $t('traceModal.instructionsCount', { count: instructionsSummaryItems.length }) }}</span>
                                            <span v-if="instructionsAlwaysCount" class="text-2xs px-1.5 py-0.5 rounded bg-green-100 dark:bg-green-950 text-green-700 dark:text-green-300">{{ $t('traceModal.alwaysCount', { count: instructionsAlwaysCount }) }}</span>
                                            <span v-if="instructionsIntelligentCount" class="text-2xs px-1.5 py-0.5 rounded bg-blue-100 dark:bg-blue-950 text-blue-700 dark:text-blue-300">{{ $t('traceModal.intelligentCount', { count: instructionsIntelligentCount }) }}</span>
                                        </div>
                                        <!-- Collapsible list -->
                                        <div class="space-y-1">
                                            <div v-for="ins in instructionsSummaryItems" :key="ins.id"
                                                 class="flex items-center gap-2 text-xs text-gray-700 dark:text-gray-300 px-2 py-1.5 rounded bg-gray-50 dark:bg-gray-900 hover:bg-gray-100 dark:hover:bg-gray-800/70 cursor-pointer"
                                                 @click="emit('openInstruction', ins.id)">
                                                <UIcon name="i-heroicons-cube" class="w-3 h-3 text-indigo-500 flex-shrink-0" />
                                                <span class="font-medium flex-1 truncate">{{ ins.title || truncateText(ins.text || '', 60) }}</span>
                                                <span v-if="ins.category" class="text-2xs px-1.5 py-0.5 rounded bg-gray-200 dark:bg-gray-800 text-gray-600 dark:text-gray-400 flex-shrink-0">{{ ins.category }}</span>
                                                <span class="text-2xs px-1.5 py-0.5 rounded flex-shrink-0"
                                                      :class="ins.load_mode === 'always' ? 'bg-green-100 dark:bg-green-950 text-green-700 dark:text-green-300' : ins.load_mode === 'intelligent' ? 'bg-blue-100 dark:bg-blue-950 text-blue-700 dark:text-blue-300' : 'bg-surface-muted text-ink-muted'">
                                                    {{ getLoadModeLabel(ins.load_mode) }}
                                                </span>
                                            </div>
                                        </div>
                                    </div>
                                    <div v-else class="text-xs text-gray-500 dark:text-gray-400">{{ $t('traceModal.noInstructions') }}</div>
                                </template>

                                <!-- Decision details (minimal) -->
                                <template v-else>
                                    <!-- Feedback details -->
                                    <div v-if="selectedItem.kind === 'feedback'">
                                        <div class="text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-1">{{ $t('traceModal.feedback') }}</div>
                                        <div class="flex items-center space-x-2 mb-2">
                                            <span class="inline-flex px-2 py-1 text-xs font-medium rounded-full"
                                                  :class="(selectedItem.direction || 0) > 0 ? 'bg-green-100 dark:bg-green-950 text-green-800 dark:text-green-300' : (selectedItem.direction || 0) < 0 ? 'bg-red-100 dark:bg-red-950 text-red-800 dark:text-red-300' : 'bg-surface-muted text-ink-2'">
                                                {{ (selectedItem.direction || 0) > 0 ? $t('traceModal.positive') : (selectedItem.direction || 0) < 0 ? $t('traceModal.negative') : $t('traceModal.neutral') }}
                                            </span>
                                            <span class="text-xs text-gray-500 dark:text-gray-400">{{ formatDate(selectedItem.created_at) }}</span>
                                        </div>
                                        <div v-if="selectedItem.message">
                                            <div class="text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-1">{{ $t('traceModal.message') }}</div>
                                            <pre v-text-dir.align class="text-xs text-gray-900 dark:text-gray-100 whitespace-pre-wrap font-sans leading-relaxed break-words [overflow-wrap:anywhere]" style="unicode-bidi: plaintext; text-align: start;">{{ selectedItem.message }}</pre>
                                        </div>
                                    </div>
                                    <!-- Non-feedback details -->
                                    <div v-else>
                                        <div v-if="selectedItem.reasoning || selectedItem.plan_decision?.reasoning">
                                            <div class="text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-1">{{ $t('traceModal.reasoning') }}</div>
                                            <pre v-text-dir.align class="text-xs text-gray-900 dark:text-gray-100 whitespace-pre-wrap font-sans leading-relaxed break-words [overflow-wrap:anywhere]" style="unicode-bidi: plaintext; text-align: start;">{{ selectedItem.reasoning || selectedItem.plan_decision?.reasoning }}</pre>
                                        </div>
                                        <div>
                                            <div class="text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-1">{{ $t('traceModal.content') }}</div>
                                            <pre v-text-dir.align class="text-xs text-gray-900 dark:text-gray-100 whitespace-pre-wrap font-sans leading-relaxed break-words [overflow-wrap:anywhere]" style="unicode-bidi: plaintext; text-align: start;">{{ selectedItem.content || selectedItem.plan_decision?.assistant || $t('traceModal.noContent') }}</pre>
                                        </div>

                                        <!-- Step timing: planner LLM + tool -->
                                        <div v-if="selectedStepTiming" class="mt-4" data-testid="step-timing-detail">
                                            <div class="text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-2">{{ $t('traceModal.stepTiming') }}</div>
                                            <div class="space-y-1 text-2xs">
                                                <div v-for="row in selectedStepTimingRows" :key="row.key" class="flex items-center gap-2" :class="row.indent ? 'ps-4' : ''">
                                                    <span class="w-24 md:w-32 truncate" :class="row.indent ? 'text-gray-500 dark:text-gray-400' : 'text-gray-700 dark:text-gray-300 font-medium'">{{ row.label }}</span>
                                                    <span class="w-14 text-end font-mono text-gray-700 dark:text-gray-300">{{ formatDuration(row.ms) }}</span>
                                                    <div class="flex-1 h-2 bg-gray-100 dark:bg-gray-800 rounded overflow-hidden">
                                                        <div class="h-full rounded" :class="row.color" :style="{ width: Math.max(1, (row.ms / Math.max(selectedStepTiming.totalMs, 1)) * 100) + '%' }"></div>
                                                    </div>
                                                </div>
                                                <div class="flex items-center gap-2 pt-1 border-t border-gray-100 dark:border-gray-800">
                                                    <span class="w-24 md:w-32 text-gray-700 dark:text-gray-300 font-medium">{{ $t('traceModal.stepTotal') }}</span>
                                                    <span class="w-14 text-end font-mono font-medium text-gray-900 dark:text-gray-100">{{ formatDuration(selectedStepTiming.totalMs) }}</span>
                                                </div>
                                                <div v-if="selectedStepTiming.inTokens != null || selectedStepTiming.outTokens != null" class="flex items-center gap-2 pt-1 border-t border-gray-100 dark:border-gray-800 nums" :title="$t('traceModal.stepTokensTooltip')" data-testid="step-tokens">
                                                    <span class="w-24 md:w-32 text-gray-700 dark:text-gray-300 font-medium">{{ $t('traceModal.stepTokens') }}</span>
                                                    <span class="text-ink-muted">{{ $t('traceModal.tokensIn') }}</span>
                                                    <span class="font-mono text-gray-900 dark:text-gray-100">{{ selectedStepTiming.inTokens != null ? formatTokens(selectedStepTiming.inTokens) : '—' }}</span>
                                                    <span class="text-ink-muted ms-2">{{ $t('traceModal.tokensOut') }}</span>
                                                    <span class="font-mono text-gray-900 dark:text-gray-100">{{ selectedStepTiming.outTokens != null ? formatTokens(selectedStepTiming.outTokens) : '—' }}</span>
                                                    <template v-if="selectedStepTiming.cachedTokens">
                                                        <span class="text-ink-muted ms-2">{{ $t('traceModal.tokensCached') }}</span>
                                                        <span class="font-mono text-gray-900 dark:text-gray-100">{{ formatTokens(selectedStepTiming.cachedTokens) }}</span>
                                                    </template>
                                                </div>
                                                <div v-if="selectedStepTiming.tokensPerSec != null" class="flex items-center gap-2 nums" :title="$t('traceModal.outputSpeedTooltip')" data-testid="step-speed">
                                                    <span class="w-24 md:w-32 truncate text-gray-700 dark:text-gray-300 font-medium">{{ $t('traceModal.outputSpeed') }}</span>
                                                    <span class="font-mono text-gray-900 dark:text-gray-100">{{ $t('traceModal.tokensPerSecond', { rate: formatSpeed(selectedStepTiming.tokensPerSec) }) }}</span>
                                                </div>
                                            </div>
                                        </div>

                                        <!-- Tool execution with specialized rendering -->
                                        <div v-if="selectedItem.tool_execution" class="mt-4">
                                            <div class="text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-2">{{ $t('traceModal.toolExecution') }}</div>
                                            <!-- Use specialized tool component if available -->
                                            <component
                                                v-if="shouldUseToolComponent(selectedItem.tool_execution)"
                                                :is="getToolComponent(selectedItem.tool_execution.tool_name)"
                                                :tool-execution="selectedItem.tool_execution"
                                                v-bind="selectedItem.tool_execution.tool_name === 'decision' ? { showUnchanged: true } : {}"
                                                @editQuery="openQueryEditor"
                                            />
                                            <!-- Fallback to generic tool display -->
                                            <GenericTool
                                                v-else
                                                :tool-execution="selectedItem.tool_execution"
                                            />
                                            <!-- Error message fallback when result_json is empty -->
                                            <div v-if="selectedItem.tool_execution.status === 'error' && selectedItem.tool_execution.error_message && !selectedItem.tool_execution.result_json"
                                                 class="mt-2 text-xs text-red-700 dark:text-red-300 bg-red-50 dark:bg-red-950 border border-red-200 dark:border-red-800 rounded px-3 py-2 whitespace-pre-wrap break-words font-mono">
                                                {{ selectedItem.tool_execution.error_message }}
                                            </div>
                                        </div>

                                        <!-- Instructions loaded by this tool -->
                                        <div v-if="selectedItem.tool_execution?.result_json?.related_instructions?.length" class="mt-4">
                                            <div
                                                class="flex items-center gap-1.5 text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-2 cursor-pointer hover:text-gray-700 dark:hover:text-gray-300"
                                                @click="showToolInstructions = !showToolInstructions"
                                            >
                                                <UIcon :name="showToolInstructions ? 'i-heroicons-chevron-down' : 'i-heroicons-chevron-right'" class="w-3 h-3 rtl-flip" />
                                                <UIcon name="i-heroicons-cube" class="w-3 h-3" />
                                                {{ $t('traceModal.instructionsLoaded', { count: selectedItem.tool_execution.result_json.related_instructions.length }) }}
                                            </div>
                                            <Transition name="fade">
                                                <div v-if="showToolInstructions" class="space-y-1">
                                                    <div v-for="ins in selectedItem.tool_execution.result_json.related_instructions" :key="ins.id"
                                                         class="flex items-center gap-2 text-xs text-gray-700 dark:text-gray-300 px-2 py-1.5 rounded bg-gray-50 dark:bg-gray-900 hover:bg-gray-100 dark:hover:bg-gray-800/70 cursor-pointer"
                                                         @click="emit('openInstruction', ins.id)">
                                                        <UIcon name="i-heroicons-cube" class="w-3 h-3 text-indigo-500 flex-shrink-0" />
                                                        <span class="font-medium">{{ ins.title || truncateText(ins.text || '', 60) }}</span>
                                                        <span v-if="ins.category" class="text-2xs px-1.5 py-0.5 rounded bg-gray-200 dark:bg-gray-800 text-gray-600 dark:text-gray-400 ms-auto">{{ ins.category }}</span>
                                                    </div>
                                                </div>
                                            </Transition>
                                        </div>

                                        <!-- Sub-timings: per-query breakdown -->
                                        <div v-if="selectedItemSubTimings" class="mt-4">
                                            <div class="text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-2">{{ $t('traceModal.queryTiming') }}</div>
                                            <div class="space-y-1 text-xs">
                                                <!-- Phase summary row -->
                                                <div class="flex flex-wrap items-center gap-x-3 gap-y-1 text-gray-500 dark:text-gray-400 mb-2">
                                                    <span v-if="selectedItemSubTimings.codegen_ms != null">
                                                        {{ $t('traceModal.llmCodegen') }} <span class="font-medium text-gray-700 dark:text-gray-300">{{ formatDuration(selectedItemSubTimings.codegen_ms) }}</span>
                                                    </span>
                                                    <span v-if="selectedItemSubTimings.execution_ms != null">
                                                        {{ $t('traceModal.dataQueryExecution') }} <span class="font-medium text-gray-700 dark:text-gray-300">{{ formatDuration(selectedItemSubTimings.execution_ms) }}</span>
                                                    </span>
                                                    <span v-if="selectedItemSubTimings.retry_count">
                                                        {{ $t('traceModal.retries') }} <span class="font-medium text-red-600">{{ selectedItemSubTimings.retry_count }}</span>
                                                    </span>
                                                </div>
                                                <!-- Per-query table -->
                                                <div v-if="selectedItemSubTimings.queries?.length" class="border border-gray-200 dark:border-gray-800 rounded overflow-x-auto">
                                                    <table class="w-full text-2xs">
                                                        <thead class="bg-gray-50 dark:bg-gray-900 text-gray-500 dark:text-gray-400">
                                                            <tr>
                                                                <th class="px-2 py-1 text-start font-medium">#</th>
                                                                <th class="px-2 py-1 text-end font-medium">{{ $t('traceModal.tableTime') }}</th>
                                                                <th class="px-2 py-1 text-end font-medium">{{ $t('traceModal.tableRows') }}</th>
                                                                <th class="px-2 py-1 text-start font-medium">{{ $t('traceModal.tableSql') }}</th>
                                                            </tr>
                                                        </thead>
                                                        <tbody>
                                                            <tr v-for="q in selectedItemSubTimings.queries" :key="q.index"
                                                                :class="q.error ? 'bg-red-50 dark:bg-red-950' : 'even:bg-gray-50 dark:even:bg-gray-900'">
                                                                <td class="px-2 py-1 text-gray-500 dark:text-gray-400">{{ q.index + 1 }}</td>
                                                                <td class="px-2 py-1 text-end font-mono"
                                                                    :class="q.query_ms > 3000 ? 'text-red-600 font-semibold' : q.query_ms > 1000 ? 'text-orange-600' : 'text-gray-700 dark:text-gray-300'">
                                                                    {{ formatDuration(q.query_ms) }}
                                                                </td>
                                                                <td class="px-2 py-1 text-end text-gray-500 dark:text-gray-400">{{ q.rows ?? '—' }}</td>
                                                                <td class="px-2 py-1 text-gray-700 dark:text-gray-300 truncate max-w-[200px]" :title="q.sql ?? ''">
                                                                    <span v-if="q.error" class="text-red-600">{{ q.error }}</span>
                                                                    <span v-else>{{ q.sql }}</span>
                                                                </td>
                                                            </tr>
                                                        </tbody>
                                                    </table>
                                                </div>
                                            </div>
                                        </div>

                                        <!-- Stages waterfall -->
                                        <div v-if="filteredStages.length" class="mt-4">
                                            <div class="text-2xs uppercase tracking-wide text-gray-500 dark:text-gray-400 mb-2">{{ $t('traceModal.stages') }}</div>
                                            <div class="space-y-1">
                                                <div v-for="s in filteredStages" :key="s.stage"
                                                     class="flex items-center gap-2 text-2xs">
                                                    <span class="w-24 md:w-36 text-gray-600 dark:text-gray-400 truncate text-end" :title="s.stage">{{ humanizeStage(s.stage) }}</span>
                                                    <span class="w-16 text-end font-mono"
                                                          :class="s.ms > 5000 ? 'text-red-600 font-semibold' : s.ms > 1000 ? 'text-orange-600' : 'text-gray-700 dark:text-gray-300'">
                                                        {{ formatDuration(s.ms) }}
                                                    </span>
                                                    <div class="flex-1 h-2 bg-gray-100 dark:bg-gray-800 rounded overflow-hidden">
                                                        <div class="h-full rounded"
                                                             :class="s.ms > 5000 ? 'bg-red-400' : s.ms > 1000 ? 'bg-orange-400' : 'bg-gray-300'"
                                                             :style="{ width: Math.max(2, (s.ms / Math.max(...filteredStages.map((x: any) => x.ms))) * 100) + '%' }">
                                                        </div>
                                                    </div>
                                                </div>
                                            </div>
                                        </div>
                                    </div>
                                </template>
                            </div>

                            <!-- Step Details (unused in compact UI) -->
                            <div v-if="false" class="space-y-4">
                                <div class="grid grid-cols-2 gap-4">
                                    <div>
                                        <label class="block text-xs font-medium text-ink-2 mb-1">Title</label>
                                        <p v-text-dir class="text-xs text-ink">{{ selectedItem.title }}</p>
                                    </div>
                                    <div>
                                        <label class="block text-xs font-medium text-ink-2 mb-1">Status</label>
                                        <span :class="[
                                            'inline-flex px-2 py-1 text-xs font-medium rounded-full',
                                            selectedItem.status === 'success' ? 'bg-green-100 dark:bg-green-950 text-green-800 dark:text-green-300' :
                                            selectedItem.status === 'error' ? 'bg-red-100 dark:bg-red-950 text-red-800 dark:text-red-300' :
                                            'bg-surface-muted text-ink-2'
                                        ]">
                                            {{ selectedItem.status }}
                                        </span>
                                    </div>
                                </div>

                                <div v-if="selectedItem.data_model">
                                    <label class="block text-xs font-medium text-ink-2 mb-2">Data Model</label>
                                    <div class="p-3 bg-surface-subtle rounded-lg border max-h-32 overflow-y-auto">
                                        <pre class="text-xs text-ink">{{ JSON.stringify(selectedItem.data_model, null, 2) }}</pre>
                                    </div>
                                </div>

                                <div v-if="selectedItem.code">
                                    <label class="block text-xs font-medium text-ink-2 mb-2">Generated Code</label>
                                    <div class="p-3 bg-gray-900 rounded-lg max-h-40 overflow-y-auto">
                                        <pre class="text-xs text-green-400 font-mono">{{ selectedItem.code }}</pre>
                                    </div>
                                </div>

                                <div v-if="selectedItem.data">
                                    <label class="block text-xs font-medium text-ink-2 mb-2">Data Output</label>
                                    <div class="border rounded-lg bg-surface h-48">
                                        <RenderTable 
                                            v-if="selectedItem.data?.columns" 
                                            :widget="{ id: 'trace-widget' }" 
                                            :step="selectedItem" 
                                        />
                                        <div v-else class="p-3 bg-surface-subtle rounded-lg border h-full overflow-y-auto">
                                            <pre class="text-xs text-ink">{{ JSON.stringify(selectedItem.data, null, 2) }}</pre>
                                        </div>
                                    </div>
                                </div>
                            </div>

                            <!-- Feedback Details (unused in compact UI) -->
                            <div v-if="false" class="space-y-4">
                                <div class="grid grid-cols-2 gap-4">
                                    <div>
                                        <label class="block text-xs font-medium text-ink-2 mb-1">Direction</label>
                                        <span :class="[
                                            'inline-flex px-2 py-1 text-xs font-medium rounded-full',
                                            selectedItem.direction === 1 ? 'bg-green-100 dark:bg-green-950 text-green-800 dark:text-green-300' : 'bg-red-100 dark:bg-red-950 text-red-800 dark:text-red-300'
                                        ]">
                                            {{ selectedItem.direction === 1 ? 'Positive' : 'Negative' }}
                                        </span>
                                    </div>
                                    <div>
                                        <label class="block text-xs font-medium text-ink-2 mb-1">Feedback ID</label>
                                        <p class="text-xs text-ink">{{ selectedItem.feedback_id }}</p>
                                    </div>
                                </div>

                                <div v-if="selectedItem.message">
                                    <label class="block text-xs font-medium text-ink-2 mb-2">Message</label>
                                    <div class="p-3 bg-surface-subtle rounded-lg border">
                                        <p v-text-dir.align class="text-xs text-ink">{{ selectedItem.message }}</p>
                                    </div>
                                </div>
                            </div>
                        </div>
                    </div><!-- /pane C scroll -->
                </div><!-- /pane C -->
            </div><!-- /content flex -->
        </UCard>
        <!-- A result card's Edit opens the query editor here, to debug: edit
             and run, never Save, for everyone including the report's owner.
             The trace is a record of the run; changing the query belongs in
             the report.
             Kept inside the trace's dialog (nested): as a sibling, a click in
             the editor counts as outside the trace and closes it as well. -->
        <QueryCodeEditorModal
            :visible="showQueryEditor"
            :query-id="queryEditorProps.queryId"
            :step-id="queryEditorProps.stepId"
            :initial-code="queryEditorProps.initialCode"
            :title="queryEditorProps.title"
            :preview-only="true"
            @close="showQueryEditor = false"
        />
        <!-- A viewer who cannot open the report's query (an agent manager
             seeing someone else's run) gets its code as a new saved query
             instead: the agent panel's "New query" form, prefilled. Run there
             executes as the viewer on agents they can use; Save makes their
             own query. The original is never touched. -->
        <EntityEditModal
            v-if="canRunCustomCode"
            v-model="showNewQuery"
            :entity-id="null"
            :detail="null"
            :initial-code="newQueryProps.code"
            :initial-title="newQueryProps.title"
            :ds-ids="newQueryProps.dsIds"
        />
    </UModal>
</template>

<script setup lang="ts">
import { copyText } from '~/utils/clipboard'
import { AWAITING_APPROVAL, traceBlockStatus, traceTurnStatus } from '~/utils/traceStatus'
import { formatTokensPerSecond, tokensPerSecond } from '~/utils/tokensPerSecond'
import { MarkdownRender } from 'markstream-vue'
import { stripCitations } from '~/composables/useCitations'
import RenderTable from '../RenderTable.vue'
import ContextBrowser from './ContextBrowser.vue'
import GenericTool from '../tools/GenericTool.vue'
import CreateWidgetTool from '../tools/CreateWidgetTool.vue'
import CreateDataTool from '../tools/CreateDataTool.vue'
import InspectDataTool from '../tools/InspectDataTool.vue'
import CreateInstructionTool from '../tools/CreateInstructionTool.vue'
import EditInstructionTool from '../tools/EditInstructionTool.vue'
import SendEmailTool from '../tools/SendEmailTool.vue'
import ReactToMessageTool from '../tools/ReactToMessageTool.vue'
import CreateNoteTool from '../tools/CreateNoteTool.vue'
import SubmitListTool from '../tools/SubmitListTool.vue'
import EditNoteTool from '../tools/EditNoteTool.vue'
import SearchInstructionsTool from '../tools/SearchInstructionsTool.vue'
import ReadInstructionTool from '../tools/ReadInstructionTool.vue'
import DataSourceIcon from '../DataSourceIcon.vue'
import Spinner from '../Spinner.vue'
import CheckinTraceCard from './CheckinTraceCard.vue'
import JudgePill from './JudgePill.vue'
import TraceJudgement from './TraceJudgement.vue'
import { liveProblems, type Judgement } from '~/utils/judge'
import DelegateTool from '../tools/DelegateTool.vue'
import DecisionTool from '../tools/DecisionTool.vue'
import RouteModelTool from '../tools/RouteModelTool.vue'
import SubAgentRecord from '../report/SubAgentRecord.vue'
import QueryCodeEditorModal from '../tools/QueryCodeEditorModal.vue'
import EntityEditModal from '../entity/EntityEditModal.vue'
import { QUERY_EDIT_MODE, useCanRunCustomCode } from '~/composables/usePermissions'
import type { CheckinTrace } from './CheckinTraceCard.vue'
// Render load_mode via the shared label map — the UI calls 'intelligent' mode "Smart".
const { getLoadModeLabel } = useInstructionHelpers()
const { isJudgeEnabled } = useOrgSettings()
const { t, locale } = useI18n()

interface ToolExecutionUI {
    tool_name: string
    tool_action?: string
    // 'decision' for a decision model's choice; trigger 'prehook' when it ran before the first step.
    kind?: string | null
    trigger?: string | null
    result_json?: any
    error_message?: string | null
    duration_ms?: number
    started_at?: string | null
    status?: string
    sub_timings_json?: {
        total_ms?: number
        setup_ms?: number | null
        retry_count?: number
        codegen_ms?: number | null
        execution_ms?: number | null
        queries?: Array<{
            index: number
            query_ms: number
            rows?: number | null
            sql?: string | null
            error?: string
        }>
        stages?: Array<{
            stage: string
            ms: number
        }>
    } | null
}

interface CompletionFeedbackUI {
    id: string
    direction: number
    message?: string
    created_at: string
}

interface InstructionBuild {
    id: string
    build_number: number
    title?: string
    is_main: boolean
    status: string
}

// Raw provider counts plus input_tokens, which the server normalizes to
// "cache included" for every provider (unset when the provider is unknown).
interface PlannerTokenUsage {
    prompt_tokens?: number | null
    completion_tokens?: number | null
    total_tokens?: number | null
    cache_read_tokens?: number | null
    cache_creation_tokens?: number | null
    input_tokens?: number | null
}

interface PlanDecisionUI {
    id: string
    created_at?: string
    reasoning?: string | null
    assistant?: string | null
    metrics_json?: {
        total_duration_ms?: number | null
        first_token_ms?: number | null
        thinking_ms?: number | null
        // The provider's writing time, when its client timed it (see utils/tokensPerSecond).
        generation_ms?: number | null
        token_usage?: PlannerTokenUsage | null
    } | null
}

interface CompletionBlockV2 {
    id: string
    completion_id: string
    agent_execution_id?: string
    block_index: number
    title: string
    status: string
    content?: string
    reasoning?: string
    plan_decision?: PlanDecisionUI | null
    tool_execution?: ToolExecutionUI
    created_at: string
}

interface RunModelUsage {
    model_id: string
    provider?: string | null
    calls: number
    input_tokens: number
    output_tokens: number
    cache_read_tokens: number
    cost_usd: number
    routed: boolean
    baseline_model_id?: string | null
}

interface IterationTiming {
    loop_index?: number | null
    block_index?: number | null
    llm_ms?: number | null
    tool_name?: string | null
    tool_ms?: number | null
    sub_timings?: {
        total_ms?: number
        setup_ms?: number | null
        retry_count?: number
        codegen_ms?: number | null
        execution_ms?: number | null
        queries?: Array<{
            index: number
            query_ms: number
            rows?: number | null
            sql?: string | null
            error?: string
        }>
    } | null
}

interface TimingBreakdown {
    setup_ms?: number | null
    total_duration_ms?: number | null
    total_tool_ms?: number | null
    total_llm_ms?: number | null
    total_db_ms?: number | null
    iterations: IterationTiming[]
}

interface AgentExecutionTraceResponse {
    folder_names?: string[]
    folder_name?: string
    used_agents?: string[]
    agent_execution: any
    completion_blocks: CompletionBlockV2[]
    models?: RunModelUsage[]
    auto_routed?: boolean
    agent_ran?: boolean | null
    agents?: Array<{ id: string, name: string, type?: string | null, connector_key?: string | null, icon?: string | null }>
    head_prompt_snippet?: string
    head_context_snapshot?: any
    latest_feedback?: CompletionFeedbackUI | null
    build?: InstructionBuild
    timing_breakdown?: TimingBreakdown | null
    // Private connection, someone else's run: blocks keep tool, status and
    // timing only. can_reveal: this viewer may reveal it (audited).
    content_withheld?: boolean
    can_reveal?: boolean
}

interface ConversationTurn {
    user_completion_id?: string | null
    user_prompt?: string
    role: string
    completion_id?: string | null
    agent_execution_id?: string | null
    assistant_content?: string
    status: string
    total_tools: number
    total_failed_tools: number
    total_successful_tools: number
    tool_names: string[]
    step_titles: string[]
    feedback_status: string
    feedback_direction: number
    feedback_message?: string | null
    instructions_effectiveness?: number | null
    context_effectiveness?: number | null
    response_score?: number | null
    judge?: Record<string, { score?: number | null; reasoning?: string | null }> | null
    /** The judge's result; absent on runs scored before it, and on runs not judged. */
    judgement?: Judgement | null
    total_duration_ms?: number | null
    llm_tokens?: number | null
    llm_cost_usd?: number | null
    created_at?: string | null
    trigger_source?: string | null
    checkin_id?: string | null
    parent_agent_execution_id?: string | null
    parent_tool_execution_id?: string | null
    sub_agent?: Record<string, any> | null
    sub_agent_wave_id?: string | null
    completion_blocks?: any[]
    memory?: any
    // Private connection, someone else's turn: content withheld.
    content_withheld?: boolean
    tool_names?: string[]
}

interface ConversationTraceResponse {
    report_id: string
    report_title?: string
    user_name?: string
    user_email?: string
    viewer_can_read_queries?: boolean
    external_platform?: string | null
    total_turns: number
    failed_turns: number
    negative_feedback_turns: number
    total_llm_tokens?: number | null
    total_llm_cost_usd?: number | null
    turns: ConversationTurn[]
    checkins?: CheckinTrace[]
    hidden_turns?: number
    sub_agent_runs?: number
    private_turns?: number
    can_reveal_private?: boolean
}

interface Props {
    modelValue: boolean
    reportId: string
    completionId?: string
    // Preselect this tool call's block once the turn's trace is loaded (the
    // diagnosis explorer opens a run straight on the call the user clicked).
    toolExecutionId?: string
}

const props = defineProps<Props>()
const emit = defineEmits<{
    'update:modelValue': [value: boolean]
    'openInstruction': [id: string]
}>()

// State
const isLoading = ref(false)
const isConvLoading = ref(false)
const traceData = ref<AgentExecutionTraceResponse | null>(null)
const conversation = ref<ConversationTraceResponse | null>(null)
// Private runs a full admin revealed while this modal is open, by completion
// id. Each reveal is one audited request; closing the modal forgets them.
const revealed = ref<Record<string, { turn: ConversationTurn | null, trace: AgentExecutionTraceResponse }>>({})
const isRevealing = ref(false)
const revealError = ref<string | null>(null)

// Query editor opened by a result card's Edit (see the template's note).
const showQueryEditor = ref(false)
const queryEditorProps = ref<{ queryId: string | null; stepId: string | null; initialCode: string; title: string }>({
    queryId: null, stepId: null, initialCode: '', title: '',
})
// A viewer who can read the report edits the query itself (run only); anyone
// else (the query routes 404 for an agent manager seeing someone else's run)
// opens its code as a new saved query of their own.
const showNewQuery = ref(false)
// Same gate as the agent panel's "New query": its Run and Save need it.
const canRunCustomCode = useCanRunCustomCode()
const newQueryProps = ref<{ code: string; title: string; dsIds: string[] }>({ code: '', title: '', dsIds: [] })
// Until the conversation says which (or if it failed to load), no button.
provide(QUERY_EDIT_MODE, computed(() => !conversation.value ? 'none' : conversation.value.viewer_can_read_queries ? 'edit' : 'copy'))
function openQueryEditor(payload: { queryId: string; stepId: string | null; initialCode: string; title: string; dataSourceIds?: string[] }) {
    if (!conversation.value) return
    if (conversation.value.viewer_can_read_queries) {
        const { dataSourceIds: _ds, ...editor } = payload
        queryEditorProps.value = { ...editor }
        showQueryEditor.value = true
        return
    }
    newQueryProps.value = { code: payload.initialCode || '', title: payload.title || '', dsIds: payload.dataSourceIds || [] }
    showNewQuery.value = true
}
const selectedCompletionId = ref<string | null>(null)
const activeTab = ref<'trace' | 'context'>('trace')
const selectedItem = ref<any>(null)
const selectedItemType = ref<'block'>('block')
// Below md the three panes collapse into tabs; picking a block or timeline
// row jumps to its details. Ignored on desktop, where all panes show.
type MobilePane = 'chat' | 'timeline' | 'detail'
const mobilePane = ref<MobilePane>('chat')
const mobileTabs = computed<{ key: MobilePane, label: string }[]>(() => [
    { key: 'chat', label: t('traceModal.tabs.conversation') },
    { key: 'timeline', label: t('traceModal.tabs.timeline') },
    { key: 'detail', label: t('traceModal.tabs.details') },
])
// Full-screen sheet on mobile, centered dialog from md up.
const modalUi = {
    width: 'w-full sm:max-w-full md:max-w-7xl',
    padding: 'p-0 md:p-4',
    margin: 'md:my-8',
    rounded: 'rounded-none md:rounded-lg',
    height: 'h-[100dvh] md:h-auto',
}
const cardUi = {
    // `relative` makes the card the containing block for absolutely-positioned
    // descendants (markdown sr-only spans, tool-card overlays). Without it they
    // resolve against the dialog panel, escape the card's overflow clip, and
    // stretch UModal's `fixed inset-0 overflow-y-auto` container far past the
    // viewport, so scrolling slides the whole modal off-screen.
    base: 'relative flex flex-col h-full md:h-auto overflow-hidden',
    rounded: 'rounded-none md:rounded-lg',
    ring: 'ring-0 md:ring-1',
    body: { base: 'flex-1 min-h-0 flex flex-col', padding: '' },
    header: { padding: 'px-4 py-3' },
}
const blocks = computed(() => traceData.value?.completion_blocks || [])
// Sub-agent child runs are their own agent executions, but they belong to the
// turn that launched them: the rail lists top-level turns only and nests each
// child under its parent, grouped by wave (see wavesForTurn).
const allTurns = computed<ConversationTurn[]>(() => conversation.value?.turns || [])
const turns = computed(() => allTurns.value.filter(t => !t.parent_agent_execution_id))
const selectedTurn = computed(() => allTurns.value.find(t => t.completion_id === selectedCompletionId.value) || null)
const childrenByParent = computed(() => {
    const out = new Map<string, ConversationTurn[]>()
    for (const t of allTurns.value) {
        if (!t.parent_agent_execution_id) continue
        const k = String(t.parent_agent_execution_id)
        if (!out.has(k)) out.set(k, [])
        out.get(k)!.push(t)
    }
    return out
})
function wavesForTurn(turn: ConversationTurn) {
    const kids = childrenByParent.value.get(String(turn.agent_execution_id || '')) || []
    const byWave = new Map<string, { id: string, number: number, children: ConversationTurn[] }>()
    for (const c of kids) {
        const id = String(c.sub_agent?.wave_id || 'w')
        if (!byWave.has(id)) byWave.set(id, { id, number: Number(c.sub_agent?.wave_number) || byWave.size + 1, children: [] })
        byWave.get(id)!.children.push(c)
    }
    const waves = [...byWave.values()].sort((a, b) => a.number - b.number)
    for (const w of waves) w.children.sort((a, b) => (Number(a.sub_agent?.wave_index) || 0) - (Number(b.sub_agent?.wave_index) || 0))
    return waves
}
const selectedParentTurn = computed<ConversationTurn | null>(() => {
    const pid = selectedTurn.value?.parent_agent_execution_id
    return pid ? (allTurns.value.find(t => String(t.agent_execution_id) === String(pid)) || null) : null
})
function turnNumber(turn: ConversationTurn) { return turns.value.indexOf(turn) + 1 }
function childStatus(child: ConversationTurn) {
    const s = child.sub_agent?.status
    if (s === 'finished') return 'success'
    if (s === 'failed' || s === 'timed_out' || s === 'interrupted') return 'error'
    if (s === 'running' || s === 'pending' || s === 'waiting') return 'in_progress'
    return child.status
}
function outcomeChipClass(outcome: string) {
    switch (outcome) {
        case 'supported': case 'done': return 'bg-green-100 text-green-700 dark:bg-green-900/30 dark:text-green-300'
        case 'inconclusive': case 'partial': return 'bg-amber-100 text-amber-700 dark:bg-amber-900/30 dark:text-amber-300'
        case 'blocked': return 'bg-red-100 text-red-700 dark:bg-red-900/30 dark:text-red-300'
        default: return 'bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-300'
    }
}
function waveNumberById(id?: string | null) {
    if (!id) return null
    for (const t of allTurns.value) if (t.sub_agent?.wave_id === id) return t.sub_agent?.wave_number || null
    return null
}
function machineTurnIcon(turn: ConversationTurn) {
    if (turn.trigger_source === 'checkin') return 'i-heroicons-arrow-path-rounded-square'
    if (turn.trigger_source === 'sub_agent_wave') return 'i-heroicons-squares-2x2'
    if (turn.trigger_source === 'sub_agent_message') return 'i-heroicons-chat-bubble-left-ellipsis'
    return 'i-heroicons-bolt'
}
function machineTurnLabel(turn: ConversationTurn) {
    switch (turn.trigger_source) {
        case 'checkin': return t('traceModal.checkin.runTurn')
        case 'sub_agent_wave': {
            const n = waveNumberById(turn.sub_agent_wave_id)
            return n ? t('traceModal.subAgents.fanInWave', { n }) : t('traceModal.subAgents.fanIn')
        }
        case 'sub_agent_message': return t('traceModal.subAgents.question')
        default: return t('traceModal.machineTurn', { source: turn.trigger_source })
    }
}
// The parent's delegate call that launched a child: select the parent turn
// and that block.
async function openDelegateBlock(child: ConversationTurn) {
    const parent = allTurns.value.find(x => String(x.agent_execution_id) === String(child.parent_agent_execution_id))
    if (!parent) return
    const block = (parent.completion_blocks || []).find((b: any) => b.tool_execution?.id === child.parent_tool_execution_id)
    if (block) await onChatBlockClick(parent, block)
    else await selectTurn(parent)
}
// The delegate card's "View full run" inside the modal opens the child here.
const subAgentBriefs = computed<Record<string, any>>(() => {
    const out: Record<string, any> = {}
    for (const c of allTurns.value) if (c.sub_agent?.sub_agent_id) out[c.sub_agent.sub_agent_id] = c.sub_agent
    return out
})
provide('subAgents', {
    byId: subAgentBriefs,
    open: (id: string) => {
        const child = allTurns.value.find(c => c.sub_agent?.sub_agent_id === id)
        if (child) { selectTurn(child); mobilePane.value = 'detail' }
    },
})
// Agent check-ins: cards hang off the turn that planned them; a check-in run
// turn links back to its row for the judge's reason.
const checkins = computed<CheckinTrace[]>(() => conversation.value?.checkins || [])
const checkinsForTurn = (turn: ConversationTurn) =>
    checkins.value.filter(c => c.source_completion_id && c.source_completion_id === turn.completion_id)
const selectedTurnCheckin = computed(() => {
    const id = selectedTurn.value?.checkin_id
    return id ? checkins.value.find(c => c.id === id) || null : null
})

// Per-turn LLM tokens. Preferred source: turn.llm_tokens, aggregated from
// the quota pipeline's usage_events (covers every LLM call in the run —
// planner + tool codegen — but only recorded on instances licensed for
// usage_limits). Fallback: agent_execution.token_usage_json, summed from
// the planner loop's plan decisions — always available but planner-only,
// so it undercounts vs the conversation-level roll-up in the header.
const selectedTurnHasFullUsage = computed(() => (selectedTurn.value?.llm_tokens || 0) > 0)
const selectedTurnTokens = computed(() => {
    const full = selectedTurn.value?.llm_tokens
    if (full && full > 0) return full
    const u = traceData.value?.agent_execution?.token_usage_json
    if (!u) return 0
    const total = Number(u.total_tokens ?? 0)
    if (total > 0) return total
    return (Number(u.prompt_tokens ?? 0) + Number(u.completion_tokens ?? 0)) || 0
})

// Input / output for the turn, input always including cache. Every LLM call
// of the run when its usage records exist (same totals as bow.runs);
// otherwise the planner steps' own counts.
const selectedTurnSplit = computed(() => {
    const models = traceData.value?.models || []
    if (models.length) {
        return {
            input: models.reduce((n, m) => n + m.input_tokens, 0),
            output: models.reduce((n, m) => n + m.output_tokens, 0),
            full: true,
        }
    }
    let input = 0, output = 0, known = false
    for (const st of stepTimings.value.values()) {
        if (st.inTokens != null) { input += st.inTokens; known = true }
        output += st.outTokens || 0
    }
    return known ? { input, output, full: false } : null
})

// The run's main (planner) model, resolved on the server (rollup, else the
// planner's usage record). No usage records → unknown, never a guess.
const runModels = computed(() => traceData.value?.models || [])
const primaryModelId = computed<string | null>(() => traceData.value?.agent_execution?.primary_model_id || null)
// A run stopped before the agent's first step (a check blocked it): the models
// it did call answered the check or named the chat, so none is the agent's.
const noAgentStep = computed(() => traceData.value?.agent_ran === false)
// A model that ran instead of the baseline (not the baseline after escalation).
const routedModel = computed(() => runModels.value.find(m => m.routed) || null)
const showRunModels = ref(false)

const selectedItemSubTimings = computed(() => {
    const te = selectedItem.value?.tool_execution
    return te?.sub_timings_json ?? null
})

const filteredStages = computed(() => {
    const stages = selectedItemSubTimings.value?.stages
    if (!Array.isArray(stages) || !stages.length) return []
    return stages
})

const instructionsSummaryItems = computed(() => {
    return traceData.value?.head_context_snapshot?.context_view_json?.instructions_usage || []
})

const instructionsAlwaysCount = computed(() => instructionsSummaryItems.value.filter((i: any) => (i.load_mode || 'always') === 'always').length)
const instructionsIntelligentCount = computed(() => instructionsSummaryItems.value.filter((i: any) => i.load_mode === 'intelligent').length)

const showToolInstructions = ref(false)

const selectedItemDataSources = computed(() => {
    const item = selectedItem.value
    if (!item) return []
    // From tool_execution.data_sources on the selected block
    if (item.tool_execution?.data_sources) return item.tool_execution.data_sources
    if (item.data_sources) return item.data_sources
    return []
})

const isOpen = computed({
    get: () => props.modelValue,
    set: (value) => emit('update:modelValue', value)
})

// Origin platform badge for the header. null/unknown = web UI (no badge —
// the UI is the default and adding a chip for it just adds noise). Icons reuse
// the same /icons/<platform>.png assets as the Members table; platforms with
// no PNG (email) fall back to a heroicons glyph.
const PLATFORM_LABELS: Record<string, string> = {
    slack: 'Slack', teams: 'Teams', whatsapp: 'WhatsApp', mcp: 'MCP', email: 'Email',
}
const PLATFORM_FALLBACK_ICON: Record<string, string> = {
    email: 'i-heroicons-envelope',
}
const platformBadge = computed(() => {
    const p = (conversation.value?.external_platform || '').toLowerCase()
    if (!p || !(p in PLATFORM_LABELS)) return null
    return {
        label: PLATFORM_LABELS[p],
        img: p in PLATFORM_FALLBACK_ICON ? null : `/icons/${p}.png`,
        icon: PLATFORM_FALLBACK_ICON[p] || null,
    }
})

// A tool's name with its action. "tool_call" is what the planner records when
// the tool has no action of its own, so it says nothing.
const toolCallName = (te: any): string => {
    if (!te?.tool_name) return ''
    return te.tool_action && te.tool_action !== 'tool_call' ? `${te.tool_name}.${te.tool_action}` : te.tool_name
}

const harnessCollapsed = ref(true)
const toggleHarnessCollapsed = () => { harnessCollapsed.value = !harnessCollapsed.value }
const harnessCount = computed(() => blocks.value.filter((b: any) => (b as any).phase === 'knowledge_harness').length)
const leftItems = computed(() => {
    const items: any[] = []
    // 1) Overview — prompt + assessment (judge scores) + context (incl. instructions)
    if (traceData.value) {
        items.push({ id: 'overview', kind: 'overview', title: 'Overview', subtitle: traceData.value.head_prompt_snippet })
    }
    // 1b) Setup — run start until the first step begins (context build etc.)
    if (setupMs.value) {
        items.push({ id: 'timing_setup', kind: 'timing', title: t('traceModal.setup'), durationMs: setupMs.value, segments: setupSegments.value })
    }
    // 2) Decisions (blocks) — main-loop first, then knowledge harness
    // Choices a decision model made before the agent's first step
    // (tool_execution.trigger === 'prehook'), in their own group.
    const isPrehook = (b: any) => (b as any).tool_execution?.trigger === 'prehook' && (b as any).tool_execution?.kind === 'decision'
    const prehookBlocks = blocks.value.filter((b: any) => (b as any).phase !== 'knowledge_harness' && isPrehook(b))
    const mainBlocks = blocks.value.filter((b: any) => (b as any).phase !== 'knowledge_harness' && !isPrehook(b))
    const harnessBlocks = blocks.value.filter((b: any) => (b as any).phase === 'knowledge_harness')
    const pushBlock = (b: any, phase?: string) => {
        const te = (b as any).tool_execution
        const data_sources = te?.data_sources || (b as any).tool_execution?.data_sources || []
        // A decision model's choice carries its own name ("Agents", "Saved
        // query"); "decision.pick_agents" would read as an internal id.
        // Only those are labelled a decision: a tool call or a planning step is
        // the agent's work, not a decision model's answer.
        const title = (te?.kind === 'decision' && b.title)
            ? t('traceModal.decision', { name: b.title })
            : toolCallName(te) || b.title || 'Step'
        items.push({ id: b.id, kind: 'decision', title, subtitle: undefined, ref: b, data_sources, phase })
    }
    if (prehookBlocks.length) {
        items.push({ id: 'prehook_header', kind: 'label', title: t('traceModal.preHook'), count: prehookBlocks.length })
        for (const b of prehookBlocks) pushBlock(b, 'prehook')
    }
    for (const b of mainBlocks) pushBlock(b)
    if (harnessBlocks.length) {
        items.push({ id: 'knowledge_harness_header', kind: 'section', title: t('traceModal.knowledgeHarness') })
        for (const b of harnessBlocks) pushBlock(b, 'knowledge_harness')
    }
    // 2b) Latest feedback (if exists)
    if (traceData.value?.latest_feedback) {
        const fb = traceData.value.latest_feedback
        const label = fb.direction > 0 ? t('traceModal.positive') : (fb.direction < 0 ? t('traceModal.negative') : t('traceModal.neutral'))
        const subtitle = fb.message ? (fb.message.length > 140 ? fb.message.slice(0, 140) + '…' : fb.message) : undefined
        items.push({ id: 'latest_feedback', kind: 'feedback', title: t('traceModal.feedbackLabel', { label }), subtitle, ref: fb })
    }
    // 3) Analysis completed marker (if any block has analysis_complete)
    const hasFinal = blocks.value.some((b: any) => b?.plan_decision?.analysis_complete)
    if (hasFinal) {
        items.push({ id: 'analysis_completed', kind: 'final', title: t('traceModal.analysisCompleted') })
    }
    return items
})
const visibleLeftItems = computed(() => {
    if (!harnessCollapsed.value) return leftItems.value
    return leftItems.value.filter((it: any) => it.phase !== 'knowledge_harness')
})

// Methods
const fetchConversation = async () => {
    if (!props.reportId) return
    revealed.value = {}
    revealError.value = null
    isConvLoading.value = true
    try {
        const response = await useMyFetch<ConversationTraceResponse>(`/api/console/reports/${props.reportId}/conversation`)
        if (response.error.value) {
            console.error('Error fetching conversation:', response.error.value)
        } else if (response.data.value) {
            conversation.value = response.data.value
            // Preselect: the completion the modal was opened on, else the last
            // turn that has a trace, else the last turn.
            const wanted = props.completionId
                ? allTurns.value.find(t => t.completion_id === props.completionId)
                : null
            const fallback = [...turns.value].reverse().find(t => t.completion_id) || turns.value[turns.value.length - 1]
            const initial = wanted || fallback
            if (initial?.completion_id) {
                await selectTurn(initial)
                if (props.toolExecutionId) {
                    const block = (traceData.value?.completion_blocks || []).find((b: any) => b.tool_execution?.id === props.toolExecutionId)
                    if (block) selectBlock(block)
                }
            }
        }
    } catch (error) {
        console.error('Failed to fetch conversation:', error)
    } finally {
        isConvLoading.value = false
    }
    // The conversation rail renders only after isConvLoading flips false, and it
    // opens scrolled to the top — bring the preselected turn into view.
    await scrollToSelectedTurn()
}

const railEl = ref<HTMLElement | null>(null)
// Scroll only the conversation rail. scrollIntoView would also scroll every
// ancestor that can move (the modal container, even an overflow-hidden card),
// pushing the header off-screen when the turn can't be centred in the rail.
const scrollToSelectedTurn = async () => {
    if (!selectedCompletionId.value) return
    await nextTick()
    const rail = railEl.value
    const el = rail?.querySelector<HTMLElement>(`[data-completion-id="${CSS.escape(selectedCompletionId.value)}"]`)
    if (!rail || !el) return
    const offset = el.getBoundingClientRect().top - rail.getBoundingClientRect().top + rail.scrollTop
    rail.scrollTop = offset - (rail.clientHeight - el.offsetHeight) / 2
}

const selectTurn = async (turn: ConversationTurn) => {
    if (!turn?.completion_id) return
    selectedCompletionId.value = turn.completion_id
    await fetchTraceData()
}

// Pane A: chat rendering helpers
const chatBlocks = (turn: ConversationTurn) =>
    (turn.completion_blocks || []).filter((b: any) => b.phase !== 'knowledge_harness')

const chatBlockTitle = (block: any) => {
    if (block.tool_execution) {
        const te = block.tool_execution
        // A decision model's choice is named by its block ("Agents", "Saved query").
        if (te.kind === 'decision' && block.title) return t('traceModal.decision', { name: block.title })
        return toolCallName(te)
    }
    return block.title || 'Step'
}

const onChatBlockClick = async (turn: ConversationTurn, block: any) => {
    if (selectedCompletionId.value !== turn.completion_id) {
        selectedCompletionId.value = turn.completion_id
        await fetchTraceData()
    }
    const match = (traceData.value?.completion_blocks || []).find((b: any) => b.id === block.id) || block
    selectBlock(match)
    mobilePane.value = 'detail'
}

// Pane B: per-step timing waterfall.
// A step is one loop iteration: the planner LLM decides, then the tool runs.
// Planner time lives on plan_decision.metrics_json (the PlanDecision row is
// written when the planner finishes, so created_at ≈ planner end); tool time
// lives on tool_execution. Offsets are relative to agent_execution.started_at
// so bars share the run's time axis and gaps between steps stay visible.
type TimingSegment = { kind: 'planner' | 'tool_llm' | 'tool_exec' | 'setup', start: number, ms: number }
interface StepTiming {
    plannerMs: number | null
    firstTokenMs: number | null
    thinkingMs: number | null
    toolMs: number | null
    codegenMs: number | null
    execMs: number | null
    totalMs: number
    segments: TimingSegment[]
    // The planner call's tokens; set on the decision's first block only.
    inTokens: number | null
    outTokens: number | null
    cachedTokens: number | null
    // Output tokens per second of the planner call; null when too short to measure.
    tokensPerSec: number | null
}

const parseTs = (v: any): number | null => {
    if (!v) return null
    const s = String(v)
    // Naive timestamps from the backend are UTC
    const ms = Date.parse(/[zZ]|[+-]\d\d:?\d\d$/.test(s) ? s : s + 'Z')
    return Number.isNaN(ms) ? null : ms
}

const runStartTs = computed(() => parseTs(traceData.value?.agent_execution?.started_at))

function buildStepTimings(blockList: CompletionBlockV2[], runStart: number | null): Map<string, StepTiming> {
    const out = new Map<string, StepTiming>()
    const seenDecisions = new Set<string>()
    let cursor = 0  // fallback placement when timestamps are missing
    for (const b of blockList) {
        const pd = b.plan_decision
        const pm = pd?.metrics_json
        const te = b.tool_execution
        // A decision that fans out into several tools yields several blocks;
        // only the first one carries the planner time and tokens.
        const firstOfDecision = !!pd && !seenDecisions.has(pd.id)
        let plannerMs: number | null = null
        if (firstOfDecision && pm?.total_duration_ms != null) {
            plannerMs = pm.total_duration_ms
        }
        const tu = firstOfDecision ? pm?.token_usage : null
        if (pd?.id) seenDecisions.add(pd.id)
        const toolMs: number | null = typeof te?.duration_ms === 'number' ? te.duration_ms : null
        if (plannerMs == null && toolMs == null) continue

        const st = te?.sub_timings_json
        const codegenMs = st?.codegen_ms ?? null
        const execMs = st?.execution_ms ?? (toolMs != null ? Math.max(toolMs - (codegenMs || 0), 0) : null)

        const segments: TimingSegment[] = []
        const pdEnd = parseTs(pd?.created_at)
        let plannerStart = runStart != null && pdEnd != null && plannerMs != null ? pdEnd - plannerMs - runStart : null
        const teStart = parseTs(te?.started_at)
        let toolStart = runStart != null && teStart != null ? teStart - runStart : null
        if (plannerMs != null) {
            if (plannerStart == null) plannerStart = toolStart != null ? toolStart - plannerMs : cursor
            segments.push({ kind: 'planner', start: Math.max(plannerStart, 0), ms: plannerMs })
        }
        if (toolMs != null) {
            if (toolStart == null) toolStart = plannerStart != null && plannerMs != null ? plannerStart + plannerMs : cursor
            const llm = Math.min(codegenMs || 0, toolMs)
            if (llm > 0) segments.push({ kind: 'tool_llm', start: toolStart, ms: llm })
            if (toolMs - llm > 0) segments.push({ kind: 'tool_exec', start: toolStart + llm, ms: toolMs - llm })
        }
        const end = Math.max(...segments.map(s => s.start + s.ms))
        cursor = Math.max(cursor, end)
        out.set(b.id, {
            plannerMs,
            firstTokenMs: plannerMs != null ? (pm?.first_token_ms ?? null) : null,
            thinkingMs: plannerMs != null ? (pm?.thinking_ms ?? null) : null,
            toolMs, codegenMs, execMs,
            totalMs: (plannerMs || 0) + (toolMs || 0),
            segments,
            inTokens: tu?.input_tokens ?? null,
            outTokens: tu?.completion_tokens ?? null,
            cachedTokens: tu?.cache_read_tokens ?? null,
            tokensPerSec: tokensPerSecond({ outTokens: tu?.completion_tokens, totalMs: plannerMs, firstTokenMs: pm?.first_token_ms, generationMs: pm?.generation_ms }),
        })
    }
    return out
}

const stepTimings = computed(() => buildStepTimings(blocks.value as CompletionBlockV2[], runStartTs.value))

// Chat pane shows every turn, not just the focused one; totals only.
const chatStepTimings = computed(() => {
    const out = new Map<string, StepTiming>()
    for (const turn of turns.value) {
        for (const [id, timing] of buildStepTimings(turn.completion_blocks || [], null)) out.set(id, timing)
    }
    return out
})
const chatBlockDurationMs = (block: any): number | null =>
    chatStepTimings.value.get(block.id)?.totalMs ?? (typeof block.duration_ms === 'number' ? block.duration_ms : null)

const selectedStepTiming = computed(() => (selectedItem.value?.id ? stepTimings.value.get(selectedItem.value.id) || null : null))
const selectedStepTimingRows = computed(() => {
    const st = selectedStepTiming.value
    if (!st) return []
    const rows: Array<{ key: string, label: string, ms: number, color: string, indent?: boolean }> = []
    if (st.plannerMs != null) {
        rows.push({ key: 'planner', label: t('traceModal.segment_planner'), ms: st.plannerMs, color: 'bg-purple-400' })
        if (st.firstTokenMs != null) rows.push({ key: 'ttft', label: t('traceModal.firstToken'), ms: st.firstTokenMs, color: 'bg-purple-200', indent: true })
        if (st.thinkingMs != null) rows.push({ key: 'thinking', label: t('traceModal.thinking'), ms: st.thinkingMs, color: 'bg-purple-200', indent: true })
    }
    if (st.toolMs != null) {
        rows.push({ key: 'tool', label: t('traceModal.tool'), ms: st.toolMs, color: 'bg-amber-400' })
        if (st.codegenMs != null) rows.push({ key: 'codegen', label: t('traceModal.segment_tool_llm'), ms: st.codegenMs, color: 'bg-purple-200', indent: true })
        if (st.execMs != null && st.codegenMs != null) rows.push({ key: 'exec', label: t('traceModal.segment_tool_exec'), ms: st.execMs, color: 'bg-amber-300', indent: true })
    }
    return rows
})

const stepTimingFor = (item: any): StepTiming | null => {
    const id = item?.ref?.id ?? item?.id
    return id ? stepTimings.value.get(id) || null : null
}

// Setup = time from run start to the first step starting (context build etc.)
const setupMs = computed(() => {
    const starts = [...stepTimings.value.values()].flatMap(t => t.segments.map(s => s.start))
    if (!starts.length || runStartTs.value == null) return traceData.value?.timing_breakdown?.setup_ms ?? null
    return Math.max(Math.min(...starts), 0)
})

const runTotalMs = computed(() => {
    const total = traceData.value?.timing_breakdown?.total_duration_ms ?? traceData.value?.agent_execution?.total_duration_ms
    const ends = [...stepTimings.value.values()].flatMap(t => t.segments.map(s => s.start + s.ms))
    return Math.max(total || 0, ...ends, 1)
})

// Whatever the steps and setup don't cover: DB commits, context refresh
// between iterations, final persistence. Shown so the rows add up to the total.
const overheadMs = computed(() => {
    const total = traceData.value?.timing_breakdown?.total_duration_ms ?? traceData.value?.agent_execution?.total_duration_ms
    if (total == null) return null
    // Union of the timeline intervals — tools of one decision can run in
    // parallel, so summing step totals would double-count the overlap.
    const intervals = [...stepTimings.value.values()]
        .flatMap(t => t.segments.map(s => [s.start, s.start + s.ms] as [number, number]))
        .sort((a, b) => a[0] - b[0])
    let covered = 0
    let curStart = -1, curEnd = -1
    for (const [a, b] of intervals) {
        if (a > curEnd) { covered += curEnd - curStart; curStart = a; curEnd = b }
        else curEnd = Math.max(curEnd, b)
    }
    covered += curEnd - curStart
    const rest = total - covered - (setupMs.value || 0)
    return rest >= 50 ? rest : null
})

const setupSegments = computed<TimingSegment[]>(() => (setupMs.value ? [{ kind: 'setup', start: 0, ms: setupMs.value }] : []))

const segmentStyle = (s: TimingSegment) => {
    const total = runTotalMs.value
    const left = Math.min((s.start / total) * 100, 100)
    const width = Math.max(Math.min((s.ms / total) * 100, 100 - left), 0.75)
    return { insetInlineStart: left + '%', width: width + '%' }
}
const segmentClass = (s: TimingSegment) => ({
    planner: 'bg-purple-400',
    tool_llm: 'bg-purple-200 dark:bg-purple-300/60',
    tool_exec: 'bg-amber-400',
    setup: 'bg-gray-300 dark:bg-gray-600',
}[s.kind])

const fetchTraceData = async () => {
    if (!props.reportId || !selectedCompletionId.value) return

    revealError.value = null
    const alreadyRevealed = revealed.value[selectedCompletionId.value]
    if (alreadyRevealed) {
        traceData.value = alreadyRevealed.trace
        selectedItem.value = { id: 'overview', title: 'Overview', created_at: traceData.value?.agent_execution?.started_at }
        selectedItemType.value = 'block'
        return
    }
    isLoading.value = true
    traceData.value = null
    selectedItem.value = null
    try {
        const response = await useMyFetch<AgentExecutionTraceResponse>(`/api/console/agent_executions/by-completion/${selectedCompletionId.value}`)

        if (response.error.value) {
            console.error('Error fetching trace data:', response.error.value)
        } else if (response.data.value) {
            traceData.value = response.data.value
            // Always open on the Overview
            selectedItem.value = { id: 'overview', title: 'Overview', created_at: traceData.value?.agent_execution?.started_at }
            selectedItemType.value = 'block'
        }
    } catch (error) {
        console.error('Failed to fetch trace data:', error)
    } finally {
        isLoading.value = false
    }
}

// One private run, shown to a full admin for as long as this modal stays open.
// The server writes the audit entry before it returns any content.
const revealTurn = async (turn: ConversationTurn) => {
    if (!turn?.agent_execution_id || !turn.completion_id || isRevealing.value) return
    isRevealing.value = true
    revealError.value = null
    try {
        const response = await useMyFetch<{ turn: ConversationTurn | null, trace: AgentExecutionTraceResponse }>(
            `/api/console/agent_executions/${turn.agent_execution_id}/reveal`, { method: 'POST' })
        if (response.error.value || !response.data.value) {
            revealError.value = (response.error.value as any)?.data?.detail || t('traceModal.privateContent.revealFailed')
            return
        }
        const bundle = response.data.value
        revealed.value = { ...revealed.value, [turn.completion_id]: bundle }
        if (bundle.turn && conversation.value) {
            conversation.value = {
                ...conversation.value,
                turns: conversation.value.turns.map(tu => tu.agent_execution_id === turn.agent_execution_id ? bundle.turn! : tu),
            }
        }
        if (selectedCompletionId.value === turn.completion_id) {
            traceData.value = bundle.trace
            selectedItem.value = { id: 'overview', title: 'Overview', created_at: bundle.trace?.agent_execution?.started_at }
            selectedItemType.value = 'block'
        }
    } catch (error) {
        revealError.value = t('traceModal.privateContent.revealFailed')
    } finally {
        isRevealing.value = false
    }
}

// --- Export -----------------------------------------------------------------
// Client-side JSON export of what this modal loads, so a trace can be diffed,
// grepped, attached to an issue or handed to an LLM. Built from the same
// endpoints the modal reads, so it carries the same visibility scoping.
const toast = useToast()
const isExporting = ref(false)
const TRACE_EXPORT_VERSION = 1

const fetchTurnTrace = async (completionId: string) => {
    const response = await useMyFetch<AgentExecutionTraceResponse>(`/api/console/agent_executions/by-completion/${completionId}`)
    if (response.error.value) return { trace: null, error: String((response.error.value as any)?.message || response.error.value) }
    return { trace: response.data.value ?? null, error: null }
}

const buildEnvelope = (scope: 'turn' | 'conversation', turnTraces: any[]) => ({
    export_version: TRACE_EXPORT_VERSION,
    exported_at: new Date().toISOString(),
    scope,
    report_id: props.reportId,
    selected_completion_id: selectedCompletionId.value,
    conversation: conversation.value,
    turns: turnTraces,
})

const buildTurnExport = async () => {
    const id = selectedCompletionId.value
    if (!id) return null
    const trace = traceData.value ?? (await fetchTurnTrace(id)).trace
    return buildEnvelope('turn', [{ completion_id: id, trace }])
}

const buildConversationExport = async () => {
    const ids = turns.value.map(tu => tu.completion_id).filter((id): id is string => !!id)
    const results: any[] = new Array(ids.length)
    // Small worker pool: long conversations shouldn't fire dozens of requests at once.
    let next = 0
    const worker = async () => {
        while (next < ids.length) {
            const i = next++
            const id = ids[i]
            // Reuse the trace already on screen instead of refetching it.
            const res = id === selectedCompletionId.value && traceData.value
                ? { trace: traceData.value, error: null }
                : await fetchTurnTrace(id)
            results[i] = { completion_id: id, trace: res.trace, ...(res.error ? { error: res.error } : {}) }
        }
    }
    await Promise.all(Array.from({ length: Math.min(4, ids.length) }, worker))
    return buildEnvelope('conversation', results)
}

const exportFileName = (scope: 'turn' | 'conversation') => {
    const suffix = scope === 'turn' ? (selectedCompletionId.value || 'turn') : 'conversation'
    return `trace-${props.reportId}-${suffix}.json`
}

const runExport = async (scope: 'turn' | 'conversation', mode: 'download' | 'copy') => {
    if (isExporting.value) return
    isExporting.value = true
    try {
        const payload = scope === 'turn' ? await buildTurnExport() : await buildConversationExport()
        if (!payload) return
        const json = JSON.stringify(payload, null, 2)
        if (mode === 'copy') {
            await copyText(json)
            toast.add({ title: t('traceModal.export.copied'), color: 'green' })
            return
        }
        const blob = new Blob([json], { type: 'application/json;charset=utf-8' })
        const url = URL.createObjectURL(blob)
        const a = document.createElement('a')
        a.href = url
        a.download = exportFileName(scope)
        document.body.appendChild(a)
        a.click()
        document.body.removeChild(a)
        URL.revokeObjectURL(url)
    } catch (error) {
        console.error('Failed to export trace:', error)
        toast.add({ title: t('traceModal.export.failed'), color: 'red' })
    } finally {
        isExporting.value = false
    }
}

const exportItems = computed(() => [
    [
        { label: t('traceModal.export.turnJson'), icon: 'i-heroicons-document-arrow-down', disabled: !selectedCompletionId.value, click: () => runExport('turn', 'download') },
        { label: t('traceModal.export.conversationJson'), icon: 'i-heroicons-document-duplicate', click: () => runExport('conversation', 'download') },
    ],
    [
        { label: t('traceModal.export.copyTurn'), icon: 'i-heroicons-clipboard-document', disabled: !selectedCompletionId.value, click: () => runExport('turn', 'copy') },
    ],
])

const closeModal = () => {
    emit('update:modelValue', false)
    selectedItem.value = null
    traceData.value = null
    conversation.value = null
    selectedCompletionId.value = null
    activeTab.value = 'trace'
}

// Conversation rail helpers
const statusLabel = (status: string) => {
    if (status === AWAITING_APPROVAL) return t('traceModal.awaitingApproval')
    if (status === 'in_progress') return 'running'
    return status
}

const statusTextClass = (status: string) => {
    if (status === 'error') return 'text-red-500'
    if (status === 'in_progress' || status === AWAITING_APPROVAL) return 'text-amber-600'
    return 'text-green-600'
}

const statusChipClass = (status: string) => {
    if (status === 'error') return 'bg-red-50 text-red-700'
    if (status === 'in_progress') return 'bg-amber-50 text-amber-700'
    return 'bg-green-50 text-green-700'
}

const hasTurnScores = (turn: ConversationTurn) => {
    return turn.instructions_effectiveness != null || turn.context_effectiveness != null || turn.response_score != null
}

// Problems the judge found in an answer and did not take back.
const turnProblems = (turn: ConversationTurn) => (turn.judgement ? liveProblems(turn.judgement).length : 0)
const problemTurns = computed(() => turns.value.filter(t => turnProblems(t)).length)
const nextTurn = computed(() => {
    const i = turns.value.findIndex(t => t.completion_id === selectedCompletionId.value)
    return i < 0 ? null : turns.value[i + 1] || null
})
// A problem can name the step it happened in: the step's title in the timeline.
const judgeSteps = computed(() => {
    const out: Record<string, string> = {}
    for (const item of leftItems.value) {
        const id = item.ref?.tool_execution?.id
        if (id) out[id] = item.title
    }
    return out
})
const openJudgedStep = (toolExecutionId: string) => {
    const block = (traceData.value?.completion_blocks || []).find((b: any) => b.tool_execution?.id === toolExecutionId)
    if (block) selectBlock(block)
}

// The earlier judge's three scores for the Overview. Prefer the per-dimension score
// from judge_json; fall back to the scalar column. Reasoning shows only when
// present, and the instructions/context rationale (a single combined judge
// explanation) is shown once to avoid duplication.
const assessmentRows = computed(() => {
    const turn = selectedTurn.value
    if (!turn) return [] as any[]
    const j = turn.judge || {}
    const dims = [
        { key: 'instructions', label: t('traceModal.instructions'), scalar: turn.instructions_effectiveness, bar: 'bg-blue-400', text: 'text-blue-700' },
        { key: 'context', label: t('traceModal.context'), scalar: turn.context_effectiveness, bar: 'bg-purple-400', text: 'text-purple-700' },
        { key: 'response', label: t('traceModal.response'), scalar: turn.response_score, bar: 'bg-green-400', text: 'text-green-700' },
    ]
    const rows: any[] = []
    const seenReasoning = new Set<string>()
    for (const d of dims) {
        const score = (j as any)[d.key]?.score ?? d.scalar
        if (score == null) continue
        let reasoning = ((j as any)[d.key]?.reasoning || '').trim()
        if (reasoning && seenReasoning.has(reasoning)) reasoning = ''  // de-dupe combined instructions/context text
        else if (reasoning) seenReasoning.add(reasoning)
        rows.push({ key: d.key, label: d.label, score, bar: d.bar, text: d.text, reasoning })
    }
    return rows
})

const selectBlock = (block: any) => {
    selectedItem.value = { ...block, id: block.id }
    selectedItemType.value = 'block'
}

const selectLeftItem = (item: any) => {
    mobilePane.value = 'detail'
    if (item.kind === 'decision' && item.ref) {
        selectBlock(item.ref)
    } else if (item.kind === 'overview') {
        selectedItem.value = { id: 'overview', title: 'Overview', created_at: traceData.value?.agent_execution?.started_at }
        selectedItemType.value = 'block'
    } else if (item.kind === 'feedback' && item.ref) {
        const fb = item.ref as CompletionFeedbackUI
        selectedItem.value = { id: 'latest_feedback', kind: 'feedback', title: t('traceModal.feedback'), direction: fb.direction, message: fb.message, created_at: fb.created_at }
        selectedItemType.value = 'block'
    } else if (item.kind === 'final') {
        selectedItem.value = { id: 'analysis_completed', title: t('traceModal.analysisCompleted'), content: t('traceModal.analysisMarkedComplete'), created_at: traceData.value?.agent_execution?.completed_at }
        selectedItemType.value = 'block'
    }
}

// Step duration = planner LLM + tool. Falls back to the block's own span for
// blocks without planner/tool timing.
function getItemDurationMs(item: any): number | null {
    const timing = stepTimingFor(item)
    if (timing) return timing.totalMs
    const block = item?.ref || item
    if (typeof block?.duration_ms === 'number') return block.duration_ms
    return null
}

function humanizeStage(stage: string): string {
    return stage.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase())
}

function formatTokens(n: number): string {
    if (n < 1000) return String(n)
    if (n < 1_000_000) return `${(n / 1000).toFixed(n < 10_000 ? 1 : 0)}k`
    return `${(n / 1_000_000).toFixed(1)}M`
}

function formatCost(usd: number): string {
    if (usd < 0.01) return '<$0.01'
    return `$${usd.toFixed(2)}`
}

const { durationMs: formatDuration } = useFormatDuration()
const formatSpeed = (rate: number | null) => formatTokensPerSecond(rate, locale.value)

const getSelectedItemIcon = () => 'i-heroicons-cog-6-tooth'

const getSelectedItemTitle = () => selectedItem.value?.title || t('traceModal.block')

const getStatusIcon = (status: string) => {
    if (status === 'error') return 'i-heroicons-x-circle'
    if (status === 'success' || status === 'completed') return 'i-heroicons-check-circle'
    return 'i-heroicons-clock'
}

const getStatusIconClass = (status: string) => {
    if (status === 'error') return 'w-3 h-3 text-red-600'
    if (status === 'success' || status === 'completed') return 'w-3 h-3 text-green-600'
    if (status === AWAITING_APPROVAL) return 'w-3 h-3 text-amber-600'
    return 'w-3 h-3 text-gray-500'
}

const getLeftItemIcon = (item: any) => {
    if (item.kind === 'overview') return 'i-heroicons-clipboard-document-list'
    if (item.kind === 'prompt') return 'i-heroicons-user'
    if (item.kind === 'instructions') return 'i-heroicons-cube'
    if (item.kind === 'final') return 'i-heroicons-check-circle'
    if (item.kind === 'feedback') return (item?.ref?.direction || 0) > 0 ? 'i-heroicons-hand-thumb-up' : 'i-heroicons-hand-thumb-down'
    const status = item?.ref?.status
    return getStatusIcon(status || '')
}

const getLeftItemIconClass = (item: any) => {
    if (item.kind === 'overview') return 'w-3 h-3 text-gray-500'
    if (item.kind === 'prompt') return 'w-3 h-3 text-blue-600'
    if (item.kind === 'instructions') return 'w-3 h-3 text-indigo-600'
    if (item.kind === 'final') return 'w-3 h-3 text-green-600'
    if (item.kind === 'feedback') return (item?.ref?.direction || 0) > 0 ? 'w-3 h-3 text-green-600' : 'w-3 h-3 text-red-600'
    const status = item?.ref?.status
    return getStatusIconClass(status || '')
}

const _df = useFormatDate()
const formatDate = (dateString: string) => {
    return _df.formatDateTime(dateString)
}

// Tool component helpers (matching index.vue)
function getToolComponent(toolName: string) {
    // Native per-list tools (submit_<list>) stream under their own name
    // before the gateway rewrite to submit_list.
    if (toolName?.startsWith('submit_')) return SubmitListTool
    switch (toolName) {
        case 'create_widget':
            return CreateWidgetTool
        case 'create_data':
            return CreateDataTool
        case 'inspect_data':
            return InspectDataTool
        case 'create_instruction':
            return CreateInstructionTool
        case 'edit_instruction':
            return EditInstructionTool
        case 'send_email':
            return SendEmailTool
        case 'react_to_message':
            return ReactToMessageTool
        case 'create_note':
            return CreateNoteTool
        case 'submit_list':
            return SubmitListTool
        case 'edit_note':
            return EditNoteTool
        case 'search_instructions':
            return SearchInstructionsTool
        case 'read_instruction':
            return ReadInstructionTool
        case 'delegate':
            return DelegateTool
        case 'decision':
            return DecisionTool
        case 'route_model':
            return RouteModelTool
        default:
            return null
    }
}

function shouldUseToolComponent(toolExecution: any): boolean {
    return getToolComponent(toolExecution.tool_name) !== null
}

// Watch for modal opening. Also lock body scroll while open — the pages that
// host this modal (diagnosis, report chat) scroll behind UModal's overlay
// otherwise (same workaround as InstructionModalComponent).
watch(() => props.modelValue, (newValue) => {
    if (newValue) {
        mobilePane.value = 'chat'
        fetchConversation()
        document.body.style.overflow = 'hidden'
    } else {
        document.body.style.overflow = ''
        // The editors live inside this dialog: don't let one come back with
        // the next run's trace.
        showQueryEditor.value = false
        showNewQuery.value = false
    }
})

onUnmounted(() => {
    // Restore body scroll if the host page unmounts while the modal is open
    document.body.style.overflow = ''
})
</script> 