<template>

	<!-- Loading until report and completions are fetched. `redirectingToViewer`
	     holds this state through the hand-off to /r/{id} for a viewer who only
	     has the dashboard, so the workspace never paints behind the redirect. -->
	<div v-if="(!report || ((!reportLoaded || redirectingToViewer) && messages.length === 0)) && !reportNotFound && !editRefused" class="h-app w-full flex items-center justify-center text-ink-muted">
		<Spinner class="w-5 h-5 me-2" />
		<span class="text-sm">{{ $t('reportView.loadingReport') }}</span>
	</div>

	<!-- Edit led here and the server refused the conversation: say so. Sending
	     them back to the dashboard looks like Edit does nothing. -->
	<div v-else-if="editRefused" class="h-app w-full flex flex-col items-center justify-center px-6 text-center text-ink-muted" data-testid="report-edit-refused">
		<UIcon name="i-heroicons-lock-closed" class="w-8 h-8" />
		<span class="mt-3 text-sm font-medium text-ink">{{ $t('reportView.editRefusedTitle') }}</span>
		<span class="mt-1 text-sm max-w-md">{{ $t('reportView.editRefusedBody') }}</span>
		<NuxtLink :to="`/d/${encodeURIComponent(requestedDashboardId || '')}`" class="mt-4 text-sm text-blue-500 hover:underline">{{ $t('reportView.backToDashboard') }}</NuxtLink>
	</div>

	<!-- Report not found / no access -->
	<div v-else-if="reportNotFound" class="h-app w-full flex flex-col items-center justify-center text-ink-muted">
		<span class="text-5xl font-light">404</span>
		<span class="mt-2 text-sm">{{ $t('reportView.reportNotFound') }}</span>
		<NuxtLink to="/reports" class="mt-4 text-sm text-blue-500 hover:underline">{{ $t('reportView.backToReports') }}</NuxtLink>
	</div>

	<!-- Deleted: nothing here can be written to any more, so no composer and no
	     Share. A new fork retired because none of its queries could run says
	     that instead (ForkPreparing below). -->
	<div v-else-if="reportDeleted && !retiredFork" class="h-app w-full flex flex-col items-center justify-center px-6 text-center text-ink-muted" data-testid="report-deleted">
		<UIcon name="i-heroicons-trash" class="w-8 h-8" />
		<h1 class="mt-3 text-sm font-medium text-ink">{{ $t('reportView.reportDeletedTitle') }}</h1>
		<p class="mt-1 text-sm max-w-md">{{ $t('reportView.reportDeletedBody') }}</p>
		<UButton to="/reports" color="gray" variant="ghost" class="mt-4">{{ $t('reportView.backToReports') }}</UButton>
	</div>

	<SplitScreenLayout v-else
		:isSplitScreen="isSplitScreen && !isMobile"
		:leftPanelWidth="leftPanelWidth"
		:isResizing="isResizing"
		@startResize="startResize"
	>
		<template #left>
	<div class="flex flex-col h-app overflow-y-hidden bg-white dark:bg-gray-900 relative">
		<ReportHeader
			v-if="report"
			:report="report"
			:isSplitScreen="isSplitScreen"
			:isStreaming="isStreaming"
			:isMobile="isMobile"
			:mobileView="mobileView"
			@toggleSplitScreen="toggleSplitScreen"
			@stop="abortStream"
			@update:mobileView="(v: any) => mobileView = v"
		/>

		<!-- Mobile right panel content (full screen) -->
		<div v-if="isMobile && mobileView !== 'chat'" class="flex-1 min-h-0 overflow-hidden flex flex-col">
			<div class="flex-1 min-h-0 p-2">
				<div class="h-full w-full bg-[#f8f8f7] rounded-xl border border-black/[0.08] overflow-hidden">
					<!-- Summary View -->
					<div v-if="mobileView === 'summary'" class="h-full overflow-y-auto">
						<ChatSummary
							:reportId="report_id"
							:scheduledPrompts="scheduledPrompts"
							:artifactList="reportArtifacts"
							:queryList="queryList"
							:queryExecutions="summaryQueries"
							:listSubmissions="summaryLists"
							:subAgents="summarySubAgents"
							:trainingInstructions="summaryInstructions"
							:pendingTrainingBuild="pendingTrainingBuild"
							:pendingTrainingBuildDiff="pendingTrainingBuildDiff"
							@approveTrainingBuild="onApproveTrainingBuild"
							@discardTrainingBuild="onDiscardTrainingBuild"
							@discardTrainingInstruction="onDiscardTrainingInstruction"
							@editScheduledPrompt="editScheduledPrompt"
							@openArtifact="handleOpenArtifact"
							@scrollToMessage="scrollToMessage"
						/>
					</div>
					<!-- Agent View -->
					<div v-else-if="mobileView === 'agent'" class="h-full overflow-y-auto">
						<ReportAgentPanel ref="mobileAgentPanelRef" :agents="currentAgents" @starter-click="handleExampleClick" @connected="handleAgentConnected" />
					</div>
					<!-- Dashboard View — a fork waits for its queries to run first -->
					<div v-else-if="mobileView === 'dashboard' && reportLoaded && report?.id && !forkReady" class="p-4">
						<ForkPreparing :nothing-ran="forkNothingRan" />
					</div>
					<ArtifactFrame
						v-else-if="mobileView === 'dashboard' && reportLoaded && report?.id"
						:key="artifactFrameKey"
						:report-id="report.id"
						:report="report"
						:artifacts="reportArtifacts"
						:latest-artifact="latestArtifact"
						:requested-artifact-id="requestedArtifactId"
						:requested-dashboard-id="requestedDashboardId"
						:agent-running="hasInProgressCompletion"
						:prefetch="artifactFramePrefetch"
						@close="mobileView = 'chat'"
						class="h-full"
					/>
					<!-- File View — the document the agent read, full screen. The
					     phone's stand-in for the desktop file side panel. -->
					<div v-else-if="mobileView === 'file' && panelFile" class="h-full min-h-0 flex flex-col overflow-hidden" data-testid="mobile-file-view">
						<div class="flex items-center gap-2 px-3 py-2 border-b border-black/[0.08] text-xs font-medium text-ink-2">
							<Icon :name="panelFile.kind === 'image' ? 'heroicons:photo' : panelFile.kind === 'model' ? 'heroicons:cube' : 'heroicons:document-text'" class="w-3.5 h-3.5 shrink-0" />
							<span class="truncate">{{ panelFile.name || $t('filePreview.document') }}</span>
						</div>
						<div class="flex-1 min-h-0 p-2 flex flex-col overflow-hidden">
							<FilePreview
								:key="panelFile.fileId"
								:kind="panelFile.kind"
								:file-id="panelFile.fileId"
								:image-file-ids="panelFile.imageFileIds"
								:target-page="panelFile.targetPage"
								:pages-total="panelFile.pagesTotal"
								:name="panelFile.name"
								:expanded="true"
								@open="(fid: string) => openImagePreview({ id: fid, filename: panelFile?.name || '' })"
							/>
						</div>
					</div>
				</div>
			</div>
		</div>

		<!-- Chat content (hidden on mobile when viewing other tabs) -->
		<template v-if="!isMobile || mobileView === 'chat'">
		<!-- Fork banner -->
		<ForkBanner
			v-if="isFork"
			:forked-from-id="report.forked_from_id"
			:forked-from-dashboard-id="report.forked_from_artifact_id"
			:forked-from-title="report.forked_from_title"
			:forked-from-user-name="report.forked_from_user_name"
		/>
		<!-- A conversation that joined a dashboard (collab01): whose work it
		     continues and what changed before. Renders nothing otherwise.
		     No remount on its rerun-done: the dashboard watches its own
		     pending queries and loads the rows itself (ArtifactFrame
		     watchHydration), and a remount would drop which ones failed. -->
		<ContinuedFromCard
			v-if="reportLoaded && report?.id"
			:report-id="report.id"
		/>

		<!-- Quick jump between prompts: a rail of ticks pinned over the
		     inline-start edge of the scroller (outside it, so it never scrolls) -->
		<TurnNavigator :turns="navTurns" :container="scrollContainer" :content="transcriptContent" @jump="jumpToTurn" />

		<!-- Messages -->
		<div class="flex-1 overflow-y-auto mt-4 pb-4 chat-messages" :class="{ 'compact-messages': isExcel }" ref="scrollContainer" @scroll.passive="onScroll" @wheel.passive="onFollowWheel" @touchstart.passive="endPinHold" @click.capture="onTranscriptToggleClick">
			<div ref="transcriptContent" data-testid="transcript" class="ps-3 pe-3 sm:px-4 pb-[3px] max-w-chat w-full mx-auto" :style="pinMinHeightPx ? { minHeight: pinMinHeightPx + 'px' } : undefined">

				<!-- Forked queries panel (shown for forked reports) — fetched
				     once, so it too waits until hydration has filled the steps -->
				<ForkPreparing v-if="isFork && !forkReady" :nothing-ran="forkNothingRan" class="mb-4" />
				<ForkedQueriesPanel
					v-else-if="forkedQueries.length > 0"
					:queries="forkedQueries"
					:artifact-ref="forkedArtifactRef"
				/>

				<!-- Fork summary separator -->
				<div v-if="isFork && nonSeedMessages.length > 0" class="flex items-center gap-3 my-4">
					<div class="flex-1 border-t border-dashed border-gray-200 dark:border-gray-700"></div>
					<span class="text-chat-3 text-gray-300 uppercase tracking-wider">{{ $t('reportView.yourConversation') }}</span>
					<div class="flex-1 border-t border-dashed border-gray-200 dark:border-gray-700"></div>
				</div>

				<ul v-if="messages.length > 0" class="mx-auto w-full">
					<!-- Top loader for older pages -->
					<li v-if="hasMore && isLoadingMore" class="text-ink-muted mb-2 text-xs text-center">
						<Spinner class="w-4 h-4 inline me-2" /> {{ $t('reportView.loadingOlderMessages') }}
					</li>
					<ResponseLanguageScope :locale="m.prompt?.response_locale" :question-dir="replyDirHints.get(String(m.id))" :blocks="m.completion_blocks" v-slot="{ t: responseT, dir: responseDir }" v-for="m in visibleMessages" :key="m._render_key || m.id" :data-message-id="m.id" :data-scroll-key="m._render_key || m.id" :data-message-role="m.role" class="transcript-message text-gray-700 dark:text-gray-300 text-chat" :class="{ 'turn-enter': (m._render_key || m.id) === pinnedId, 'message-search-hit': String(m.id) === highlightedMessageId }">
						<!-- Legacy compaction marker rows: hidden (the divider is
						     state-derived from the watermark, rendered below) -->
						<template v-if="(m as any).message_type === 'context_compaction'"></template>

						<!-- Fork summary card (special rendering) -->
						<div v-else-if="(m as any).is_fork_summary" class="rounded-lg border border-amber-100 dark:border-amber-500/30 bg-amber-50/50 dark:bg-amber-500/10 p-3 mb-4">
							<div class="flex items-center gap-1.5 text-xs text-amber-600 mb-2">
								<Icon name="heroicons:arrow-path-rounded-square" class="w-3.5 h-3.5" />
								<span class="font-medium">{{ responseT('reportView.summaryOfOriginal') }}</span>
							</div>
							<div class="text-xs text-gray-600 dark:text-gray-300 leading-relaxed whitespace-pre-line">{{ (m as any).completion?.content || '' }}</div>
						</div>

						<!-- Scheduled prompt: collapsible header + user bubble when expanded -->
						<div v-else-if="m.scheduled_prompt_id && m.role === 'user'">
							<button
								@click="toggleScheduledExpand(m.id)"
								class="w-full flex items-center gap-1.5 px-3 py-2 text-xs text-ink-muted rounded-lg border border-gray-100 dark:border-gray-800 bg-gray-50/50 dark:bg-gray-800/40 hover:bg-gray-50 dark:hover:bg-gray-800 transition-colors mb-2"
							>
								<Icon name="heroicons-clock" class="w-3.5 h-3.5" />
								<span class="font-medium text-ink-muted">{{ responseT('reportView.scheduledRun') }}</span>
								<span class="text-gray-300">{{ formatScheduledDate(m.created_at) }}</span>
								<span v-if="getScheduledStats(m)" class="text-gray-300">&middot;</span>
								<span v-if="getScheduledStats(m)" class="text-ink-muted">{{ getScheduledStats(m) }}</span>
								<Icon :name="isScheduledExpanded(m.id) ? 'heroicons-chevron-up' : 'heroicons-chevron-down'" class="w-3 h-3 ms-auto flex-shrink-0" />
							</button>
							<!-- User bubble shown inside the collapsible area -->
							<div v-if="isScheduledExpanded(m.id)" class="flex rounded-lg p-1 justify-end">
								<div class="flex items-start gap-2 max-w-[85%] w-full mb-4">
									<div class="flex-1 flex justify-end">
										<div class="user-bubble inline-block rounded-xl px-3 py-2 bg-surface-muted text-ink text-start" :dir="promptDir(m.prompt?.content)">
											<CollapsiblePrompt v-if="m.prompt?.content" class="pt-1">
												<InstructionText
													:text="m.prompt.content"
													:references="promptMentionsToRefs(m.prompt.mentions, agentIconTokens)"
													:prose="true"
												/>
											</CollapsiblePrompt>
										</div>
									</div>
									<div class="flex-shrink-0 hidden md:block md:w-[28px]">
										<div class="h-7 w-7 uppercase flex items-center justify-center text-xs rounded-full inline-block overflow-hidden" :class="report?.user?.image_url ? 'bg-gray-100 dark:bg-gray-800' : 'border border-blue-200 dark:border-blue-900/60 bg-blue-100 dark:bg-blue-900/50 text-blue-700 dark:text-blue-300'"><img v-if="report?.user?.image_url" :src="report.user.image_url" alt="" class="h-7 w-7 rounded-full object-cover" /><span v-else>{{ report?.user?.name?.charAt(0) || '?' }}</span></div>
									</div>
								</div>
							</div>
						</div>

						<!-- Scheduled system message: hide when user header is collapsed -->
						<template v-else-if="m.scheduled_prompt_id && m.role === 'system' && !isScheduledSystemExpanded(m)">
							<!-- collapsed -->
						</template>

						<!-- Agent check-in that ran quietly (did not notify): the reply
						     stays in the report, collapsed under its "Checked back:
						     nothing new" strip until expanded. -->
						<template v-else-if="m.role === 'system' && (m as any).trigger_source === 'checkin' && isQuietCheckinReplyCollapsed(m)">
							<!-- collapsed -->
						</template>

						<!-- Machine event entry (eval run finished, wait resumed): a
						     borderless, compact line aligned into the agent column —
						     same gutter as system messages, styled like a tool card. -->
						<div v-else-if="m.role === 'external' && (m as any).trigger_source && !(m as any).webhook_id" class="flex justify-start my-1.5">
							<div class="flex-1 min-w-0">
								<div
									class="flex items-center gap-1.5 text-xs text-gray-500 dark:text-gray-400 min-w-0"
									:class="isQuietCheckinStrip(m) ? 'cursor-pointer hover:text-gray-700 dark:hover:text-gray-300' : ''"
									:data-testid="(m as any).trigger_source === 'checkin' ? `checkin-strip-${m.id}` : undefined"
									@click="isQuietCheckinStrip(m) && toggleCheckinExpand(m.id)"
								>
									<Icon :name="machineEventIcon(m)" class="w-3.5 h-3.5 flex-shrink-0" :class="machineEventIconClass(m)" />
									<span class="truncate min-w-0" dir="auto">{{ machineEventLabel(m) }}</span>
									<Icon v-if="isQuietCheckinStrip(m)" :name="expandedCheckinIds.has(m.id) ? 'heroicons-chevron-up' : 'heroicons-chevron-down'" class="w-3 h-3 flex-shrink-0" />
									<span v-if="m.created_at" class="text-chat-3 text-ink-muted flex-shrink-0 ms-auto">{{ formatMessageDate(m.created_at) }}</span>
								</div>
								<!-- A tripped watch: its rule, and the prompt this run answers. -->
								<div v-if="watchEvent(m)" class="mt-1 ms-5 text-chat-3 text-ink-muted" data-testid="watch-event">
									<span>{{ ruleText(watchEvent(m).rule, t) }}</span>
									<NuxtLink v-if="watchEvent(m).watch_id" :to="`/automations?tab=watches&watch=${watchEvent(m).watch_id}`" class="ms-2 text-blue-600 hover:underline dark:text-blue-400">{{ t('watches.open') }}</NuxtLink>
									<p v-if="watchEvent(m).prompt" class="mt-1 whitespace-pre-line text-chat-2 text-ink-2" dir="auto">{{ watchEvent(m).prompt }}</p>
								</div>
							</div>
						</div>

						<!-- Inbound webhook event entry (compact, click to inspect the
						     delivery that caused this run). -->
						<div v-else-if="m.role === 'external'" class="my-2">
							<div
								class="flex items-center gap-2 px-3 py-2 rounded-lg border border-gray-100 dark:border-gray-800 bg-gray-50/50 dark:bg-gray-900/40 cursor-pointer hover:border-gray-200 dark:hover:border-gray-700"
								:data-testid="`webhook-event-${m.id}`"
								@click="toggleWebhookEvent(m.id)"
							>
								<Icon :name="webhookSourceIcon((m as any).external_platform)" class="w-3.5 h-3.5 text-ink-muted flex-shrink-0" />
								<span class="text-xs text-gray-600 dark:text-gray-400 truncate flex-1" dir="auto">{{ machineEventLabel(m) }}</span>
								<span v-if="m.status === 'in_progress'" class="flex items-center" :title="'Working…'">
									<Icon name="heroicons-eye" class="w-4 h-4 text-ink-muted animate-pulse" />
								</span>
								<Icon v-else-if="m.status === 'success'" name="heroicons-check-circle" class="w-4 h-4 text-green-500" :title="webhookActed(m) ? 'Responded' : 'No action needed'" />
								<Icon v-else-if="m.status === 'error'" name="heroicons-exclamation-circle" class="w-4 h-4 text-red-400" title="Error" />
								<span v-if="m.created_at" class="text-chat-3 text-ink-muted flex-shrink-0">{{ formatMessageDate(m.created_at) }}</span>
								<Icon :name="expandedWebhookIds.has(m.id) ? 'heroicons-chevron-up' : 'heroicons-chevron-down'" class="w-3.5 h-3.5 text-gray-300 dark:text-gray-600 flex-shrink-0" />
							</div>
							<div v-if="webhookDecision(m) && webhookDecision(m).act === false" class="mt-1 ps-3 text-chat-3 text-ink-muted italic">
								No action needed<span v-if="webhookDecision(m).reason"> — {{ webhookDecision(m).reason }}</span>
							</div>

							<!-- The delivery itself: what arrived, and with which headers. -->
							<div v-if="expandedWebhookIds.has(m.id)" class="mt-1 rounded-lg border border-gray-100 dark:border-gray-800 overflow-hidden" :data-testid="`webhook-payload-${m.id}`">
								<div v-if="webhookHeaders(m)" class="px-3 py-2 border-b border-gray-100 dark:border-gray-800">
									<div class="text-chat-3 font-medium uppercase tracking-wide text-ink-muted mb-1">{{ responseT('triggers.headers') }}</div>
									<div v-for="(v, k) in webhookHeaders(m)" :key="k" class="text-chat-3 font-mono text-gray-500 dark:text-gray-400 truncate">
										<span class="text-ink-muted">{{ k }}:</span> {{ v }}
									</div>
								</div>
								<div class="px-3 py-2">
									<div class="text-chat-3 font-medium uppercase tracking-wide text-ink-muted mb-1">{{ responseT('triggers.body') }}</div>
									<pre class="text-chat-3 font-mono text-gray-600 dark:text-gray-300 whitespace-pre-wrap break-all max-h-64 overflow-y-auto">{{ webhookRawPayload(m) }}</pre>
								</div>
							</div>
						</div>

						<!-- Silent session event (role='event'): render only UI-visible
						     kinds as a minimalistic strip; swallow hidden kinds so they
						     don't fall through to the generic renderer. -->
						<SessionEvent v-else-if="m.role === 'event' && isEventUiVisible(m)" :m="m" />
						<template v-else-if="m.role === 'event'"></template>

						<!-- Regular message rendering -->
						<div
							v-else
							class="flex rounded-lg px-1"
							:class="m.role === 'user' ? 'justify-end' : 'justify-start'"
						>
							<!-- User message (start-edge bubble; flips to opposite edge under RTL via ul dir) -->
							<template v-if="m.role === 'user'">
								<div class="group/usermsg relative flex flex-col items-end max-w-[85%] w-full ms-auto">
									<!-- The broadcast message this conversation started from (recipient only) -->
									<div v-if="report?.broadcast_message && m.id === firstUserMessageId" class="mb-1.5 w-full flex justify-end" data-testid="sent-broadcast-attachment">
										<BroadcastAttachment :delivery="report.broadcast_message" />
									</div>
									<!-- Steering badge: this message was injected into a running completion.
									     Flips to the applied state when the agent acks pickup. -->
									<div v-if="m.message_type === 'steering'" class="flex items-center gap-1 mb-0.5 text-chat-3" :class="isSteerApplied(m as any) ? 'text-green-600 dark:text-green-400' : 'text-amber-500'" data-testid="steering-badge">
										<Icon :name="isSteerApplied(m as any) ? 'heroicons-check-circle-solid' : 'heroicons-bolt-solid'" class="w-3 h-3" />
										<span>{{ isSteerApplied(m as any) ? responseT('reportView.steeringApplied') : responseT('reportView.steered') }}</span>
									</div>
									<div class="flex items-start gap-2 w-full">
										<!-- User message bubble -->
										<div class="flex-1 flex justify-end">
											<div class="user-bubble inline-block rounded-xl px-3 py-2 bg-surface-muted text-ink text-start" :class="m.message_type === 'steering' ? 'border border-amber-200 dark:border-amber-900/60' : ''" :dir="promptDir(m.prompt?.content)">
												<CollapsiblePrompt v-if="m.prompt?.content" class="pt-1">
													<PolishRequestCard v-if="parsePolishPrompt(m.prompt.content)" :request="parsePolishPrompt(m.prompt.content)!" />
													<FixErrorRequestCard v-else-if="parseFixErrorPrompt(m.prompt.content)" :request="parseFixErrorPrompt(m.prompt.content)!" />
													<ClarifyAnswerCard v-else-if="parseClarifyPrompt(m.prompt.content)" :answers="parseClarifyPrompt(m.prompt.content)!" />
													<InstructionText
														v-else
														:text="m.prompt.content"
														:references="promptMentionsToRefs(m.prompt.mentions, agentIconTokens)"
														:prose="true"
													/>
												</CollapsiblePrompt>
												<!-- Attached images thumbnail -->
												<div v-if="getAttachedImages(m).length > 0" class="mt-2 flex flex-wrap gap-1.5">
													<div v-for="file in getAttachedImages(m)" :key="file.id" class="relative group">
														<AuthenticatedImage
															:file-id="file.id"
															:alt="file.filename"
															img-class="h-16 w-16 object-cover rounded-lg border border-gray-200 dark:border-gray-700 cursor-pointer hover:opacity-90 transition-opacity"
															@click="openImagePreview(file)" />
													</div>
												</div>
											</div>
										</div>

									</div>
									<!-- Hover-reveal: copy + timestamp -->
									<div class="mt-1 flex items-center gap-2 opacity-0 group-hover/usermsg:opacity-100 group-focus-within/usermsg:opacity-100 transition-opacity duration-150">
										<UTooltip :text="copiedMessageId === m.id ? responseT('common.copied') : responseT('common.copy')" :popper="{ placement: 'bottom' }">
											<button
												@click="copyToClipboard(m.prompt?.content, m.id)"
												class="text-chat-3 text-ink-muted hover:text-ink-2 flex items-center gap-0.5"
											>
												<Icon :name="copiedMessageId === m.id ? 'heroicons-check' : 'heroicons-clipboard'" class="w-3 h-3" />
												{{ copiedMessageId === m.id ? responseT('common.copied') : responseT('common.copy') }}
											</button>
										</UTooltip>
										<!-- Rerun: same prompt as a new turn at the bottom (mentions, files, mode, model).
										     While a run is active it goes to the queue instead of a parallel run. -->
										<UTooltip v-if="canRerunPrompt(m)" :text="isRunBusy ? responseT('reportView.rerunQueuedTooltip') : responseT('reportView.rerunTooltip')" :popper="{ placement: 'bottom' }">
											<button
												type="button"
												data-testid="user-message-rerun"
												@click="rerunPrompt(m)"
												class="text-chat-3 text-ink-muted hover:text-ink-2 flex items-center gap-0.5"
											>
												<Icon name="heroicons-arrow-path-rounded-square" class="w-3 h-3" />
												{{ responseT('reportView.rerun') }}
											</button>
										</UTooltip>
										<!-- Rewind: remove this prompt and everything after it from the
										     conversation and the agent's context; the prompt goes back to
										     the box for editing. Idle-only (the server refuses mid-run). -->
										<UTooltip v-if="canRewindPrompt(m)" :text="isRunBusy ? responseT('reportView.rewindBusyTooltip') : responseT('reportView.rewindTooltip')" :popper="{ placement: 'bottom' }">
											<button
												type="button"
												data-testid="user-message-rewind"
												:disabled="isRunBusy"
												@click="askRewind(m)"
												class="text-chat-3 text-ink-muted hover:text-ink-2 disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-0.5"
											>
												<Icon name="heroicons-backward" class="w-3 h-3 rtl-flip" />
												{{ responseT('reportView.rewind') }}
											</button>
										</UTooltip>
										<span v-if="m.created_at" class="text-chat-3 text-ink-muted">{{ formatMessageDate(m.created_at) }}</span>
									</div>
								</div>
							</template>

							<!-- System / assistant message (left-aligned, keep existing styling) -->
							<template v-else>
                                <div class="flex w-full min-w-0 items-start gap-3" :dir="responseDir">
                                    <div v-if="!isMobile" class="w-6 shrink-0" :class="{ 'completion-enter': m._animateEntry }">
                                        <img :src="assistantLogoUrl" alt="" class="h-6 w-6 rounded object-contain" @error="assistantLogoFailed = true" />
                                    </div>
                                    <div class="assistant-content min-w-0 flex-1 text-start" @mouseover="citationChips.onOver($event, m)" @mouseout="citationChips.onOut($event)" @focusin="citationChips.onFocusIn($event, m)" @focusout="citationChips.onFocusOut($event)" @click="citationChips.onClick($event, m)" @keydown="citationChips.onKeydown($event)">
                                        <div class="mb-2 flex min-h-5 flex-wrap items-center gap-x-3 gap-y-1 text-chat-3 text-ink-muted" :class="{ 'completion-enter': m._animateEntry }">
                                            <!-- Placeholder while the model name is unknown; "BOW" only as a last resort (finished rows with no model). -->
                                            <span v-if="responseModelPending(m)" class="inline-block h-3 w-20 rounded bg-gray-200 dark:bg-gray-700 motion-safe:animate-pulse" aria-hidden="true" data-testid="response-model-pending" />
                                            <bdi v-else dir="ltr">{{ m.model ? responseModelName(m.model) : 'BOW' }}<span v-if="m.prompt?.reasoning_effort && m.prompt.reasoning_effort !== 'off'" class="ms-1 px-1 rounded bg-blue-50 dark:bg-blue-900/30 text-blue-600 dark:text-blue-300 text-2xs leading-4 inline-block align-middle">{{ effortLabel(m.prompt.reasoning_effort) }}</span></bdi>
                                        </div>
									<!-- System message -->
									<div>
											<RunActivityToggle v-if="runFold(m) && !runFold(m)!.live"
                                                :expanded="isRunExpanded(m)" :duration="runFoldDuration(m)"
                                                :translate="responseT" :has-steps="!!runFold(m)?.steps.length"
                                                @toggle="toggleRun(m)" />
											<!-- Sub-agent waves launched by this turn: one group line per wave -->
											<SubAgentWaveStrip
												v-for="w in wavesForMessage(m)"
												v-show="!runFold(m) || isRunExpanded(m) || isWaveLive(w)"
											:key="'wave-' + w.id"
											:wave="w"
											:wave-number="waveNumber(w)"
											:stopping="stoppingWaveId === w.id"
											@stopWave="stopWave"
										/>
										<!-- Render each completion block - unified structure -->
										<template v-for="(block, blockIndex) in visibleBlocks(m)" :key="block.id">
											<!-- Steering messages (outside the run fold: the user's own words
											     are never hidden behind "View steps") interleave into the block stream at the
											     moment they arrived: before the first block that started
											     after them. -->
											<div v-for="s in steersBeforeBlock(m, blockIndex)" :key="'steer-' + s.id" class="flex justify-end my-2" :data-message-id="s.id">
												<div class="flex flex-col items-end max-w-[85%]">
													<div class="flex items-center gap-1 mb-0.5 text-chat-3" :class="isSteerApplied(s) ? 'text-green-600 dark:text-green-400' : 'text-amber-500'" data-testid="steering-badge">
														<Icon :name="isSteerApplied(s) ? 'heroicons-check-circle-solid' : 'heroicons-bolt-solid'" class="w-3 h-3" />
														<span>{{ isSteerApplied(s) ? responseT('reportView.steeringApplied') : responseT('reportView.steered') }}</span>
													</div>
													<div class="user-bubble inline-block rounded-xl px-3 py-2 bg-surface-muted text-ink text-start border border-amber-200 dark:border-amber-900/60" :dir="promptDir(s.prompt?.content)">
														<CollapsiblePrompt v-if="s.prompt?.content" class="pt-1">
															<InstructionText
																:text="s.prompt.content"
																:references="promptMentionsToRefs(s.prompt.mentions, agentIconTokens)"
																:prose="true"
															/>
														</CollapsiblePrompt>
													</div>
												</div>
											</div>
											<div v-if="isRunBlockShown(m, block)" :data-block-id="block.id" class="response-block" :class="{ 'activity-only': !(block.content || block.plan_decision?.assistant || block.plan_decision?.final_answer) && !shouldShowToolWidgetPreview(block.tool_execution), 'run-activity': isRunActivityBlock(m, block), 'run-group-member': isGroupedTool(m, block) }" :data-run-final="isRunAnswerBlock(m, block) ? '' : undefined">
											<!-- Live ticker for a run of low-signal tool steps: one line that
											     morphs in place while the run works (crossfade between step
											     labels), then settles into a compact summary; click expands
											     the chain. Deliverables, errors, and non-chip blocks never
											     fold (see useBlockGrouping.ts). -->
											<Transition name="fade" appear>
												<BlockGroupTicker
													v-if="groupHeaderFor(m, block)"
													:group="groupHeaderFor(m, block)"
													:expanded="isGroupExpanded(groupHeaderFor(m, block).id)"
													@toggle="toggleGroup(groupHeaderFor(m, block).id)"
												/>
											</Transition>
											<div v-for="reasoningBlock in reasoningForGroup(m, block)" :key="`group-reasoning-${reasoningBlock.id}`" v-show="isGroupExpanded(groupHeaderFor(m, block).id)" class="thinking-box grouped-thinking">
												<button type="button" class="thinking-header" :aria-expanded="!isReasoningCollapsed(reasoningBlock.id)" @click="toggleReasoning(reasoningBlock.id)">
													<Icon :name="isReasoningCollapsed(reasoningBlock.id) ? 'heroicons-chevron-right' : 'heroicons-chevron-down'" class="w-4 h-4 text-ink-muted rtl-flip" />
													<span v-if="hasCompletedContent(block) || reasoningBlock.tool_execution" class="ms-1">
														{{ getThoughtProcessLabel(reasoningBlock) }}
													</span>
													<span v-else class="ms-1">
														<ThinkingLabel :label="t('reportView.thinking')" />
													</span>
												</button>
												<Transition name="fade">
													<div 
														v-if="!isReasoningCollapsed(reasoningBlock.id)" 
														:ref="el => setReasoningRef(reasoningBlock.id, el)"
														class="thinking-content"
													>
														<template v-if="reasoningBlock.plan_decision?.reasoning || reasoningBlock.reasoning">
															<MarkdownRender
																:content="reasoningBlock.reasoning || reasoningBlock.plan_decision?.reasoning || ''"
																:final="isBlockFinalized(reasoningBlock)"
																:typewriter="!isBlockFinalized(reasoningBlock)"
																:render-code-blocks-as-pre="true"
																class="markdown-content"
															/>
														</template>
													</div>
												</Transition>
											</div>
<!-- Keep prose visible when only this verification step is collapsed. -->
                                            <div v-if="isBlockFolded(m, block) && (block.tool_execution?.arguments_json?._verification_group_id || block.tool_execution?.result_json?.verification_group_id || block.tool_execution?.arguments_json?.artifact_id) && (block.content || block.plan_decision?.final_answer || block.plan_decision?.assistant)" class="block-content markdown-wrapper text-ink dark:text-gray-100" :dir="responseDir" :data-response-dir="responseDir">
                                                <MarkdownRender :content="answerMarkdown(m, block)" :final="isBlockFinalized(block)" :typewriter="!isBlockFinalized(block)" :render-code-blocks-as-pre="true" :custom-html-tags="FIGURE_TAGS" class="markdown-content" />
                                            </div>
                                            <div v-show="!isBlockFolded(m, block) && !isEditRunFolded(m, block)" class="response-block-body">
											<!-- 1. Thinking box (reasoning only) -->
											<div v-if="!reasoningActivityGroup(m, block) && (block.plan_decision?.reasoning || block.reasoning) && isRunReasoningShown(m, block)" class="thinking-box">
												<button type="button" class="thinking-header" :aria-expanded="!isReasoningCollapsed(block.id)" @click="toggleReasoning(block.id)">
													<Icon :name="isReasoningCollapsed(block.id) ? 'heroicons-chevron-right' : 'heroicons-chevron-down'" class="w-4 h-4 text-ink-muted rtl-flip" />
													<span v-if="hasCompletedContent(block) || block.tool_execution" class="ms-1">
														{{ getThoughtProcessLabel(block) }}
													</span>
													<span v-else class="ms-1">
														<ThinkingLabel :label="t('reportView.thinking')" />
													</span>
												</button>
												<Transition name="fade">
													<div 
														v-if="!isReasoningCollapsed(block.id)" 
														:ref="el => setReasoningRef(block.id, el)"
														class="thinking-content"
													>
														<template v-if="block.plan_decision?.reasoning || block.reasoning">
															<MarkdownRender
																:content="block.reasoning || block.plan_decision?.reasoning || ''"
																:final="isBlockFinalized(block)"
																:typewriter="!isBlockFinalized(block)"
																:render-code-blocks-as-pre="true"
																class="markdown-content"
															/>
														</template>
													</div>
												</Transition>
											</div>

							<!-- 2. Block content - assistant message (hybrid streaming) -->
							<!-- Prioritize final_answer over assistant - final_answer is the actual response -->
							<!-- Show content section when: content exists OR final_answer exists OR assistant exists -->
							<div v-if="(block.content || block.plan_decision?.final_answer || block.plan_decision?.assistant) && block.status !== 'error' && block.tool_execution?.tool_name !== 'clarify'" class="block-content markdown-wrapper text-ink dark:text-gray-100" :dir="responseDir" :data-response-dir="responseDir">
								<MarkdownRender
									:content="answerMarkdown(m, block)"
									:final="isBlockFinalized(block)"
									:typewriter="!isBlockFinalized(block)"
									:render-code-blocks-as-pre="true"
									:custom-html-tags="FIGURE_TAGS"
									class="markdown-content"
								/>
											</div>

							<ToolAgentScope v-if="toolGroupHeaderFor(m, block)" :executions="toolGroupExecutions(m, block)" :agents="toolAgents">
								<RunToolGroupRow :group="toolGroupHeaderFor(m, block)!"
									:expanded="isToolGroupExpanded(toolGroupHeaderFor(m, block)!.id)" :translate="responseT"
									@toggle="toggleToolGroup(toolGroupHeaderFor(m, block)!.id)" />
							</ToolAgentScope>
            <!-- 3. Tool execution (ALWAYS visible outside thinking) -->
												<div v-if="block.tool_execution && isRunToolShown(m, block)" class="tool-execution-container text-start" :class="{ 'ps-4': isGroupedTool(m, block) }"  :dir="responseDir" :data-step-id="block.tool_execution?.created_step?.id || block.tool_execution?.created_step_id || ''">
												<ToolAgentScope v-if="shouldUseToolComponent(block.tool_execution)" :executions="[block.tool_execution]" :nested="isGroupedTool(m, block)" :agents="toolAgents">
													<component
														:is="getToolComponent(block.tool_execution.tool_name)"
														:key="block.id"
														:tool-execution="block.tool_execution"
														:initially-collapsed="!!runFold(m)"
														:run-status="m.status"
														:edit-group-count="editRunInfo(m, block)?.count"
														:edit-group-last-new-text="editRunInfo(m, block)?.lastNewText"
														:edit-group-last-version="editRunInfo(m, block)?.lastVersion"
														:turn-active="m.status === 'in_progress' || !!(block as any)._client_arrived_at"
														:already-answered="block.tool_execution.tool_name === 'clarify' && m.id !== messages[messages.length - 1]?.id"
														:data-sources="report?.data_sources"
														:report-id="report_id"
														:system-completion-id="m.system_completion_id || m.id"
														:can-expand="canExpandTool(block.tool_execution)"
														@openFilePreview="openFilePreview"
														@openDataPanel="openDataPanel"
														@openListPanel="openListPanel"
														@toggleSplitScreen="toggleSplitScreen"
														@editQuery="handleEditQuery"
														@openArtifact="handleOpenArtifact"
														@openInstruction="openInstructionById"
														@openScheduledTask="openScheduledTaskById"
													/>
												</ToolAgentScope>
												<!-- Fallback to generic expandable tool display -->
												<div v-else>
													<div class="text-xs text-ink-muted mb-1">
														<span class="cursor-pointer hover:text-gray-700 dark:hover:text-gray-300" @click="toggleToolDetails(block.tool_execution.id)" v-if="block.tool_execution.tool_name !== 'clarify' && block.tool_execution.tool_name !== 'suggest_instructions'">
															{{ block.tool_execution.tool_name }}{{ toolActionLabel(block.tool_execution) }} ({{ block.tool_execution.status }})
														</span>
														<div v-if="isToolDetailsExpanded(block.tool_execution.id)" class="ms-2 mt-1 text-xs text-ink-muted bg-gray-50 dark:bg-gray-900 p-2 rounded">
															<div v-if="block.tool_execution.result_summary">{{ block.tool_execution.result_summary }}</div>
															<div v-if="block.tool_execution.duration_ms">{{ responseT('reportView.duration', { ms: block.tool_execution.duration_ms }) }}</div>
															<div v-if="block.tool_execution.created_widget_id" class="text-green-600">{{ responseT('reportView.widgetRef', { id: block.tool_execution.created_widget_id }) }}</div>
															<div v-if="block.tool_execution.created_step_id" class="text-purple-600">{{ responseT('reportView.stepRef', { id: block.tool_execution.created_step_id }) }}</div>
														</div>
													</div>
												</div>
												<!-- Background tool runs: clock, "Run in background", the
												     background chip. Under either card kind above. -->
												<ToolJobStrip
													v-if="block.tool_execution.backgroundable || block.tool_execution.background_at"
													:tool-execution="block.tool_execution"
													:report-id="report_id"
													:can-act="isReportOwner"
													:interactive="runIsInteractive(m)"
													@finished="onToolJobFinished"
												/>
											</div>
											
											<!-- Tool widget preview -->
											<div class="tool-preview text-start" :dir="responseDir" v-if="shouldShowToolWidgetPreview(block.tool_execution) && block.tool_execution && !runFold(m)">
												<ToolWidgetPreview :tool-execution="block.tool_execution" :can-expand="!isMobile" @toggleSplitScreen="toggleSplitScreen" @editQuery="handleEditQuery" @openDataPanel="openDataPanel" />
											</div>
											</div>

																		</div>
											</template>

											<FilePreview
												v-for="file in answerFiles(m)"
												:key="file.fileId"
												class="mt-4"
												data-testid="answer-file-preview"
												whole-page
												v-bind="file"
												can-expand
												@open="openFilePreview(file)"
												@expand="openFilePreview(file)"
											/>

											<!-- Outputs of a folded run stay reachable under its conclusion:
											     the cards the reader would open or act on, latest revision of
											     each, whether or not the steps are open. -->
											<div v-if="runDeliverables(m).length" class="run-deliverables mt-4 flex flex-col gap-3 text-start" :dir="responseDir" data-testid="run-deliverables">
												<template v-for="d in runDeliverables(m)" :key="'deliverable-' + d.id">
													<div v-if="shouldShowToolWidgetPreview(d.tool_execution)" class="tool-preview" :data-step-id="d.tool_execution?.created_step?.id || d.tool_execution?.created_step_id || ''">
														<ToolWidgetPreview :tool-execution="d.tool_execution" :can-expand="!isMobile" @toggleSplitScreen="toggleSplitScreen" @editQuery="handleEditQuery" @openDataPanel="openDataPanel" />
													</div>
													<div v-else-if="shouldUseToolComponent(d.tool_execution)" class="tool-execution-container" :data-step-id="d.tool_execution?.created_step?.id || d.tool_execution?.created_step_id || ''">
														<ToolAgentScope :executions="[d.tool_execution]" :agents="toolAgents">
															<component
																:is="getToolComponent(d.tool_execution.tool_name)"
																:tool-execution="d.tool_execution"
																:run-status="m.status"
																:edit-group-count="editRunInfo(m, d)?.count"
																:edit-group-last-new-text="editRunInfo(m, d)?.lastNewText"
																:edit-group-last-version="editRunInfo(m, d)?.lastVersion"
																:turn-active="m.status === 'in_progress'"
																:data-sources="report?.data_sources"
																:report-id="report_id"
																:system-completion-id="m.system_completion_id || m.id"
																:can-expand="canExpandTool(d.tool_execution)"
																@openFilePreview="openFilePreview"
																@openDataPanel="openDataPanel"
																@openListPanel="openListPanel"
																@toggleSplitScreen="toggleSplitScreen"
																@editQuery="handleEditQuery"
																@openArtifact="handleOpenArtifact"
																@openInstruction="openInstructionById"
																@openScheduledTask="openScheduledTaskById"
															/>
														</ToolAgentScope>
													</div>
													<!-- A step running (or that ran) in the background stays under the
													     answer with its chip and Stop, card or no card. -->
													<div v-if="d.tool_execution && (d.tool_execution.backgroundable || d.tool_execution.background_at)" class="text-start" :dir="responseDir" :data-testid="'deliverable-tool-job-' + d.id">
														<div v-if="!shouldUseToolComponent(d.tool_execution) && !shouldShowToolWidgetPreview(d.tool_execution)" class="text-xs text-ink-muted">
															<bdi>{{ d.tool_execution.arguments_json?.title || d.tool_execution.tool_name }}</bdi>
														</div>
														<ToolJobStrip
															:tool-execution="d.tool_execution"
															:report-id="report_id"
															:can-act="isReportOwner"
															:interactive="runIsInteractive(m)"
															@finished="onToolJobFinished"
														/>
													</div>
												</template>
											</div>

											<!-- What the answer rests on: its cited results, numbered as in the
											     text, plus any table the run made and did not cite. -->
											<RunSourcesRow
												v-if="m.status !== 'in_progress' || (runFold(m) && !runFold(m)!.live)"
												:items="runSources(m)"
												:translate="responseT"
												:dir="responseDir"
												@open="(item, el) => !canOpenHere(item.source) ? citationChips.pin(item.source, item.number, el) : openSourceInPane(item.source)"
												@preview="(item, el) => citationChips.preview(item.source, item.number, el)"
												@leave="citationChips.hideSoon()"
											/>

											<!-- Steering messages newer than every block: render after the stream tail -->
										<div v-for="s in steersAfterLastBlock(m)" :key="'steer-tail-' + s.id" class="flex justify-end my-2" :data-message-id="s.id">
											<div class="flex flex-col items-end max-w-[85%]">
												<div class="flex items-center gap-1 mb-0.5 text-chat-3" :class="isSteerApplied(s) ? 'text-green-600 dark:text-green-400' : 'text-amber-500'" data-testid="steering-badge">
													<Icon :name="isSteerApplied(s) ? 'heroicons-check-circle-solid' : 'heroicons-bolt-solid'" class="w-3 h-3" />
													<span>{{ isSteerApplied(s) ? responseT('reportView.steeringApplied') : responseT('reportView.steered') }}</span>
												</div>
												<div class="user-bubble inline-block rounded-xl px-3 py-2 bg-surface-muted text-ink text-start border border-amber-200 dark:border-amber-900/60" :dir="promptDir(s.prompt?.content)">
													<CollapsiblePrompt v-if="s.prompt?.content" class="pt-1">
														<InstructionText
															:text="s.prompt.content"
															:references="promptMentionsToRefs(s.prompt.mentions, agentIconTokens)"
															:prose="true"
														/>
													</CollapsiblePrompt>
												</div>
											</div>
										</div>

										<!-- Loop-level rescue notices: the run hit an internal error and
										     retried from its latest context (SSE planner.retry, reason
										     loop_error). Amber = recovered, not failed. -->
										<div v-for="(rn, rnIdx) in (m.retry_notices || [])" v-show="!runFold(m) || isRunExpanded(m)" :key="'retry-notice-' + rnIdx"
											class="my-2 text-xs text-amber-600 dark:text-amber-400"
											data-testid="loop-retry-notice">
											<div class="flex items-center gap-1.5" :class="rn.message ? 'cursor-pointer select-none' : ''" @click="rn.message && ((rn as any).expanded = !(rn as any).expanded)">
												<Icon name="heroicons-arrow-path" class="w-3.5 h-3.5 flex-shrink-0" />
												<span>
													{{ responseT('reportView.loopRetryNotice', { attempt: rn.attempt, max: rn.max_attempts || rn.attempt }) }}
												</span>
												<Icon v-if="rn.message" :name="(rn as any).expanded ? 'heroicons-chevron-down' : 'heroicons-chevron-right'" class="w-3 h-3 flex-shrink-0 opacity-60 rtl-flip" />
											</div>
											<div v-if="(rn as any).expanded && rn.message" class="mt-1 ms-5 text-chat-3 font-mono break-words text-amber-700/80 dark:text-amber-300/80" data-testid="loop-retry-error">
												{{ rn.message }}
											</div>
										</div>

										<!-- Knowledge group: harness-phase blocks rendered as a single collapsible card -->
										<KnowledgeGroup
											v-if="(m as any)._harness_running || (m.completion_blocks || []).some(b => (b as any).phase === 'knowledge_harness')"
											:blocks="((m.completion_blocks || []).filter(b => (b as any).phase === 'knowledge_harness') as any)"
											:harness-running="!!(m as any)._harness_running"
											:knowledge-harness-build="(m as any).knowledge_harness_build || null"
											@open-instruction="openInstructionById"
											@published="() => loadCompletions({ skipEstimate: true })"
										/>


									</div>

                                    <!-- Run-activity dot: always at the tail, for the whole live run (rules in composables/runWorkingDot.ts), with the elapsed time beside it. -->
                                    <RunLiveIndicator v-if="showWaitingIndicator(m)" class="flex" :label="$t('prompt.working')" :elapsed="liveElapsed(m)" data-testid="run-working-dot" />

									<!-- Show status messages for stopped/error completions -->
									<div data-completion-footer class="mt-2" v-if="isRealCompletion(m) && m.status === 'success'">
										<div class="flex items-center gap-1">
											<UTooltip v-if="responseText(m)" :text="copiedMessageId === m.id ? responseT('common.copied') : responseT('common.copy')" :popper="{ placement: 'top' }">
												<UButton
													:icon="copiedMessageId === m.id ? 'i-heroicons-check' : 'i-heroicons-clipboard'"
													color="gray"
													variant="ghost"
													size="xs"
													:aria-label="responseT('common.copy')"
													@click="copyToClipboard(responseText(m), m.id)"
												/>
											</UTooltip>
											<CompletionItemFeedback
												:completion="{ id: (m.system_completion_id || m.id) }"
												:feedbackScore="m.feedback_score || 0"
												:initialUserFeedback="m.user_feedback"
												@suggestionsLoading="() => handleSuggestionsLoading(m)"
												@suggestionsReceived="(suggestions) => handleSuggestionsReceived(m, suggestions)"
											/>

											<!-- Instructions loaded indicator with popover -->
											<UPopover v-if="visibleInstructions(m).length" :popper="{ placement: 'top-start' }" ref="instructionsPopoverRef">
												<UButton variant="ghost" color="gray" size="xs" class="!px-1.5">
													<Icon name="heroicons-cube" class="w-3.5 h-3.5" />
													<span class="text-xs text-gray-700 dark:text-gray-300 font-normal">{{ responseT('reportView.instructionsCount', { count: visibleInstructions(m).length }) }}</span>
												</UButton>
												<template #panel="{ close }">
													<div class="p-3 w-[380px] max-h-[300px] overflow-y-auto">
														<div class="text-chat-3 uppercase tracking-wide text-ink-muted mb-2">{{ responseT('reportView.instructionsLoaded') }}</div>
														<div class="space-y-0.5">
															<div
																v-for="ins in visibleInstructions(m)"
																:key="ins.id"
																class="flex items-center gap-2 px-2 py-1.5 rounded hover:bg-gray-50 dark:hover:bg-gray-800 cursor-pointer text-xs text-gray-700 dark:text-gray-300"
																@click="close(); openInstructionById(ins.id)"
															>
																<DataSourceIcon v-if="ins.data_source_type || ins.data_source_icon" :type="ins.data_source_type" :icon-token="ins.data_source_icon_token" :icon="ins.data_source_icon" class="h-3.5 w-3.5 flex-shrink-0" />
																<Icon v-else name="heroicons-cube" class="w-3.5 h-3.5 text-ink-muted flex-shrink-0" />
																<span v-text-dir class="flex-1 truncate">{{ ins.title || responseT('reportView.untitled') }}</span>
																<span class="text-chat-3 text-ink-muted flex-shrink-0">{{ ins.category || 'general' }}</span>
																<span class="text-chat-3 px-1.5 py-0.5 rounded flex-shrink-0"
																	:class="(ins.load_mode || 'always') === 'always'
																		? 'bg-green-50 text-green-600 dark:bg-green-500/15 dark:text-green-400'
																		: 'bg-blue-50 text-blue-600 dark:bg-blue-500/15 dark:text-blue-400'">
																	{{ getLoadModeLabel(ins.load_mode) }}
																</span>
															</div>
														</div>
													</div>
												</template>
											</UPopover>

											<!-- Debug button -->
											<button
												v-if="canViewTrace"
												@click="openTraceModal(m.system_completion_id || m.id)"
												class="flex items-center justify-center w-6 h-6 hover:bg-gray-50 dark:hover:bg-gray-800 rounded-md transition-colors group"
												:title="responseT('reportView.viewAgentTrace')"
											>
												<Icon name="heroicons-bug-ant" class="w-4 h-4 text-gray-500 group-hover:text-gray-900 dark:group-hover:text-gray-100" />
											</button>

											<!-- Total run duration + AI message timestamp -->
											<span v-if="runDurationLabel(m)" class="text-chat-3 text-ink-muted ms-1 tabular-nums" data-testid="run-duration">{{ runDurationLabel(m) }}</span>
											<span v-if="m.created_at" class="text-chat-3 text-ink-muted ms-1">
												<span v-if="runDurationLabel(m)" class="me-1">·</span>{{ formatMessageDate(m.created_at) }}
											</span>
										</div>
									</div>

									<!-- Instruction Suggestions (below thumbs) - show when loading or has suggestions -->
									<RevealTransition :show="report?.mode !== 'training' && !((m.completion_blocks || []).some(b => (b as any).phase === 'knowledge_harness')) && !!((m.instruction_suggestions && m.instruction_suggestions.length > 0) || m.instruction_suggestions_loading)">
									<div class="mt-3">
										<InstructionSuggestions
											:tool-execution="{
												id: `suggestions-${m.id}`,
												tool_name: 'suggest_instructions',
												status: m.instruction_suggestions_loading ? 'running' : 'success',
												result_json: { drafts: m.instruction_suggestions || [] }
											}"
										/>
									</div>
									</RevealTransition>
									<!-- Follow-up suggestions (below thumbs, latest message only) -->
									<RevealTransition :show="isFollowUpsEnabled && m.id === lastMessageId && !!((m as any).follow_ups?.length)">
										<FollowUpSuggestions
											:suggestions="(m as any).follow_ups"
											:disabled="isStreaming || isCompletionInProgress"
											@select="handleFollowUpClick"
										/>
									</RevealTransition>
									<div v-if="m.status === 'stopped'" class="flex items-center gap-1 text-chat-3 text-ink-muted mt-2">
										<Icon name="heroicons-stop-circle" class="w-4 h-4 shrink-0" />
										{{ responseT('reportView.generationStopped') }}
									</div>
									<!-- dir="auto": an error can be in the UI language (e.g. a PII block)
									     while the transcript follows the question's language. -->
									<div v-else-if="m.status === 'error'" class="text-xs text-red-500 mt-2" dir="auto">
										{{ getMessageError(m) || t('reportView.anErrorOccurred') }}
									</div>
								</div>
                                </div>
							</template>
						</div>

						<!-- Compaction boundary: everything above this line (up to the
						     watermark) is summarized for the agent; below is verbatim
						     context. State-derived — moves when the watermark advances,
						     never interleaves with streaming content. -->
						<div
							v-if="compactionWatermarkId && m.id === compactionWatermarkId && !clearCutoffIds.has(String(compactionWatermarkId))"
							class="flex items-center gap-3 my-4"
							data-testid="compaction-divider"
						>
							<div class="flex-1 border-t border-dashed border-gray-200 dark:border-gray-700"></div>
							<UPopover :popper="{ placement: 'bottom' }" @update:open="(o: boolean) => { if (o) loadCompactionSummary() }">
								<button
									type="button"
									data-testid="compaction-divider-button"
									class="flex items-center gap-1.5 text-chat-3 text-ink-muted uppercase tracking-wider hover:text-gray-700 dark:hover:text-gray-200 transition-colors"
									:title="responseT('reportView.compactionShowSummary')"
									@click="loadCompactionSummary"
								>
									<Icon :name="compactionInfo?.degraded ? 'heroicons:exclamation-triangle' : 'heroicons:archive-box-arrow-down'" class="w-3 h-3" :class="compactionInfo?.degraded ? 'text-amber-500' : ''" />
									{{ responseT('prompt.compactedHistoryAbove') }}
									<span
										v-if="compactionInfo && compactionInfo.turns"
										class="normal-case tracking-normal font-mono"
										data-testid="compaction-divider-stats"
									>· {{ responseT('reportView.compactionTurns', { turns: compactionInfo.turns }) }}</span>
								</button>
								<template #panel>
									<div class="w-[min(28rem,90vw)] max-h-80 overflow-y-auto p-3 text-xs" data-testid="compaction-summary-panel">
										<div class="font-medium text-gray-900 dark:text-white mb-1">{{ responseT('reportView.compactionSummaryTitle') }}</div>
										<p class="text-ink-muted mb-2">{{ responseT('reportView.compactionSummaryHint') }}</p>
										<p v-if="compactionInfo?.before != null && compactionInfo?.after != null" class="text-ink-muted mb-2 font-mono text-2xs" data-testid="compaction-last-stats">
											{{ responseT('reportView.compactionLast', { before: fmtTokensShort(compactionInfo.before), after: fmtTokensShort(compactionInfo.after) }) }}
										</p>
										<p v-if="compactionInfo?.degraded" class="text-amber-600 dark:text-amber-400 mb-2">{{ responseT('prompt.slash.compact.degraded') }}</p>
										<div v-if="compactionSummaryLoading" class="flex items-center gap-2 text-ink-muted"><Spinner class="w-3 h-3" /></div>
										<pre v-else class="whitespace-pre-wrap font-sans text-gray-700 dark:text-gray-300 leading-relaxed" dir="auto">{{ compactionSummary || '—' }}</pre>
									</div>
								</template>
							</UPopover>
							<div class="flex-1 border-t border-dashed border-gray-200 dark:border-gray-700"></div>
						</div>

						<!-- /clear boundary: the agent sees nothing above this line.
						     State-derived, one per clear, anchored on a visible turn. -->
						<div
							v-if="clearAnchorIds.has(String(m.id))"
							class="flex items-center gap-3 my-4"
							data-testid="context-cleared-divider"
							:title="responseT('reportView.contextClearedDividerHint')"
						>
							<div class="flex-1 border-t border-gray-300 dark:border-gray-600"></div>
							<span class="flex items-center gap-1.5 text-chat-3 text-ink-muted uppercase tracking-wider">
								<Icon name="heroicons:scissors" class="w-3 h-3" />
								{{ responseT('reportView.contextClearedDivider') }}
							</span>
							<div class="flex-1 border-t border-gray-300 dark:border-gray-600"></div>
						</div>
					</ResponseLanguageScope>
					<li v-if="compactingNow" data-testid="compacting-indicator" class="flex items-center gap-2 my-3 text-xs text-ink-muted" role="status">
						<Spinner class="w-3 h-3" />
						{{ $t('reportView.compactingContext') }}
					</li>
			</ul>
			<div v-else-if="!completionsLoaded" class="mt-32 flex items-center justify-center text-ink-muted">
				<Spinner class="w-4 h-4 me-2" />
				<span class="text-sm">{{ $t('reportView.loadingReport') }}</span>
			</div>
			<ReportEmptyState
				v-else
				:mode="currentPromptMode"
				 :available-folders="availableFolders" :folder-ids="folderIds" @toggle-folder="promptBoxRef?.chooseFolder($event)" @auto="promptBoxRef?.chooseAuto()"
                    :available-agents="availableAgents"
				:current-agents="currentAgents"
				:agents-are-auto="agentsAreAuto"
				@toggle-agent="toggleAgentSelection"
				@starter="handleExampleClick"
			/>
			</div>
		</div>

		<!-- Jump-to-latest pill. A zero-height sibling of the scroll area (not a
		     child, which would scroll away with the content) so it floats over
		     the bottom edge of the timeline, above the prompt box. -->
		<div v-if="showJumpToLatest" class="relative h-0 shrink-0 z-10">
			<button
				type="button"
				data-testid="jump-to-latest"
				@click="jumpToLatest"
				class="absolute bottom-3 left-1/2 -translate-x-1/2 inline-flex items-center gap-1.5 rounded-full border border-gray-200 bg-white/95 px-3 py-1.5 text-xs font-medium text-gray-700 shadow-md backdrop-blur hover:bg-gray-50 dark:border-gray-700 dark:bg-gray-800/95 dark:text-gray-200 dark:hover:bg-gray-700"
			>
				<UIcon name="i-heroicons-arrow-down" class="w-3.5 h-3.5" />
				{{ $t('reportView.jumpToLatest') }}
			</button>
		</div>

		<!-- Minimal reconnect banner while polling after refresh (bottom, above prompt) -->
		<div v-if="isPolling" class="mx-auto px-4 mt-2 mb-2 max-w-chat w-full">
			<div class="text-xs text-ink-muted flex items-center">
				<Spinner class="w-3 h-3 me-2 text-ink-muted" />
				<span class="poll-shimmer">Loading… showing recent progress</span>
			</div>
		</div>
		<div v-if="report.report_type === 'test'" class="mx-auto px-4 mt-2 mb-2 max-w-chat w-full">
			<div class="text-xs text-ink-muted flex items-center">
				<span class="text-xs">
					<span class="font-medium bg-yellow-100 dark:bg-yellow-500/15 text-yellow-800 dark:text-yellow-300 px-2 py-1 rounded-md">Note
						This report is a report generated from a test run
					</span>
					</span>
				</div>
			</div>
		<div v-if="report.external_platform?.platform_type === 'mcp'" class="mx-auto px-4 mt-2 mb-2 max-w-chat w-full">
			<div class="text-xs flex items-center">
				<span class="font-medium bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 px-3 py-2 rounded-md flex items-center gap-2">
					<img src="/icons/mcp.png" class="h-4 w-4" />
					<span>This session was created via MCP. The conversation reflects tool calls made by an external AI assistant. You can view the generated data and visualizations above.</span>
				</span>
			</div>
		</div>
		<div v-if="report.external_platform?.platform_type === 'slack'" class="mx-auto px-4 mt-2 mb-2 max-w-chat w-full">
			<div class="text-xs flex items-center">
				<span class="font-medium bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 px-3 py-2 rounded-md flex items-center gap-2">
					<img src="/icons/slack.png" class="h-4 w-4" />
					<span>This session was created via Slack.</span>
				</span>
			</div>
		</div>
		<div v-if="report.external_platform?.platform_type === 'teams'" class="mx-auto px-4 mt-2 mb-2 max-w-chat w-full">
			<div class="text-xs flex items-center">
				<span class="font-medium bg-blue-50 dark:bg-blue-500/15 text-blue-700 dark:text-blue-300 px-3 py-2 rounded-md flex items-center gap-2">
					<img src="/icons/teams.png" class="h-4 w-4" />
					<span>This session was created via Microsoft Teams.</span>
				</span>
			</div>
		</div>
		<!-- A run here used a private connection (a personal connector): tell
		     its owner what Monitoring shows other people about it. -->
		<div v-if="monitoringPrivate && isReportOwner" class="mx-auto px-4 mt-2 mb-2 max-w-chat w-full" data-testid="report-private-lock">
			<div class="text-xs flex items-center">
				<span class="font-medium bg-gray-100 dark:bg-gray-800 text-gray-700 dark:text-gray-300 px-3 py-2 rounded-md flex items-center gap-2" :title="$t('reportPrivacy.lockHint')">
					<UIcon name="i-heroicons-lock-closed" class="w-4 h-4 shrink-0" />
					<span>{{ $t('reportPrivacy.lock') }}</span>
				</span>
			</div>
		</div>
		<div v-if="report.external_platform?.platform_type === 'excel' && !isExcel" class="mx-auto px-4 mt-2 mb-2 max-w-chat w-full">
			<div class="text-xs flex items-center">
				<span class="font-medium bg-green-50 dark:bg-green-500/15 text-green-700 dark:text-green-300 px-3 py-2 rounded-md flex items-center gap-2">
					<img src="/data_sources_icons/excel.png" class="h-4 w-4" />
					<span>This session was created via Excel.</span>
				</span>
			</div>
		</div>
		<!-- Read-only bar for project collaborators: view + fork, no composer -->
		<div v-if="report && !isReportOwner && !reportDeleted" class="shrink-0 bg-white dark:bg-gray-900">
			<div :class="['mx-auto w-full pb-4', isExcel ? 'px-0' : 'px-0 max-w-none sm:px-4 sm:max-w-chat']">
				<div class="flex items-center justify-between gap-3 rounded-xl border border-gray-200 dark:border-gray-800 px-4 py-3" data-testid="readonly-bar">
					<div class="flex items-center gap-2 min-w-0 text-sm text-gray-500 dark:text-gray-400">
						<UIcon name="i-heroicons-lock-closed" class="w-4 h-4 shrink-0" />
						<span class="truncate">{{ $t('projects.readOnlyBy', { name: report.user?.name || '' }) }}</span>
					</div>
					<button
						type="button"
						data-testid="fork-to-edit"
						:disabled="isForking"
						@click="forkThisReport"
						class="shrink-0 inline-flex items-center gap-1.5 px-3 py-1.5 text-sm font-medium rounded-md bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50"
					>
						<UIcon name="i-heroicons-arrow-uturn-right" class="w-4 h-4" />
						{{ isForking ? $t('common.loading') : $t('projects.forkToEdit') }}
					</button>
				</div>
			</div>
		</div>
		<!-- Prompt box (in normal flow at the bottom of the left column) -->
		<div v-else-if="!reportDeleted" class="shrink-0 bg-white dark:bg-gray-900">
			<div :class="['mx-auto w-full', isExcel ? 'px-0' : 'px-0 max-w-none sm:px-4 sm:max-w-chat']">
				<!-- An older version is open in the editor: the next edit builds
				     on it (collab01). Said only then, with the way back. -->
				<!-- Viewing a version from elsewhere: it is read-only; say what
				     the next edit builds on, and offer to edit it here. -->
				<div v-if="openVersion && openVersion.viewing_version != null"
					class="mx-2 sm:mx-0 mb-1.5 flex items-center gap-2 text-xs text-blue-800 dark:text-blue-300 bg-blue-50 dark:bg-blue-950/40 border border-blue-200 dark:border-blue-900 rounded-lg px-3 py-1.5"
					data-testid="prompt-viewing-version">
					<UIcon name="i-heroicons-eye" class="w-4 h-4 shrink-0" />
					<span class="flex-1 min-w-0">{{ $t('dashboardCollab.versions.nextEditViewing', { n: openVersion.viewing_version, here: openVersion.version }) }}</span>
					<button type="button" class="font-medium underline underline-offset-2 shrink-0" data-testid="prompt-edit-here" @click="editViewingHere">
						{{ $t('dashboardCollab.versions.editHere', { n: openVersion.viewing_version }) }}
					</button>
				</div>
				<div v-else-if="openVersion && openVersion.version_id !== openVersion.newest_id"
					class="mx-2 sm:mx-0 mb-1.5 flex items-center gap-2 text-xs text-amber-800 dark:text-amber-300 bg-amber-50 dark:bg-amber-950/40 border border-amber-200 dark:border-amber-900 rounded-lg px-3 py-1.5"
					data-testid="prompt-open-version">
					<UIcon name="i-heroicons-information-circle" class="w-4 h-4 shrink-0" />
					<span class="flex-1 min-w-0">{{ $t('dashboardCollab.versions.nextEditBuildsOn', { n: openVersion.version, newest: openVersion.newest_version }) }}</span>
					<button type="button" class="font-medium underline underline-offset-2 shrink-0" data-testid="prompt-open-newest" @click="openNewestVersion">
						{{ $t('dashboardCollab.versions.openNewest', { n: openVersion.newest_version }) }}
					</button>
				</div>
				<PromptBoxV2 allow-folder-scope
                    @update:available-folders="availableFolders = $event" @update:folder-ids="folderIds = $event"
					ref="promptBoxRef"
					:report_id="report_id"
					:project="report?.project || null"
					@projectChanged="(p: any) => { if (report) { report.project = p; report.project_id = p?.id || null } }"
					:initialSelectedDataSources="report?.data_sources || []"
					:initialMode="report?.mode || 'chat'"
					:initialModel="report?.model_id || ''"
					:initialHarness="report?.harness_id || ''"
					:initialEffort="report?.reasoning_effort || ''"
					:initialPermissionMode="report?.permission_mode || ''"
					:textareaContent="prefillText"
					:latestInProgressCompletion="(isCompletionInProgress || hasInProgressCompletion) ? { hasFirstToken: inProgressHasFirstToken, startedAt: inProgressStartedAt, awaitingInput: inProgressAwaitingInput } : undefined"
					:isStopping="false"
                    :hide-working-indicator="hasInProgressCompletion"
					:queryList="queryList"
					:scheduledPrompts="scheduledPrompts"
					:trainingInstructions="summaryInstructions"
						:pendingTrainingBuild="pendingTrainingBuild"
						:pendingTrainingBuildDiff="pendingTrainingBuildDiff"
						:isPublishingBuild="isPublishingBuild"
						@approveTrainingBuild="onApproveTrainingBuild"
						@discardTrainingBuild="onDiscardTrainingBuild"
						@discardTrainingInstruction="onDiscardTrainingInstruction"
					@contextCompacted="applyCompactionResult"
					@contextCleared="applyClearResult"
					:hasArtifacts="hasArtifacts"
					:compact="isExcel"
					:queuedPrompts="queuedPrompts"
					:backgroundWaves="subAgentWaves"
					@stopSubAgent="stopSubAgent"
					@stopWave="stopWave"
					@submitCompletion="onSubmitCompletion"
					@queueCompletion="onQueuePrompt"
					@removeQueuedPrompt="onRemoveQueuedPrompt"
					@steerQueuedPrompt="onSteerQueuedPrompt"
					@stopGeneration="abortStream"
					@viewDashboard="() => { if (isMobile) { mobileView = 'dashboard'; } else { if (!isSplitScreen) toggleSplitScreen(); rightPanelView = 'artifact'; } }"
					@scrollToMessage="scrollToMessage"
					@editScheduledPrompt="editScheduledPrompt"
					@editTrainingInstruction="editTrainingInstruction"
					@openInstructions="() => { if (isMobile) { mobileView = 'agent'; } else { if (!isSplitScreen) toggleSplitScreen(); rightPanelView = 'agent'; } }"
					@update:selectedDataSources="(val: any[]) => currentAgents = val"
					@update:availableDataSources="(val: any[]) => availableAgents = val"
					@update:autoMode="(val: boolean) => agentsAreAuto = val"
					@update:mode="(m: any) => currentPromptMode = m"
					@deleteScheduledPrompt="deleteScheduledPrompt"
					@toggleScheduledPrompt="toggleScheduledPromptActive"
					@scheduledPromptSaved="loadScheduledPrompts"
					@filesChanged="onReportFilesChanged"
					:showContextIndicator="showContextIndicator"
				/>
			</div>
		</div>
		</template>
		<!-- Training instruction edit modal -->
		<InstructionModalComponent
			v-model="showTrainingInstructionModal"
			:instruction="editingTrainingInstruction"
			:initial-type="'global'"
			@instruction-saved="showTrainingInstructionModal = false"
		/>
		<!-- Edit scheduled prompt modal -->
		<ScheduledPromptModal
			v-model="showEditScheduledPromptModal"
			:reportId="report_id"
			:scheduledPrompt="editingScheduledPrompt"
			:initialDataSources="report?.data_sources || []"
			@saved="loadScheduledPrompts"
		/>
	</div>
		</template>
		<template #right-header>
			<div class="flex items-center gap-1">
				<ReportPanelTabs :view="rightPanelView" :agents="currentAgents" @update:view="rightPanelView = $event" />
				<!-- Only while a query result is open in the pane. Transient, with
				     its own dismiss; closing returns to the view that was open. -->
				<button
					v-if="panelData"
					@click="rightPanelView = 'data'"
					class="flex items-center gap-1.5 ps-3 pe-2 py-1.5 text-xs font-medium rounded-lg transition-colors max-w-[220px]"
					:class="rightPanelView === 'data'
						? 'text-gray-900 dark:text-white bg-gray-100 dark:bg-gray-800'
						: 'text-ink-muted hover:text-ink-2'"
					data-testid="data-panel-tab"
				>
					<Icon :name="panelData.visual ? 'heroicons:chart-bar' : 'heroicons:table-cells'" class="w-3.5 h-3.5 shrink-0" />
					<span v-text-dir class="truncate">{{ panelData.title || $t('tools.widgetPreview.dataTab') }}</span>
					<Icon
						name="heroicons:x-mark"
						class="w-3 h-3 shrink-0 hover:text-gray-700 dark:hover:text-gray-200"
						:aria-label="$t('tools.widgetPreview.closeDataPanel')"
						data-testid="data-panel-close"
						@click.stop="closeDataPanel"
					/>
				</button>
				<!-- Only while a broadcast is open (from its card or ?broadcast=). -->
				<button
					v-if="panelBroadcastId"
					@click="rightPanelView = 'broadcast'"
					class="flex items-center gap-1.5 ps-3 pe-2 py-1.5 text-xs font-medium rounded-lg transition-colors max-w-[220px]"
					:class="rightPanelView === 'broadcast'
						? 'text-gray-900 dark:text-white bg-gray-100 dark:bg-gray-800'
						: 'text-ink-muted hover:text-ink-2'"
					data-testid="broadcast-panel-tab"
				>
					<Icon name="heroicons:megaphone" class="w-3.5 h-3.5 shrink-0" />
					<span class="truncate">{{ $t('broadcasts.panel.tab') }}</span>
					<Icon
						name="heroicons:x-mark"
						class="w-3 h-3 shrink-0 hover:text-gray-700 dark:hover:text-gray-200"
						data-testid="broadcast-panel-close"
						@click.stop="closeBroadcastPanel"
					/>
				</button>
				<!-- Only while a sub-agent's run is open from its delegate card. -->
				<button
					v-if="panelSubAgentId"
					@click="rightPanelView = 'subAgent'"
					class="flex items-center gap-1.5 ps-3 pe-2 py-1.5 text-xs font-medium rounded-lg transition-colors max-w-[220px]"
					:class="rightPanelView === 'subAgent'
						? 'text-gray-900 dark:text-white bg-gray-100 dark:bg-gray-800'
						: 'text-ink-muted hover:text-ink-2'"
					data-testid="sub-agent-panel-tab"
				>
					<Icon name="heroicons:user-group" class="w-3.5 h-3.5 shrink-0" />
					<bdi class="truncate">{{ panelSubAgentTitle || $t('tools.delegate.label') }}</bdi>
					<Icon
						name="heroicons:x-mark"
						class="w-3 h-3 shrink-0 hover:text-gray-700 dark:hover:text-gray-200"
						:aria-label="$t('tools.delegate.runPanel.close')"
						data-testid="sub-agent-panel-close"
						@click.stop="closeSubAgentRunPanel"
					/>
				</button>
				<!-- Only while a list is open from a submit card. -->
				<button
					v-if="panelList"
					@click="rightPanelView = 'list'"
					class="flex items-center gap-1.5 ps-3 pe-2 py-1.5 text-xs font-medium rounded-lg transition-colors max-w-[220px]"
					:class="rightPanelView === 'list'
						? 'text-gray-900 dark:text-white bg-gray-100 dark:bg-gray-800'
						: 'text-ink-muted hover:text-ink-2'"
					data-testid="list-panel-tab"
				>
					<Icon name="heroicons:list-bullet" class="w-3.5 h-3.5 shrink-0" />
					<bdi class="truncate">{{ panelList.name || panelList.list?.name }}</bdi>
					<span v-if="listPaneWriting" class="w-1.5 h-1.5 rounded-full bg-blue-500 animate-pulse shrink-0" />
					<Icon
						name="heroicons:x-mark"
						class="w-3 h-3 shrink-0 hover:text-gray-700 dark:hover:text-gray-200"
						:aria-label="$t('tools.submitList.closePane')"
						data-testid="list-panel-close"
						@click.stop="closeListPanel"
					/>
				</button>
				<!-- Only while a file is open. Carries its own dismiss so there is
				     an obvious way back to the dashboard. -->
				<button
					v-if="panelFile"
					@click="rightPanelView = 'file'"
					class="flex items-center gap-1.5 ps-3 pe-2 py-1.5 text-xs font-medium rounded-lg transition-colors max-w-[220px]"
					:class="rightPanelView === 'file'
						? 'text-gray-900 dark:text-white bg-gray-100 dark:bg-gray-800'
						: 'text-ink-muted hover:text-ink-2'"
				>
					<Icon :name="panelFile.kind === 'image' ? 'heroicons:photo' : panelFile.kind === 'model' ? 'heroicons:cube' : 'heroicons:document-text'" class="w-3.5 h-3.5 shrink-0" />
					<span class="truncate">{{ panelFile.name || $t('filePreview.document') }}</span>
					<Icon
						name="heroicons:x-mark"
						class="w-3 h-3 shrink-0 hover:text-gray-700 dark:hover:text-gray-200"
						:aria-label="$t('filePreview.closeFilePanel')"
						@click.stop="closeFilePanel"
					/>
				</button>
			</div>
			<button
				@click="toggleSplitScreen"
				class="p-1 rounded hover:bg-gray-100 dark:hover:bg-gray-700 text-ink-muted hover:text-ink-2 transition-colors"
			>
				<Icon name="heroicons:x-mark" class="w-4 h-4" />
			</button>
		</template>
		<template #right>
			<!-- Summary View -->
			<div v-if="rightPanelView === 'summary'" class="h-full flex flex-col">
				<div class="flex-1 overflow-y-auto">
					<ChatSummary
							:reportId="report_id"
						:scheduledPrompts="scheduledPrompts"
						:broadcasts="summaryBroadcasts"
						@openBroadcast="openBroadcastPanelView"
						:artifactList="reportArtifacts"
						:queryList="queryList"
						:queryExecutions="summaryQueries"
						:listSubmissions="summaryLists"
						:subAgents="summarySubAgents"
						:trainingInstructions="summaryInstructions"
						:pendingTrainingBuild="pendingTrainingBuild"
						:pendingTrainingBuildDiff="pendingTrainingBuildDiff"
						@approveTrainingBuild="onApproveTrainingBuild"
						@discardTrainingBuild="onDiscardTrainingBuild"
						@discardTrainingInstruction="onDiscardTrainingInstruction"
						:showClose="true"
						:can-expand="!isMobile"
						@close="toggleSplitScreen"
						@editScheduledPrompt="editScheduledPrompt"
						@openArtifact="handleOpenArtifact"
						@openDataPanel="openDataPanel"
						@scrollToMessage="scrollToMessage"
					/>
				</div>
			</div>

			<!-- Agent View -->
			<div v-else-if="rightPanelView === 'agent'" class="h-full flex flex-col">
				<div class="flex-1 overflow-y-auto">
					<ReportAgentPanel ref="agentPanelRef" :agents="currentAgents" :showClose="true" @close="toggleSplitScreen" @starter-click="handleExampleClick" @connected="handleAgentConnected" />
				</div>
			</div>

			<!-- A fork's dashboard waits until its queries have run as the forker -->
			<div v-else-if="rightPanelView === 'artifact' && reportLoaded && report?.id && !forkReady" class="p-4">
				<ForkPreparing :nothing-ran="forkNothingRan" />
			</div>
			<!-- Artifact View (handles all states: loading, empty, has artifacts) -->
			<ArtifactFrame
				v-else-if="rightPanelView === 'artifact' && reportLoaded && report?.id"
				:key="artifactFrameKey"
				:report-id="report.id"
				:report="report"
				:artifacts="reportArtifacts"
				:latest-artifact="latestArtifact"
				:requested-artifact-id="requestedArtifactId"
				:requested-dashboard-id="requestedDashboardId"
				:agent-running="hasInProgressCompletion"
				:prefetch="artifactFramePrefetch"
				@close="toggleSplitScreen"
				class="h-full"
			/>

			<!-- A document or image opened from a read_file card. Reuses the
			     same viewer the card renders, at panel size. -->
			<div v-else-if="rightPanelView === 'file' && panelFile" class="h-full min-h-0 p-3 flex flex-col overflow-hidden">
				<FilePreview
					:key="panelFile.fileId"
					:kind="panelFile.kind"
					:file-id="panelFile.fileId"
					:image-file-ids="panelFile.imageFileIds"
					:target-page="panelFile.targetPage"
					:pages-total="panelFile.pagesTotal"
					:name="panelFile.name"
					:expanded="true"
					@open="(fid: string) => openImagePreview({ id: fid, filename: panelFile?.name || '' })"
				/>
			</div>

			<div v-else-if="rightPanelView === 'broadcast' && panelBroadcastId && report?.id" class="h-full min-h-0 flex flex-col">
				<ReportBroadcastPanel :report-id="report.id" :broadcast-id="panelBroadcastId" @close="closeBroadcastPanel" />
			</div>
			<div v-else-if="rightPanelView === 'subAgent' && panelSubAgentId" class="h-full min-h-0 flex flex-col">
				<SubAgentRunPanel
					:key="panelSubAgentId"
					:report-id="report_id"
					:sub-agent-id="panelSubAgentId"
					:can-view-trace="canViewTrace"
					@close="closeSubAgentRunPanel"
					@open-trace="openTraceModal"
				/>
			</div>
			<!-- A list opened from a submit_<list> card. The same grid as the
			     agent's Lists page, embedded; rows the agent writes while it is
			     open are merged in and flashed (see the watcher on listPaneSubmits). -->
			<div v-else-if="rightPanelView === 'list' && panelList" class="h-full min-h-0 flex flex-col" data-testid="list-panel">
				<div v-if="!panelList.list" class="flex-1 flex items-center justify-center text-xs text-ink-muted"><Spinner class="w-3.5 h-3.5" /></div>
				<template v-else>
					<ListRowsView
						ref="listPaneRef"
						:key="panelList.listId"
						:ds-id="panelList.dsId"
						:list="panelList.list"
						:embedded="true"
						:writing="listPaneWriting"
						:full-href="`/agents/${panelList.dsId}/lists/${panelList.listId}`"
						class="flex-1 min-h-0"
						@deleted="closeListPanel"
					/>
				</template>
			</div>

			<!-- A query result opened from a tool card. Reuses the same preview
			     the card renders, in its side-panel mode: full width, full
			     height, and every edit/download/dashboard control. -->
			<div v-else-if="rightPanelView === 'data' && panelData" class="h-full overflow-auto p-3">
				<ToolWidgetPreview
					:key="panelData.key"
					:tool-execution="panelData.toolExecution"
					:expanded="true"
					@toggleSplitScreen="toggleSplitScreen"
					@editQuery="handleEditQuery"
				/>
			</div>
		</template>
	</SplitScreenLayout>

	<!-- Trace Modal -->
	<RewindConfirmModal v-model="showRewindConfirm" :count="rewindCount" :memories-count="rewindMemoriesCount" :busy="rewinding" @confirm="confirmRewind" />
	<TraceModal
		v-model="showTraceModal"
		:report-id="report_id"
		:completion-id="selectedCompletionForTrace || ''"
		@openInstruction="openInstructionById"
	/>

	<!-- Query Code Editor Modal -->
	<QueryCodeEditorModal
		:visible="showQueryEditor"
		:query-id="queryEditorProps.queryId"
		:step-id="queryEditorProps.stepId"
		:initial-code="queryEditorProps.initialCode"
		:title="queryEditorProps.title"
		@close="closeQueryEditor"
		@stepCreated="onStepCreated"
	/>

	<!-- Image Preview Modal -->
	<ImagePreviewModal ref="imagePreviewModalRef" />

	<!-- Preview of the cited result under the pointer or keyboard focus -->
	<CitationPreview
		:source="citationChips.active.value?.source || null"
		:anchor="citationChips.active.value?.anchor || null"
		:number="citationChips.active.value?.number"
		:page="citationChips.active.value?.page ?? null"
		:translate="t"
		:can-open="canOpenHere(citationChips.active.value?.source)"
		can-view-files
		can-act
		@hold="citationChips.hold($event)"
		@enter="citationChips.keep()"
		@leave="citationChips.hideSoon()"
		@open="openActiveCitation"
	/>
</template>

<script setup lang="ts">
import { copyText } from '~/utils/clipboard'
import { ruleText, valueText } from '~/utils/watches'
import RunToolGroupRow from '~/components/RunToolGroupRow.vue'
import RunLiveIndicator from '~/components/RunLiveIndicator.vue'
import { useModelLabels } from '~/composables/useModelLabels'
import ResponseLanguageScope from "~/components/report/ResponseLanguageScope.vue"
import { ref, shallowRef, nextTick, onMounted, onUnmounted, onBeforeUnmount, provide, watch, computed } from 'vue'
import { computeBlockGroups } from '~/composables/useBlockGrouping'
import { placeSteers, isSteerApplied, groupSteersByParent } from '~/composables/useSteerPlacement'
import { describeDataOutput, isDataResultCall, isPendingWait, type RunActivity } from '~/composables/useRunActivity'
import { createRunActivityMemo, useRunFold } from '~/composables/useRunFold'
import { isRunWorking } from '~/composables/runWorkingDot'
import { citeText, requestedFilePreviews, isViewableFileKind, createBlockSourceMemo, isFileReadCall, mergeFileSources, stripCitations, FIGURE_TAGS, type CitationSource } from '~/composables/useCitations'
import { FIGURE_CONTEXT } from '~/composables/figureModel'
import { useCitationChips } from '~/composables/useCitationChips'
import type { SourceItem } from '~/components/RunSourcesRow.vue'
import { CHAT_VIZ_TEXT_PX } from '~/utils/chatVizText'
import { useChatDisplay } from '~/composables/useChatDisplay'
import PromptBoxV2 from '~/components/prompt/PromptBoxV2.vue'
import { getToolComponent } from '~/utils/toolComponentRegistry'
import { adoptBuiltinToolName } from '~/utils/toolConfirmation'
import ToolJobStrip from '~/components/tools/ToolJobStrip.vue'
import InstructionSuggestions from '@/components/InstructionSuggestions.vue'
import SubAgentWaveStrip from '~/components/report/SubAgentWaveStrip.vue'
import SubAgentRunPanel from '~/components/report/SubAgentRunPanel.vue'
import ReportBroadcastPanel from '~/components/report/ReportBroadcastPanel.vue'
import { announceBroadcastChanged, BROADCAST_TOOLS } from '~/composables/useBroadcasts'
import BroadcastAttachment from '~/components/broadcast/BroadcastAttachment.vue'
import InstructionModalComponent from '~/components/InstructionModalComponent.vue'
import DataSourceIcon from '~/components/DataSourceIcon.vue'
import ToolWidgetPreview from '~/components/tools/ToolWidgetPreview.vue'
import ListRowsView from '~/components/lists/ListRowsView.vue'
import SplitScreenLayout from '~/components/report/SplitScreenLayout.vue'
import ReportPanelTabs from '~/components/report/ReportPanelTabs.vue'
import ReportHeader from '~/components/report/ReportHeader.vue'
import ReportAgentPanel from '~/components/report/ReportAgentPanel.vue'
import ReportEmptyState from '~/components/report/ReportEmptyState.vue'
import ChatSummary from '~/components/report/ChatSummary.vue'
import TurnNavigator, { type NavTurn } from '~/components/report/TurnNavigator.vue'
import ForkBanner from '~/components/ForkBanner.vue'
import ContinuedFromCard from '~/components/dashboard/conversation/ContinuedFromCard.vue'
import ForkedQueriesPanel from '~/components/ForkedQueriesPanel.vue'
import ArtifactFrame from '~/components/dashboard/ArtifactFrame.vue'
import { artifactPageLibs } from '~/utils/artifactIframe'
import { takeComposerPrefill } from '~/utils/composerPrefill'
import { ensureArtifactLibs } from '~/utils/artifactLibs'
import ForkPreparing from '~/components/ForkPreparing.vue'
import CompletionItemFeedback from '~/components/CompletionItemFeedback.vue'
import FollowUpSuggestions from '~/components/report/FollowUpSuggestions.vue'
import RevealTransition from '~/components/report/RevealTransition.vue'
import RewindConfirmModal from '~/components/report/RewindConfirmModal.vue'
import TraceModal from '~/components/console/TraceModal.vue'
import QueryCodeEditorModal from '~/components/tools/QueryCodeEditorModal.vue'
import ImagePreviewModal from '~/components/ImagePreviewModal.vue'
import Spinner from '~/components/Spinner.vue'
import InstructionText from '~/components/instructions/InstructionText.vue'
import PolishRequestCard from '~/components/report/PolishRequestCard.vue'
import FixErrorRequestCard from '~/components/report/FixErrorRequestCard.vue'
import CollapsiblePrompt from '~/components/report/CollapsiblePrompt.vue'
import { parsePolishPrompt } from '~/utils/polishPrompt'
import { evalOutcome, evalRunEventOutcome, evalRunFinishedLabel } from '~/utils/evalResults'
import { parseFixErrorPrompt } from '~/utils/fixErrorPrompt'
import ClarifyAnswerCard from '~/components/report/ClarifyAnswerCard.vue'
import { parseClarifyPrompt } from '~/utils/clarifyPrompt'
import { isToolRunning } from '~/utils/toolOutcome'
import { adoptPendingTools, keepPendingApproval, keepPendingApprovals } from '~/utils/pendingApproval'
import { useCanViewReportTrace } from '~/composables/usePermissions'
import { promptMentionsToRefs } from '~/utils/mentions'
import { createStreamDeliveryTracker, isBufferedDelivery } from '~/utils/streamDelivery'

// An @agent chip in an already-sent prompt names a LIVE agent, so it should draw
// the icon that agent has now — not the one snapshotted into the prompt's
// mentions when the message was sent. Same agent, same icon, on one screen.
const agentIconTokens = computed<Record<string, string | null | undefined>>(() => {
	const out: Record<string, string | null | undefined> = {}
	for (const a of (currentAgents.value || []) as any[]) out[a.id] = a.icon_token
	return out
})
import { MarkdownRender } from 'markstream-vue'
import { dominantTextDir, type TextDir } from '~/utils/textDirection'
import 'markstream-vue/index.css'

// Charts and grids in this conversation follow the chat text size
// (utils/chatVizText.ts); the dashboard panel resets it for its own widgets.
provide(CHAT_VIZ_TEXT_PX, useChatDisplay().textSizePx)

// Render load_mode via the shared label map — the UI calls 'intelligent' mode "Smart".
const { getLoadModeLabel } = useInstructionHelpers()

// Types
type ChatRole = 'user' | 'system'
type ChatStatus = 'in_progress' | 'success' | 'error' | 'stopped' | 'queued'

interface ToolCall {
	id: string
	tool_name: string
	tool_action?: string
	status: string
	result_summary?: string
	result_json?: any
	arguments_json?: any
	duration_ms?: number
	created_widget_id?: string
	created_step_id?: string
    created_widget?: any
    created_step?: any
    created_visualizations?: any[]
}

interface CompletionBlock {
	id: string
	seq?: number
	block_index: number
	phase?: string | null
	status: string
	content?: string
	reasoning?: string
	title?: string
	icon?: string
	started_at?: string
	completed_at?: string
	plan_decision?: {
		reasoning?: string
		assistant?: string
		final_answer?: string
		analysis_complete?: boolean
		plan_type?: string
	}
	tool_execution?: ToolCall
}

interface ChatMessage {
	id: string
	role: ChatRole
	status?: ChatStatus
	// LLM model id used for this completion (e.g. "claude-sonnet-4-6"); drives the avatar brand overlay
	model?: string | null
	prompt?: { content?: string; mentions?: Array<{ name: string; items: any[] }>; response_locale?: string; reasoning_effort?: string; mode?: string; model_id?: string | null; file_ids?: string[] }
	completion_blocks?: CompletionBlock[]
	tool_calls?: ToolCall[]
	created_at?: string
	// Backend system completion id used for sigkill
	system_completion_id?: string
	// Wall-clock time of the run behind this completion, stamped server-side when
	// the agent execution finishes. Absent on the live SSE path (completion.finished
	// is emitted before the execution is finalized) — see clientRunMs.
	total_duration_ms?: number | null
	sigkill?: string | null
	feedback_score?: number
	// Transient streaming error message (set from SSE completion.error)
	error_message?: string
	// Loop-level rescue notices (set from SSE planner.retry with reason
	// loop_error): the run hit an internal error and is retrying from its
	// latest context instead of failing. Rendered as inline amber notices.
	retry_notices?: Array<{ attempt: number; max_attempts?: number; message?: string }>
	// Optional structured error
	error?: any
	// Files attached to this completion (images, etc.)
	files?: { id: string; filename: string; content_type: string }[]
	// Instruction suggestions generated during this completion
	instruction_suggestions?: Array<{ text: string; category: string }>
	// Loading state for feedback-triggered suggestions
	instruction_suggestions_loading?: boolean
	// Scheduled prompt tag
	scheduled_prompt_id?: string | null
	// Marker rows: 'context_compaction' renders as a divider;
	// 'steering' when this user message was injected into a running completion
	message_type?: string | null
	// Raw completion content (fork summary / compaction divider text)
	completion?: any
	// For steering messages: the system completion they were injected into
	parent_id?: string | null
	// Stable v-for key carried over from an optimistic placeholder (user-<ts> /
	// system-<ts>) so the canonical reload doesn't remount the whole turn.
	_animateEntry?: boolean
	_render_key?: string
	// true once the agent acked pickup (completion.steering.applied SSE)
	steering_applied?: boolean
	// Persisted pickup point: the first loop step that acted on the steer.
	// The bubble renders above that step (useSteerPlacement.ts).
	steering_applied_at?: string | null
	steering_loop_index?: number | null
}

const { t, locale: i18nLocale } = useI18n({ useScope: 'global' })
const toast = useToast()
const { getErrorMessage } = useErrorMessage()
const RTL_LOCALES = new Set(['he', 'ar', 'fa', 'ur'])
const isRtl = computed(() => RTL_LOCALES.has(i18nLocale.value))
const route = useRoute()
const router = useRouter()
const report_id = (route.params.id as string) || ''

// The dashboard version open in the editor (ArtifactFrame announces it): sent
// with each message, so the next edit builds on it (collab01).
const openVersion = ref<{ version_id: string; version: number; newest_id: string; newest_version: number; viewing_version?: number | null } | null>(null)
function onOpenVersion(e: Event) {
	const d = (e as CustomEvent).detail || {}
	if (d.report_id !== report_id) return
	openVersion.value = d.version_id ? d : null
}
function editViewingHere() {
	window.dispatchEvent(new CustomEvent('artifact:edit-here', { detail: { report_id } }))
}
function openNewestVersion() {
	if (!openVersion.value) return
	window.dispatchEvent(new CustomEvent('artifact:select', { detail: { artifact_id: openVersion.value.newest_id } }))
}
onMounted(() => window.addEventListener('artifact:open-version', onOpenVersion))
onBeforeUnmount(() => window.removeEventListener('artifact:open-version', onOpenVersion))

// Excel add-in mode detection (for compact UI)
const { isExcel, excelSelection } = useExcel()

// Home and the picker seed these labels before navigation. Refresh the
// catalog on direct report loads without delaying the first prompt.
const { rememberModels, modelLabel: responseModelName, hasModelLabel } = useModelLabels()
const modelCatalogReady = ref(false)
onMounted(async () => {
    try {
        // kind=all so a decision model (Auto router upfront pick) has a label too.
        const { data } = await useMyFetch('/llm/models', { query: { is_enabled: true, kind: 'all' } })
        if (Array.isArray(data.value)) rememberModels(data.value)
    } finally {
        modelCatalogReady.value = true
    }
})
// The assistant header's model name isn't known yet: a live run before the
// backend stamps its model (Auto/router picks it server-side), or a model id
// whose display name is still loading. Show a placeholder rather than a
// "BOW" label that flips to the real name a moment later.
function responseModelPending(m: ChatMessage): boolean {
    if (!m.model) return m.status === 'in_progress'
    return !hasModelLabel(m.model) && !modelCatalogReady.value
}

// Permissions
// Agent trace ("debugger") on an assistant message. `view_console` never
// existed in the permission registry, so this was silently false for everyone
// but a full org admin — including the agent's own owner, whom the backend
// (ConsoleScope) does authorize. Gate on the real rule instead: org-wide
// console, or `manage` on every agent this report draws on.
// The server decides when it can (GET /reports/{id} → viewer_can_view_trace):
// a folder conversation usually pins no agent, so the client-side rule hid
// the button from its author and from managers the trace endpoint admits.
const canViewTrace = computed(() => typeof report.value?.viewer_can_view_trace === 'boolean'
	? report.value.viewer_can_view_trace
	: useCanViewReportTrace(report.value?.data_sources))

// Org settings (follow-up suggestions toggle)
const { isFollowUpsEnabled, settings: responseOrgSettings } = useOrgSettings()
const assistantLogoFailed = ref(false)
const companyLogoUrl = computed(() => responseOrgSettings.value?.config?.general?.icon_url || null)
const assistantLogoUrl = computed(() => !assistantLogoFailed.value && companyLogoUrl.value
    ? companyLogoUrl.value : '/assets/logo-128.png')
watch(companyLogoUrl, () => { assistantLogoFailed.value = false })

const messages = ref<ChatMessage[]>([])

// Follow-up chips render only under the latest message, to match the chat flow.
const lastMessageId = computed(() => messages.value.length ? messages.value[messages.value.length - 1].id : null)
const promptBoxRef = ref<InstanceType<typeof PromptBoxV2> | null>(null)

// List of queries for the summary pills — derived from created_steps in completions
const queryList = computed(() => {
	const list: { id: string; label: string; rowCount?: number; messageId: string; stepId: string }[] = []
	const seen = new Set<string>()
	for (const m of messages.value) {
		if (!m.completion_blocks) continue
		for (const b of m.completion_blocks) {
			const step = b.tool_execution?.created_step as any
			if (step && b.tool_execution?.status === 'success') {
				const stepId = step.id || step.query_id || ''
				if (stepId && seen.has(stepId)) continue
				if (stepId) seen.add(stepId)
				list.push({
					id: stepId,
					label: step.title || 'Query',
					rowCount: step.data?.info?.total_rows ?? undefined,
					messageId: m.id,
					stepId
				})
			}
		}
	}
	return list
})

const showContextIndicator = computed(() => {
	const completedSystem = messages.value.some(
		(m) => m.role === 'system' && ['success', 'error', 'stopped'].includes(m.status || '')
	)
	return completedSystem
})
// Pagination state
const pageLimit = 10
const hasMore = ref<boolean>(true)
const isLoadingMore = ref<boolean>(false)
const cursorBefore = ref<string | null>(null)
let initialLoadRetries = 0
const isStreaming = ref<boolean>(false)
// Tracks whether the main completion (analysis) is still running.
// Flips to false on completion.finished/error, even though isStreaming stays true
// for the knowledge harness tail. Used to unblock the prompt box early.
const isCompletionInProgress = ref<boolean>(false)
// True whenever any system message is in_progress — including runs resumed
// after a refresh (watch stream/polling), which never set
// isCompletionInProgress. Drives the prompt box stop button so an in-flight
// run can always be stopped, not just one started in this page session.
const hasInProgressCompletion = computed(() =>
	messages.value.some(m => m.role === 'system' && m.status === 'in_progress')
)
// Keep the per-user "last viewed" watermark fresh while this page is open so
// the unread badge (sidebar/list surfaces) never flags a conversation the
// user is actively reading. Debounced; also fires when a run finishes.
const { markViewed, setActiveReport } = useReportActivity()
let _viewedTimer: any = null
const touchViewed = () => {
	if (!report_id) return
	if (_viewedTimer) clearTimeout(_viewedTimer)
	_viewedTimer = setTimeout(() => { markViewed(String(report_id)) }, 1500)
}
watch(hasInProgressCompletion, (now, was) => { if (was && !now) touchViewed() })
// The answer is done: stop holding the turn. Keyed on the run's own status,
// not isStreaming: a run can arrive over the watch/poll paths (isStreaming
// stays false), and sending aborts the previous run's still-open stream tail.
watch(hasInProgressCompletion, (now, was) => { if (was && !now) endPinHold() })
// True once the in-progress completion has produced any visible output
// (reasoning/content/tool call). Drives the prompt box indicator's label
// switch from "Thinking" (waiting for the first token) to "Working".
const inProgressHasFirstToken = computed(() =>
	messages.value.some(m =>
		m.role === 'system' && m.status === 'in_progress' &&
		(m.completion_blocks || []).some((b: any) =>
			b.plan_decision?.reasoning || b.reasoning || b.content ||
			b.plan_decision?.assistant || b.plan_decision?.final_answer || b.tool_execution
		)
	)
)
// True while the in-progress run is paused on a tool confirmation card the
// user hasn't answered yet. Switches the prompt box indicator from "Working"
// to "Waiting for your confirmation"; flips back as soon as they respond.
const { isConfirmationAnswered } = useToolConfirmations()
// Same conditions the approval card renders on (a confirmation id, on a block
// the timeline shows): the indicator must never ask for a confirmation the
// user has no card to give. The backend's keepalive alone sets the stage
// without a confirmation, and harness blocks render no card.
function isAwaitingUser(b: any): boolean {
	const te = b?.tool_execution
	const cid = te?.confirmation?.confirmation_id
	return !!te && !!cid && !['success', 'error', 'stopped'].includes(te.status) &&
		['awaiting_confirmation', 'awaiting_approval'].includes(te.progress_stage) &&
		!isConfirmationAnswered(cid)
}
// Work that outlives its tool call and carries its own Stop: an eval run still
// going (attached to this turn or detached in the background), a tool step
// moved to the background (ToolJobStrip), a sub-agent
// still investigating, and a wait still armed (its card holds the countdown
// and Cancel). The run fold never hides these cards.
const LIVE_SUB_AGENT_STATUSES = new Set(['running', 'pending', 'waiting'])
const TERMINAL_EVAL_STATUSES = new Set(['success', 'error', 'stopped'])
function hasRunningStopControl(b: any): boolean {
	const te = b?.tool_execution
	if (!te) return false
	// A step moved to the background: its card holds the chip and Stop.
	if (te.status === 'background') return true
	if (te.tool_name === 'delegate') {
		const id = te.result_json?.sub_agent_id
		return !!id && LIVE_SUB_AGENT_STATUSES.has(String(subAgentById.value[id]?.status || ''))
	}
	if (te.tool_name === 'wait') return isPendingWait(te)
	if (te.tool_name === 'run_eval') {
		if (te.status === 'running') return true
		const rj = te.result_json || {}
		return !!(rj.detached && rj.run_id) && !TERMINAL_EVAL_STATUSES.has(String(rj.status || 'in_progress'))
	}
	return false
}
const LIVE_WAVE_STATUSES = new Set(['collecting', 'running', 'firing'])
const isWaveLive = (w: any): boolean => LIVE_WAVE_STATUSES.has(String(w?.status || ''))
const inProgressAwaitingInput = computed(() =>
	messages.value.some(m =>
		m.role === 'system' && m.status === 'in_progress' &&
		visibleBlocks(m).some(isAwaitingUser)
	)
)
// Server-side start of the in-progress run (naive-UTC). Lets the prompt box
// thinking timer resume from the true elapsed time after a page refresh
// instead of restarting at 0s.
const inProgressStartedAt = computed(() => {
	const m = messages.value.find(m => m.role === 'system' && m.status === 'in_progress')
	return m?.created_at || null
})
// Prompts waiting in the queue — rendered as chips in the prompt box, not as
// chat bubbles (visibleMessages filters them from the timeline).
const queuedPrompts = computed(() =>
	messages.value.filter(m => m.role === 'user' && m.status === 'queued')
)
// Blocks the timeline renders for a system message (harness blocks are grouped separately)
function visibleBlocks(m: ChatMessage): any[] {
	return (m.completion_blocks || []).filter((b: any) => b.phase !== 'knowledge_harness')
}

// Steering messages targeted at a given system completion
// (grouped once per change, not rescanned per system message)
const steersByParent = computed(() => groupSteersByParent(messages.value))
function steeringForSystem(m: ChatMessage): ChatMessage[] {
	return steersByParent.value.get(String(m.system_completion_id || m.id)) || []
}

// One slot per steer, per turn: above the step that picked it up, or by send
// time while still pending (policy in useSteerPlacement.ts).
const steerPlacements = computed(() => {
	const out = new Map<string, ReturnType<typeof placeSteers<ChatMessage>>>()
	for (const m of messages.value) {
		if (m.role !== 'system') continue
		const steers = steeringForSystem(m)
		if (steers.length) out.set(String(m.id), placeSteers(steers, visibleBlocks(m)))
	}
	return out
})

function steersBeforeBlock(m: ChatMessage, blockIndex: number): ChatMessage[] {
	return steerPlacements.value.get(String(m.id))?.before.get(blockIndex) || []
}

function steersAfterLastBlock(m: ChatMessage): ChatMessage[] {
	return steerPlacements.value.get(String(m.id))?.tail || []
}

// ---------------------------------------------------------------------------
// Grouping of consecutive low-signal tool blocks (policy in useBlockGrouping)
// ---------------------------------------------------------------------------
const expandedGroups = ref<Set<string>>(new Set())

function toggleGroup(groupId: string) {
	const next = new Set(expandedGroups.value)
	next.has(groupId) ? next.delete(groupId) : next.add(groupId)
	expandedGroups.value = next
}

function isGroupExpanded(groupId: string): boolean {
	return expandedGroups.value.has(groupId)
}

// Per-system-message grouping, recomputed as blocks stream in. A steering
// bubble interleaved before a block forces a group boundary so the bubble
// never visually lands inside a folded run.
const blockGroupings = computed(() => {
	const out = new Map<string, ReturnType<typeof computeBlockGroups>>()
	for (const m of messages.value) {
		if (m.role !== 'system' || !(m.completion_blocks || []).length) continue
		// A run folded around its final message groups its tool calls into
		// steps instead (runActivities) — one grammar per run, never both.
		if (runActivities.value.has(String(m.id))) continue
		const blocks = visibleBlocks(m)
		const indexOf = new Map(blocks.map((b: any, i: number) => [b, i]))
		out.set(String(m.id), computeBlockGroups(blocks, {
			executionStatus: m.status,
			breakBefore: (b: any) => steersBeforeBlock(m, indexOf.get(b) ?? -1).length > 0,
		}))
	}
	return out
})

// ---------------------------------------------------------------------------
// Run fold: once a run's final message has arrived, everything before it
// collapses into one "Worked for 10s · View steps" row above the conclusion
// (policy in useRunActivity). Nothing is persisted: a reopened report starts
// collapsed, which is the state a reader wants for a finished run.
// ---------------------------------------------------------------------------
// Memoized per message (useRunFold): a streamed token that only lengthens an
// answer reuses the fold instead of recomputing every run in the report.
const runActivityFor = createRunActivityMemo()
const runActivities = computed(() => {
	const out = new Map<string, RunActivity>()
	for (const m of messages.value) {
		if (m.role !== 'system' || !(m.completion_blocks || []).length) continue
		const blocks = visibleBlocks(m)
		// Steering boundaries, by block index (no indexOf per block).
		const steerBreaks = new Set<string>()
		blocks.forEach((b: any, i: number) => { if (steersBeforeBlock(m, i).length) steerBreaks.add(String(b.id)) })
		const superseded = blocks.filter((b: any) => isEditRunFolded(m, b)).map((b: any) => String(b.id))
		const activity = runActivityFor(String(m.id), blocks, {
			runStatus: m.status,
			breakBefore: (b: any) => steerBreaks.has(String(b.id)),
			isSuperseded: (b: any) => superseded.includes(String(b.id)),
			keepOpen: isAwaitingUser,
			keepVisible: hasRunningStopControl,
			extraKey: `${[...steerBreaks].join(',')}|${superseded.join(',')}|${blocks.filter(isAwaitingUser).map((b: any) => b.id).join(',')}|${blocks.filter(hasRunningStopControl).map((b: any) => b.id).join(',')}`,
		})
		if (activity) out.set(String(m.id), activity)
	}
	return out
})
const {
	toolGroupHeaderFor,
	toolGroupExecutions,
	isGroupedTool,
	isToolGroupExpanded,
	toggleToolGroup,
	runFold,
	isRunExpanded,
	toggleRun,
	isRunAnswerBlock,
	isRunBlockShown,
	isRunActivityBlock,
	isRunReasoningShown,
	isRunToolShown,
	runDeliverables,
} = useRunFold<ChatMessage>({
	foldFor: m => runActivities.value.get(String(m.id)),
	blocksFor: m => visibleBlocks(m),
	// Keyed by the server completion id so the open/closed state survives the
	// refetch that swaps the streaming placeholder row for the stored one.
	keyFor: m => runKey(m),
})
// Finished runs retain their server-reported duration.
function runFoldDuration(m: ChatMessage): string {
	if (m.status === 'in_progress') return ''
	let ms: number | null | undefined = (typeof m.total_duration_ms === 'number' && m.total_duration_ms > 0)
		? m.total_duration_ms
		: clientRunMs.value.get(runKey(m))
	if (typeof ms !== 'number' && m.status === 'in_progress') {
		const started = parseServerTimestamp(m.created_at)
		if (started !== null) ms = Date.now() - started
	}
	if (typeof ms !== 'number') ms = runFold(m)?.spanMs
	if (typeof ms !== 'number' || ms < 0) return ''
	return formatRunDuration(Math.max(1000, ms))
}
// ---------------------------------------------------------------------------
// Citations: `{{cite:<id>}}` markers in an answer become numbered chips that
// preview and open the cited result (grammar in useCitations). A source is
// any data result (isDataResultCall) loaded in this conversation, so a follow-up can cite
// an earlier turn's table — and any file the agent read (read_file), cited
// with the page a finding is on and opened in the file panel at that page,
// each file a sandbox run saved (run_in_sandbox), and each browser screenshot.
// ---------------------------------------------------------------------------
// Memoized per block and per message: a streamed token re-runs the rewrite
// for the one message it lands in, and no result is re-described.
const blockSources = createBlockSourceMemo(describeDataOutput)
const citationSources = computed<CitationSource[]>(() => {
	const out: CitationSource[] = []
	for (const m of messages.value) {
		if (m.role !== 'system') continue
		for (const b of visibleBlocks(m)) {
			const te = b.tool_execution
			if (!isDataResultCall(te) && !isFileReadCall(te)) continue
			out.push(...blockSources(b))
		}
	}
	// One source per file, however many times it was read.
	return mergeFileSources(out)
})
const citationPageLabel = (page: number) => t('reportView.citations.page', { page })
const blockText = (b: any): string => b.content || b.plan_decision?.final_answer || b.plan_decision?.assistant || ''
type MessageCitations = { shownFileIds: Set<string>; text: Map<string, string>; cited: CitationSource[] }
const _citationCache = new Map<string, { key: string; value: MessageCitations | null }>()
// Per message: each block's prose with its markers rewritten, and the sources
// cited, numbered in order of first mention across the message.
const messageCitations = computed(() => {
	const out = new Map<string, MessageCitations>()
	const sources = citationSources.value
	const sourcesKey = sources.map(s => s.key).join(',')
	for (const m of messages.value) {
		if (m.role !== 'system') continue
		const blocks = visibleBlocks(m)
		const streamingRun = m.status === 'in_progress'
		const key = `${sourcesKey}|${m.status}|${blocks.map((b: any) => `${b.id}:${isBlockFinalized(b) ? 1 : 0}:${blockText(b)}`).join('\u0000')}`
		const hit = _citationCache.get(String(m.id))
		if (hit && hit.key === key) { if (hit.value) out.set(String(m.id), hit.value); continue }
		const text = new Map<string, string>()
		const cited: CitationSource[] = []
		const shownFileIds = new Set<string>()
		const answerIds = runFold(m)?.answerIds
		for (const b of blocks) {
			const raw = blockText(b)
			if (!raw.includes('{')) continue
			text.set(String(b.id), citeText(raw, sources, cited, {
				streaming: !isBlockFinalized(b) && streamingRun,
				figures: true,
				pageLabel: citationPageLabel,
				shownFileIds: !answerIds || answerIds.includes(String(b.id)) ? shownFileIds : undefined,
			}).markdown)
		}
		const value = text.size ? { text, cited, shownFileIds } : null
		_citationCache.set(String(m.id), { key, value })
		if (value) out.set(String(m.id), value)
	}
	return out
})
// Keep explicitly requested documents visible even when all activity is closed.
function answerFiles(m: ChatMessage) {
	if (m.status !== 'success') return []
	return requestedFilePreviews(visibleBlocks(m), messageCitations.value.get(String(m.id))?.shownFileIds)
}
function answerMarkdown(m: ChatMessage, block: any): string {
	return messageCitations.value.get(String(m.id))?.text.get(String(block.id)) ?? blockText(block)
}
// The sources row under a folded run's answer: what it cites, numbered, then
// the tables and charts this run made without citing them.
function runSources(m: ChatMessage): SourceItem[] {
	const cited = messageCitations.value.get(String(m.id))?.cited || []
	const items: SourceItem[] = cited.map((source, i) => ({ number: i + 1, source }))
	// Uncited results are listed only for a folded run, where they would
	// otherwise sit behind the steps; an unfolded run still shows their cards.
	// A single value is not listed: the answer states it.
	if (!runFold(m)) return items
	const own = new Set(visibleBlocks(m).map((b: any) => String(b.id)))
	for (const source of citationSources.value) {
		// A file the run read but did not cite is activity, not a source.
		if (source.output.kind !== 'number' && source.output.kind !== 'file' && own.has(source.key) && !cited.includes(source)) {
			items.push({ number: null, source })
		}
	}
	return items
}
// A file opens in the file panel, the same one its read_file card opens —
// only a document or a picture has something to open there.
function canOpenSource(source: CitationSource | null | undefined): boolean {
	if (!source?.file) return true
	return isViewableFileKind(source.file.kind) && !!source.file.fileId
}
// On a phone only files have somewhere to open (the full-screen file view);
// data results still have no mobile surface, so they stay pinned previews.
function canOpenHere(source: CitationSource | null | undefined): boolean {
	if (!isMobile.value) return canOpenSource(source)
	return !!source?.file && canOpenSource(source)
}
// Tool cards whose expand button opens a document (ReadFileTool) can expand
// on a phone too; every other card's expand targets the desktop side panel.
const FILE_READ_TOOLS = new Set(['read_file', 'read_email', 'read_chat_thread', 'read_note'])
function canExpandTool(te: any): boolean {
	return !isMobile.value || FILE_READ_TOOLS.has(String(te?.tool_name || ''))
}
function openCitationSource(source: CitationSource, page?: number | null) {
	if (source.file) {
		if (!canOpenSource(source)) return
		openFilePreview({
			fileId: source.file.fileId,
			kind: source.file.kind,
			targetPage: page || source.file.targetPage || 1,
			pagesTotal: source.file.pagesTotal,
			imageFileIds: source.file.imageFileIds,
			name: source.file.name,
		})
		return
	}
	openDataPanel({ toolExecution: source.toolExecution, title: source.output.title, visual: source.output.kind === 'chart' })
}
// A click on a footnote opens it in the side pane; the hover preview it was
// showing would only sit on top of what the reader just asked to see.
function openSourceInPane(source: CitationSource, page?: number | null) {
	citationChips.hide()
	openCitationSource(source, page)
}
function openActiveCitation() {
	const active = citationChips.active.value
	citationChips.hide()
	if (active?.source) openCitationSource(active.source, active.page)
}
// Figures (`{{show:…}}`, ChatFigure.vue) resolve their source here and open
// it in the side panel like a citation does.
provide(FIGURE_CONTEXT, {
	resolve: (key: string) => citationSources.value.find(s => s.key === key) || null,
	open: (source: CitationSource, page?: number | null) => openSourceInPane(source, page),
	canHydrate: true,
	canViewFiles: true,
	reportId: report_id,
	canEdit: true,
})
const citationChips = useCitationChips<ChatMessage>({
	resolve: (m, key) => {
		const source = citationSources.value.find(s => s.key === key)
		if (!source) return null
		const at = (messageCitations.value.get(String(m.id))?.cited || []).indexOf(source)
		return { source, number: at >= 0 ? at + 1 : null }
	},
	open: openCitationSource,
	// A phone layout has no side panel: a tap pins the preview there instead,
	// except for a document or picture, which opens full screen. So does a
	// file with nothing to open (a text or table read).
	canOpen: (source) => canOpenHere(source),
})
// "Create watch" in the preview opens a form over the page: the preview is done.
const { form: watchForm } = useWatches()
watch(watchForm, (v) => { if (v) citationChips.hide() })

function effortLabel(effort: string): string {
    const key = `prompt.effort.levels.${effort}`
    return ['off', 'low', 'medium', 'high', 'max'].includes(effort)
        ? t(key)
        : effort.charAt(0).toUpperCase() + effort.slice(1)
}

// Reasoning immediately after a research group belongs inside its disclosure.
// Its answer and deliverable stay outside, in their original order.
function reasoningActivityGroup(m: ChatMessage, block: any) {
    const blocks = visibleBlocks(m)
    const index = blocks.findIndex(b => b.id === block.id)
    if (index < 1 || steersBeforeBlock(m, index).length) return null
    const grouping = blockGroupings.value.get(String(m.id))
    if (grouping?.groupOf[String(block.id)]) return null
    const group = grouping?.groupOf[String(blocks[index - 1].id)]
    return group && !group.verification ? group : null
}
function reasoningForGroup(m: ChatMessage, block: any) {
    const group = groupHeaderFor(m, block)
    return group ? visibleBlocks(m).filter(b =>
        (b.reasoning || b.plan_decision?.reasoning) && reasoningActivityGroup(m, b)?.id === group.id
    ) : []
}

function groupHeaderFor(m: ChatMessage, block: any) {
	return blockGroupings.value.get(String(m.id))?.headerAt[String(block.id)]
}

// ---------------------------------------------------------------------------
// Edit-run grouping: several edit_instruction calls in one turn against the
// same (instruction, build) are ONE pending suggestion server-side (the build
// keeps a single accumulated version), so rendering a review card per call
// gave N interchangeable Accept-all buttons for one decision, each showing the
// suggestion as of a different moment. Fold every successful member behind the
// LAST one: its card carries the live count ("N edits", growing as calls
// stream in), its review panel — scoped by build_id — shows the run's whole
// accumulated change, and Accept/Reject there resolves exactly that box.
// Separate instructions or separate turns have different keys and keep
// separate boxes. Failed calls carry no build_id and never fold — a rejection
// must stay visible where it happened.
const editRunGroupings = computed(() => {
	const out = new Map<string, { hidden: Set<string>; anchor: Map<string, { count: number; lastNewText?: string; lastVersion?: number }> }>()
	for (const m of messages.value) {
		if (m.role !== 'system' || !(m.completion_blocks || []).length) continue
		const byKey = new Map<string, any[]>()
		for (const b of visibleBlocks(m)) {
			const te = b?.tool_execution
			if (te?.tool_name !== 'edit_instruction') continue
			const rj = te?.result_json || {}
			if (rj.success !== true || !rj.instruction_id || !rj.build_id) continue
			const key = `${rj.instruction_id}|${rj.build_id}`
			if (!byKey.has(key)) byKey.set(key, [])
			byKey.get(key)!.push(b)
		}
		const hidden = new Set<string>()
		const anchor = new Map<string, { count: number; lastNewText?: string; lastVersion?: number }>()
		for (const members of byKey.values()) {
			if (members.length < 2) continue
			// The FIRST member anchors the group. Anchoring on the last looked
			// natural (its result_json is the run's final state) but meant the
			// visible card CHANGED IDENTITY on every streamed call — unmount,
			// fresh mount, panel reload: a flicker per edit. The first card
			// mounts once and stays; the last call's result rides in as props.
			for (const b of members.slice(1)) hidden.add(String(b.id))
			const lastRj = members[members.length - 1]?.tool_execution?.result_json || {}
			anchor.set(String(members[0].id), {
				count: members.length,
				lastNewText: typeof lastRj.new_text === 'string' ? lastRj.new_text : undefined,
				lastVersion: typeof lastRj.version_number === 'number' ? lastRj.version_number : undefined,
			})
		}
		out.set(String(m.id), { hidden, anchor })
	}
	return out
})

function isEditRunFolded(m: ChatMessage, block: any): boolean {
	return !!editRunGroupings.value.get(String(m.id))?.hidden.has(String(block.id))
}

function editRunInfo(m: ChatMessage, block: any) {
	return editRunGroupings.value.get(String(m.id))?.anchor.get(String(block.id))
}

function isBlockFolded(m: ChatMessage, block: any): boolean {
	const g = blockGroupings.value.get(String(m.id))?.groupOf[String(block.id)]
	return !!g && !expandedGroups.value.has(g.id)
}

// Label/ticker rendering lives in BlockGroupTicker.vue (crossfade with a
// minimum display time so fast parallel batches coalesce instead of strobing).

// A user bubble takes the direction of its own words. The bubble used to be
// `dir="auto"` around an inner `dir="auto"` span; the browser skips a child
// that has its own dir, finds no text, and resolves the bubble LTR — so every
// Hebrew question rendered left-aligned in every locale. Mentions don't vote.
function promptDir(text?: string | null): TextDir | 'auto' {
	return dominantTextDir((text || '').replace(/@\S+/g, ' ')) || 'auto'
}

// The direction of the question each reply answers, keyed by the reply's
// message id. ResponseLanguageScope uses it as the message's prior (after the
// saved response language) when it decides the one direction the whole reply
// takes — a Hebrew reply that opens with "**Revenue**" no longer paints LTR.
const replyDirHints = computed(() => {
	const hints = new Map<string, TextDir>()
	let last: TextDir | null = null
	for (const m of messages.value) {
		if (m.role === 'user') {
			const d = dominantTextDir((m.prompt?.content || '').replace(/@\S+/g, ' '))
			if (d) last = d
		} else if (last) {
			hints.set(String(m.id), last)
		}
	}
	return hints
})

const visibleMessages = computed(() => {
	const base = messages.value.filter(m => !(m.role === 'user' && m.status === 'queued'))
	const steering = base.filter(m => m.message_type === 'steering' && m.parent_id)
	if (steering.length === 0) return base
	// Steering bubbles interleave INSIDE their parent completion's block
	// stream (see steersBeforeBlock / steersAfterLastBlock in the template),
	// so drop them from the top-level list when the parent renders blocks.
	// Fallbacks: parent without blocks yet → hoist the bubble directly above
	// it; parent outside the loaded window → keep the row standalone.
	const inline = new Set<string>()
	for (const s of steering) {
		const parent = base.find(m => m.role === 'system' && String(m.system_completion_id || m.id) === String(s.parent_id))
		if (parent && visibleBlocks(parent).length > 0) inline.add(String(s.id))
	}
	const out: ChatMessage[] = []
	const placed = new Set<string>()
	for (const m of base) {
		if (m.message_type === 'steering' && m.parent_id
			&& (inline.has(String(m.id)) || placed.has(String(m.id)))) continue
		if (m.role === 'system') {
			const sysId = String(m.system_completion_id || m.id)
			for (const s of steering) {
				if (!inline.has(String(s.id)) && String(s.parent_id) === sysId && !placed.has(String(s.id))) {
					placed.add(String(s.id))
					out.push(s)
				}
			}
		}
		out.push(m)
	}
	return out
})
// One entry per user prompt for the turn navigator: the prompt text and the
// answer of the completion that follows it (until the next prompt).
const navTurns = computed<NavTurn[]>(() => {
	const out: NavTurn[] = []
	let current: NavTurn | null = null
	for (const m of visibleMessages.value) {
		if (m.role === 'user' && m.message_type !== 'steering' && (m.prompt?.content || '').trim()) {
			current = { id: String(m.id), prompt: m.prompt!.content!, answer: '' }
			out.push(current)
		} else if (m.role === 'system' && current && !current.answer) {
			current.answer = responseText(m)
		}
	}
	return out
})

// Jump from the turn navigator: bring the prompt to the top of the view.
function jumpToTurn(messageId: string, behavior: ScrollBehavior = 'smooth') {
	const container = scrollContainer.value
	if (!container) return
	const el = container.querySelector(`[data-message-id="${CSS.escape(messageId)}"]`) as HTMLElement | null
	if (!el) return
	endPinHold()
	isFollowing.value = false
	const top = el.getBoundingClientRect().top - container.getBoundingClientRect().top + container.scrollTop - 16
	container.scrollTo({ top: Math.max(0, top), behavior })
}

const findMessageEl = (messageId: string) =>
	scrollContainer.value?.querySelector(`[data-message-id="${CSS.escape(messageId)}"]`) as HTMLElement | null

// Load older pages until `messageId` is rendered. The transcript only holds the
// pages scrolled so far; `until` asks for everything down to the message in one
// request, and the loop covers the server's cap. Meant for every "go to
// message X" entry point (⌘K hits today). Resolves true when rendered.
async function ensureMessageRendered(messageId: string): Promise<boolean> {
	const loaded = () => messages.value.some(m => String(m.id) === messageId)
	// Release the sticky-follow / pin hold first so the prepends and the jump
	// aren't fought by the bottom pin (see the isFollowing contract below).
	endPinHold()
	isFollowing.value = false
	for (let guard = 0; !loaded() && hasMore.value && guard < 50; guard++) {
		if (isLoadingMore.value) { await new Promise(r => setTimeout(r, 50)); continue }
		const before = cursorBefore.value
		await loadPreviousCompletions({ until: messageId })
		// A failed fetch leaves the cursor where it was; don't spin on it.
		if (cursorBefore.value === before && !loaded() && loadMoreFailures > 0) return false
	}
	if (!loaded()) return false
	await nextTick()
	return !!findMessageEl(messageId)
}

const highlightedMessageId = ref<string | null>(null)
let highlightTimer: ReturnType<typeof setTimeout> | null = null

// Bring a message (on any page) into view and flash it.
async function jumpToMessage(messageId: string) {
	if (!(await ensureMessageRendered(messageId))) return
	// A long smooth scroll across many turns outlasts the highlight; go there
	// directly when the target is more than ~1.5 screens away.
	const target = findMessageEl(messageId)
	const container = scrollContainer.value
	const far = !!(target && container &&
		Math.abs(target.getBoundingClientRect().top - container.getBoundingClientRect().top) > container.clientHeight * 1.5)
	jumpToTurn(messageId, far ? 'auto' : 'smooth')
	// Prepends above can still settle (images, lazy cards): re-aim once.
	setTimeout(() => {
		const el = findMessageEl(messageId)
		const container = scrollContainer.value
		if (!el || !container) return
		const offset = el.getBoundingClientRect().top - container.getBoundingClientRect().top
		if (Math.abs(offset - 16) > 24) jumpToTurn(messageId, 'auto')
	}, 400)
	if (highlightTimer) clearTimeout(highlightTimer)
	highlightedMessageId.value = null
	await nextTick()
	highlightedMessageId.value = messageId
	// Steering bubbles render inside their parent turn, outside the :class binding.
	const el = findMessageEl(messageId)
	if (el && !el.classList.contains('transcript-message')) {
		el.classList.remove('message-search-hit'); void el.offsetWidth; el.classList.add('message-search-hit')
	}
	highlightTimer = setTimeout(() => {
		highlightedMessageId.value = null
		findMessageEl(messageId)?.classList.remove('message-search-hit')
	}, 2000)
}

// ⌘K "In this report": register while mounted.
const { registerReport, unregisterReport } = useCommandPalette()
onMounted(() => registerReport({
	id: report_id,
	title: () => report.value?.title || '',
	jumpTo: jumpToMessage,
}))
onBeforeUnmount(() => {
	unregisterReport(report_id)
	if (highlightTimer) clearTimeout(highlightTimer)
})

const copiedMessageId = ref<string | null>(null)
let currentController: AbortController | null = null
const scrollContainer = ref<HTMLElement | null>(null)
const transcriptContent = ref<HTMLElement | null>(null)
// === Sticky-bottom follow mode ===
// The timeline follows new content only while the reader is at the bottom.
// `isFollowing` is driven by the reader's scrolling: an upward wheel gesture
// that reaches the conversation releases it immediately (onFollowWheel — not
// one consumed by a nested scroller), and scroll POSITION (onScroll) covers
// every other input: it flips off when the user scrolls away and back on when
// they return, or when they press the "jump to latest" pill. It deliberately does not depend on
// isStreaming — a run resumed after a refresh, started from another tab, a
// schedule or a webhook is streamed through the watch/poll paths with
// isStreaming=false, and those used to scroll unconditionally on every
// background reload (the "it keeps yanking me back down" bug).
//
// Contract: while !isFollowing nothing programmatic touches scrollTop, except
// the two intentional scrolls (initial load, the user sending a message) and
// the pill, which all go through forceScrollToBottom().
const isFollowing = ref<boolean>(true)
// Last observed scrollTop, so onScroll can tell "the reader moved up" from
// "our own pin landed while new content was still pushing the bottom away".
let lastScrollTop = 0
// Scrolling within this gap of the bottom counts as "at the bottom". Roomy
// enough that a reader who nudged up a line is still followed (ChatGPT/Open
// WebUI use ~50px), and far larger than the sub-pixel jitter fractional DPI
// scaling and classic scrollbars produce.
const FOLLOW_ZONE_PX = 48
// Treat the view as "already at the bottom" within this gap. It must be larger
// than the sub-pixel/scrollbar height jitter that fractional display scaling
// (e.g. Windows at 125%) and classic scrollbars produce, so a 1–2px wobble in a
// child's height can't make the auto-scroll re-pin and bounce the viewport.
const AT_BOTTOM_EPS = 4
// One frame owns all stream and layout follow requests.
let scrollRAF: number | null = null
let forceNextScroll = false
let transcriptResizeObserver: ResizeObserver | null = null
// The pill is shown whenever the reader has scrolled away from the bottom
// (ChatGPT behaviour); it is the only way, besides scrolling back down, to
// re-engage following.
// === Sent turn pinned to the top ===
// Sending scrolls the new prompt to the top of the view (eased) and the answer
// streams in below it without the view chasing the bottom, so a long answer is
// read from its start. A min-height on the transcript supplies the room the
// prompt needs to reach the top before the answer exists. It is a min-height
// (not a spacer element) so a transient collapse while the answer's first
// block mounts cannot shorten the page and clamp the scroll position.
// While `pinnedId` is set, background follow-scrolls are suppressed; the
// reader's own wheel/touch, the jump pill or the next send end the hold.
const PIN_TOP_GAP_PX = 48
const PIN_SCROLL_MS = 380
let pinScrolled = false
// Where the held turn sits, allowing room for the preceding footer.
let pinOffsetPx = PIN_TOP_GAP_PX
// Extra floor below the held position. The view grows when the composer's
// "Working" row goes away at the end of a run; without slack that clamps the
// scroll position and nudges the reader up.
const PIN_SLACK_PX = 64
const pinMinHeightPx = ref(0)
const pinnedId = ref<string | null>(null)
// Answer content extends past the bottom of the viewport.
const hasContentBelow = ref(false)
let pinScrollRAF: number | null = null
// Per-frame watch of the held turn's position while the hold is on. Content
// above it can change height without resizing the (floored) transcript, so
// the ResizeObserver alone would miss it.
let pinWatchRAF: number | null = null
const showJumpToLatest = computed(() => isFollowing.value === false && hasContentBelow.value)

// Trace modal state
const showTraceModal = ref(false)
const selectedCompletionForTrace = ref<string | null>(null)

// Report and Dashboard state
const reportLoaded = ref(false)
const reportNotFound = ref(false)
const completionsLoaded = ref(false)
const report = ref<any | null>(null)
// Only once the oldest page is loaded is the first loaded prompt the first one.
const firstUserMessageId = computed(() => hasMore.value ? null : (messages.value.find((m: any) => m.role === 'user')?.id ?? null))
// Row handed over by the draft composer that just created this report
// (PromptBoxV2's createReport). Lets the page render the first prompt right
// away; loadReport still fetches the canonical row and replaces it.
{
	const created = useState<any>('bow.createdReport')
	if (created.value?.id && String(created.value.id) === String(route.params.id)) report.value = created.value
	created.value = null
}
provide('reportSnapshot', report)
// MCP Apps (components/tools/McpAppFrame.vue): an app's ui/message posts into
// this conversation as the user, the same way a follow-up chip does.
provide('mcpAppHost', {
	// False when the message was not sent: a run is busy, or a permission-mode
	// switch could not be saved (the run would read another mode).
	sendMessage(text: string): Promise<boolean> {
		return sendFromOutsideTheBox((text || '').trim())
	},
})
// Active-artifact visualization ids, shared with ToolWidgetPreview so
// "Added to Dashboard" state survives a refresh with the artifact panel
// closed (ArtifactFrame only broadcasts once it mounts).
const activeArtifactVizIds = ref<string[]>([])
provide('artifactVizIds', activeArtifactVizIds)

// ---- Sub-agents (docs/design/sub-agents.md A8/A9) ----
// The DB is the bus (see report_activity_hub): the page polls
// GET /reports/{id}/sub-agents every 3s while a wave is live and provides the
// rows by id so every delegate card reads from one poll. Hydration on load
// and on every completion.finished keeps reloads and the fan-in turn in sync.
const subAgentWaves = ref<any[]>([])
const subAgentById = computed<Record<string, any>>(() => {
	const out: Record<string, any> = {}
	for (const w of subAgentWaves.value) for (const r of (w.sub_agents || [])) out[r.sub_agent_id] = { ...r, wave_status: w.status }
	return out
})
const hasLiveSubAgents = computed(() => subAgentWaves.value.some(isWaveLive))
let subAgentPollTimer: ReturnType<typeof setInterval> | null = null
async function loadSubAgents() {
	if (!report_id) return
	try {
		const { data } = await useMyFetch(`/reports/${report_id}/sub-agents`)
		const res = data.value as any
		if (res && Array.isArray(res.waves)) subAgentWaves.value = res.waves
	} catch { /* keep the last snapshot */ }
	syncSubAgentPolling()
}
function syncSubAgentPolling() {
	if (hasLiveSubAgents.value && !subAgentPollTimer) {
		subAgentPollTimer = setInterval(loadSubAgents, 3000)
	} else if (!hasLiveSubAgents.value && subAgentPollTimer) {
		clearInterval(subAgentPollTimer); subAgentPollTimer = null
		// A wave just ended: the fan-in turn and the summary rows are new.
		loadReportSummary().catch(() => {})
	}
}
provide('subAgents', { byId: subAgentById, refresh: loadSubAgents, open: openSubAgentRunPanel })
const stoppingWaveId = ref<string | null>(null)
function wavesForMessage(m: any): any[] {
	const sysId = m?.system_completion_id || m?.id
	return subAgentWaves.value.filter((w: any) => w.parent_completion_id === sysId)
}
function waveNumber(w: any): number {
	return subAgentWaves.value.findIndex((x: any) => x.id === w.id) + 1
}
async function stopSubAgent(subAgentId: string) {
	try {
		await useMyFetch(`/reports/${report_id}/sub-agents/${subAgentId}/stop`, { method: 'POST' })
	} catch (e) { console.error('Failed to stop sub-agent', e) }
	await loadSubAgents()
}
async function stopWave(waveId: string) {
	stoppingWaveId.value = waveId
	try {
		await useMyFetch(`/reports/${report_id}/sub-agent-waves/${waveId}/stop`, { method: 'POST' })
	} catch (e) { console.error('Failed to stop wave', e) }
	finally { stoppingWaveId.value = null }
	await loadSubAgents()
}
onMounted(() => { loadSubAgents() })
onBeforeUnmount(() => { if (subAgentPollTimer) clearInterval(subAgentPollTimer) })
// Full latest-artifact object from the same single fetch; shared with
// ArtifactFrame as a mount-time seed so it does not refetch the artifact it
// is about to select. Version switches keep their own fetch path.
const latestArtifact = ref<any | null>(null)
// The artifact the user last asked to open. ArtifactFrame reads it as a
// mount-time seed: the pane shares a v-if chain with ChatSummary, so a click in
// the summary unmounts the summary and mounts a FRESH frame, and the
// `artifact:select` window event fires before that frame can subscribe. Holding
// the request in page state instead of a transient event makes it survive the
// remount, so the pane opens what was clicked rather than the newest artifact.
const requestedArtifactId = ref<string | null>(null)
// Edit from a dashboard's draft page names the dashboard (`?dashboard=`): the
// pane opens on its newest version rather than the conversation's newest.
const requestedDashboardId = computed(() => typeof route.query.dashboard === 'string' ? route.query.dashboard : null)
// Keep the shared ids in sync when ArtifactFrame changes selection.
function handleArtifactVizIdsBroadcast(ev: Event) {
	const ids = (ev as CustomEvent).detail?.visualization_ids
	if (Array.isArray(ids)) activeArtifactVizIds.value = ids.map((id: any) => String(id))
}
onMounted(() => window.addEventListener('artifact:viz-ids', handleArtifactVizIdsBroadcast))
onUnmounted(() => window.removeEventListener('artifact:viz-ids', handleArtifactVizIdsBroadcast))
// True once the conversation came back 403 and we are handing off to /r/{id}
// (a viewer who was shared the dashboard, not the transcript).
const redirectingToViewer = ref(false)
// The conversation came back 403 to someone who pressed Edit (`?dashboard=`).
const editRefused = ref(false)

// Read-only mode: project collaborators can open member reports but only the
// owner gets the composer; everyone else sees the fork bar.
const { data: authUser } = useAuth()
const isReportOwner = computed(() => {
	if (!report.value) return true
	const uid = (authUser.value as any)?.id
	return !uid || report.value.user?.id === uid
})
const isForking = ref(false)
const forkThisReport = async () => {
	if (isForking.value) return
	isForking.value = true
	try {
		const resp: any = await useMyFetch(`/reports/${report_id}/fork`, {
			method: 'POST',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({}),
		})
		if (resp?.error?.value) throw resp.error.value
		const forked = resp.data?.value as any
		if (forked?.id) await navigateTo(`/reports/${forked.id}`)
	} catch (e: any) {
		toast.add({ title: t('common.error'), description: getErrorMessage(e, e?.message), color: 'red' })
	} finally {
		isForking.value = false
	}
}
// Browser tab / shortcut name — otherwise it falls back to the report UUID in
// the URL. Falls back to a friendly default while the report loads.
useHead(() => ({ title: report.value?.title || 'Report' }))

// Report summary (queries + instructions independent of message pagination)
const summaryQueries = ref<any[]>([])
const summaryInstructions = ref<any[]>([])
// Agent Lists this conversation wrote to — one item per list.
const summaryLists = ref<any[]>([])
// Sub-agents (delegated background investigations) of this report, for the
// Summary tab (GET /reports/{id}/summary → sub_agents).
const summarySubAgents = ref<any[]>([])
// Fold boundary of rolling context compaction: the transcript divider renders
// right after this completion. State-derived (from the completions payload,
// the context.compacted SSE, and manual compaction responses).
const compactionWatermarkId = ref<string | null>(null)
// Last compaction outcome for the divider label (turns, history tokens
// before → after, fallback flag) and the live "Compacting context…" row the
// agent's synchronous fold shows while it runs.
const compactionInfo = ref<{ turns?: number, before?: number | null, after?: number | null, degraded?: boolean } | null>(null)
const compactingNow = ref(false)
const compactionSummary = ref<string | null>(null)
const compactionSummaryLoading = ref(false)

function applyCompactionResult(result: any) {
	if (!result) return
	if (result.covers_until_completion_id) compactionWatermarkId.value = result.covers_until_completion_id
	compactionInfo.value = {
		// Everything above the line (cumulative) vs. what the last fold did.
		turns: result.covered_turns ?? ((compactionInfo.value?.turns || 0) + (result.compacted_turns || 0)),
		before: result.history_tokens_before ?? result.last_tokens_before ?? null,
		after: result.history_tokens_after ?? result.last_tokens_after ?? null,
		degraded: !!result.degraded,
	}
	compactionSummary.value = null
}

// /clear boundaries (oldest first) from the completions payload and /clear
// responses. `completion_id` is the hard context cutoff; the divider renders
// after `anchor_completion_id`, the newest visible turn at that moment.
const clearBoundaries = ref<Array<{ completion_id: string, anchor_completion_id?: string | null, cleared_at?: string | null }>>([])
const clearAnchorIds = computed(() => new Set(clearBoundaries.value.map(b => String(b.anchor_completion_id || b.completion_id))))
// A watermark sitting exactly on a clear boundary is the clear itself, not a
// compaction: only the "Context cleared" divider renders there.
const clearCutoffIds = computed(() => new Set(clearBoundaries.value.map(b => String(b.completion_id))))

function applyClearResult(result: any) {
	if (!result) return
	if (Array.isArray(result.clear_boundaries)) clearBoundaries.value = result.clear_boundaries
	if (result.covers_until_completion_id) compactionWatermarkId.value = result.covers_until_completion_id
	compactionInfo.value = null
	compactionSummary.value = null
}

function fmtTokensShort(n: number | null | undefined): string {
	if (n == null || !Number.isFinite(Number(n))) return '—'
	const v = Number(n)
	if (v >= 1000) return `${(v / 1000).toFixed(v >= 10000 ? 0 : 1)}k`
	return String(Math.round(v))
}

async function loadCompactionSummary() {
	if (compactionSummary.value !== null || compactionSummaryLoading.value) return
	compactionSummaryLoading.value = true
	try {
		const { data } = await useMyFetch(`/reports/${report_id}/context/summary`, { method: 'GET' })
		compactionSummary.value = ((data.value as any)?.summary_text || '').trim()
	} catch {
		compactionSummary.value = ''
	} finally {
		compactionSummaryLoading.value = false
	}
}

const pendingTrainingBuild = ref<{ id: string; status: string; total_instructions: number } | null>(null)
const pendingTrainingBuildDiff = ref<{ added_lines: number; removed_lines: number } | null>(null)
const isPublishingBuild = ref(false)

async function loadPendingBuildDiff() {
    const build = pendingTrainingBuild.value
    if (!build) { pendingTrainingBuildDiff.value = null; return }
    try {
        const mainRes = await useMyFetch<any>('/builds/main')
        const mainId = mainRes?.data?.value?.id
        if (!mainId || mainId === build.id) {
            pendingTrainingBuildDiff.value = { added_lines: 0, removed_lines: 0 }
            return
        }
        const { data } = await useMyFetch<any>(`/builds/${build.id}/diff/details?compare_to=${mainId}`)
        const items = (data?.value?.items || []) as any[]
        let added = 0, removed = 0
        for (const it of items) {
            const prev = (it.previous_text || '').split('\n')
            const next = (it.text || '').split('\n')
            const prevSet = new Set(prev)
            const nextSet = new Set(next)
            if (it.change_type === 'added') { for (const l of next) if (!prevSet.has(l)) added++ }
            else if (it.change_type === 'removed') { for (const l of prev) if (!nextSet.has(l)) removed++ }
            else {
                for (const l of next) if (!prevSet.has(l)) added++
                for (const l of prev) if (!nextSet.has(l)) removed++
            }
        }
        pendingTrainingBuildDiff.value = { added_lines: added, removed_lines: removed }
    } catch {
        pendingTrainingBuildDiff.value = null
    }
}

async function onApproveTrainingBuild(payload: { buildId: string; instructionIds: string[] } | string) {
    const buildId = typeof payload === 'string' ? payload : payload?.buildId
    const instructionIds = typeof payload === 'string' ? undefined : payload?.instructionIds
    if (!buildId || isPublishingBuild.value) return
    isPublishingBuild.value = true
    try {
        const body: any = {}
        if (instructionIds && instructionIds.length > 0) body.instruction_ids = instructionIds
        const { error } = await useMyFetch(`/builds/${buildId}/publish`, { method: 'POST', body })
        if (error.value) throw error.value
        pendingTrainingBuild.value = null
        pendingTrainingBuildDiff.value = null
        await loadReportSummary()
        agentPanelRef.value?.refreshInstructions?.()
        mobileAgentPanelRef.value?.refreshInstructions?.()
        // Notify any open tracked-changes views / tool cards for these instructions.
        if (typeof window !== 'undefined') {
            for (const id of (instructionIds || [])) {
                window.dispatchEvent(new CustomEvent('instruction:resolved', {
                    detail: { instructionId: id, buildId, action: 'accept' },
                }))
            }
        }
    } catch (e) {
        console.error('Failed to approve training build', e)
    } finally {
        isPublishingBuild.value = false
    }
}

async function onDiscardTrainingBuild(buildId: string) {
    if (!buildId) return
    if (!confirm('Discard all staged instruction changes from this session?')) return
    try {
        const { error } = await useMyFetch(`/builds/${buildId}/reject`, {
            method: 'POST',
            body: { reason: 'discarded from training session pill' },
        })
        if (error.value) throw error.value
        pendingTrainingBuild.value = null
        await loadReportSummary()
        // No specific instructionId — listeners that filter by id will ignore;
        // generic listeners (report page itself) just refresh.
        if (typeof window !== 'undefined') {
            window.dispatchEvent(new CustomEvent('instruction:resolved', {
                detail: { instructionId: null, buildId, action: 'reject' },
            }))
        }
    } catch (e) {
        console.error('Failed to discard training build', e)
    }
}

async function onDiscardTrainingInstruction(payload: { buildId: string; instructionId: string }) {
    const { buildId, instructionId } = payload || ({} as any)
    if (!buildId || !instructionId) return
    try {
        const { error } = await useMyFetch(
            `/builds/${buildId}/contents/${instructionId}`,
            { method: 'DELETE' },
        )
        if (error.value) throw error.value
        await loadReportSummary()
        if (typeof window !== 'undefined') {
            window.dispatchEvent(new CustomEvent('instruction:resolved', {
                detail: { instructionId, buildId, action: 'reject' },
            }))
        }
    } catch (e) {
        console.error('Failed to remove instruction from training build', e)
    }
}

// Listen for resolutions originating elsewhere (modal tracked-changes panel,
// tool cards) so the pill state stays in sync without prop drilling.
function onInstructionResolved(_e: Event) {
    // The summary carries each instruction's review state.
    loadReportSummary().catch(() => {})
}
onMounted(() => {
    if (typeof window !== 'undefined') {
        window.addEventListener('instruction:resolved', onInstructionResolved)
    }
})
onBeforeUnmount(() => {
    if (typeof window !== 'undefined') {
        window.removeEventListener('instruction:resolved', onInstructionResolved)
    }
})

// Scheduled prompts state
const scheduledPrompts = ref<any[]>([])
const editingScheduledPrompt = ref<any>(null)
const showEditScheduledPromptModal = ref(false)
const expandedScheduledIds = ref<Set<string>>(new Set())

function toggleScheduledExpand(messageId: string) {
	if (expandedScheduledIds.value.has(messageId)) {
		expandedScheduledIds.value.delete(messageId)
	} else {
		expandedScheduledIds.value.add(messageId)
	}
}

function isScheduledExpanded(messageId: string): boolean {
	return expandedScheduledIds.value.has(messageId)
}

const showTrainingInstructionModal = ref(false)
const editingTrainingInstruction = ref<any>(null)

// Agent panel refs
const agentPanelRef = ref<InstanceType<typeof ReportAgentPanel> | null>(null)
const mobileAgentPanelRef = ref<InstanceType<typeof ReportAgentPanel> | null>(null)

// Live list of agents (data sources) selected in the prompt box — used to drive ReportAgentPanel
const currentAgents = ref<any[]>([])
watch(() => report.value?.data_sources, (val) => {
    if (val && currentAgents.value.length === 0) currentAgents.value = [...val]
}, { immediate: true })

// An agent was connected from ReportAgentPanel's credentials modal — refetch
// the report so updated per-user auth status flows back and the Connect prompt
// clears. (The OAuth redirect path reloads the page on return and refreshes on
// its own.)
async function handleAgentConnected() {
    await loadReport()
    if (report.value?.data_sources) currentAgents.value = [...report.value.data_sources]
}

// Every agent the user can pick, published by the prompt box's DataSourceSelector.
// Drives the blank-report agent picker (shown only when there's more than one).
const availableFolders = ref<import('~/composables/useAgentFolderOptions').AgentFolderOption[]>([])
const folderIds = ref<string[]>([])
const availableAgents = ref<any[]>([])
const toolAgents = computed(() => {
	const agents = new Map((availableAgents.value || []).map(agent => [agent.id, agent]))
	for (const agent of report.value?.data_sources || []) agents.set(agent.id, agent)
	return Array.from(agents.values())
})

// The prompt box is in "Auto" — the report is scoped to every agent because
// the user hasn't chosen. That's the absence of a choice, so the picker shows
// nothing selected; the first click is what turns it into a real selection.
// A report inside a project is not this case: it carries that project's
// default agents, which the selector reports as a real selection so the
// picker highlights them.
const agentsAreAuto = ref(false)

// Route the click back through the prompt box's selector so the blank-report
// picker and the dropdown stay one selection: same auto-mode behaviour, same
// persistence to the report.
function toggleAgentSelection(agent: any) {
    promptBoxRef.value?.toggleDataSource?.(agent)
}

async function openInstructionById(instructionId: string, opts?: { initialVersionNumber?: number | null }) {
	// Immediately switch to agent panel with loading state
	const panelRef = isMobile.value ? mobileAgentPanelRef : agentPanelRef
	if (isMobile.value) {
		mobileView.value = 'agent'
	} else {
		if (!isSplitScreen.value) isSplitScreen.value = true
		rightPanelView.value = 'agent'
	}
	await nextTick()
	panelRef.value?.setInstructionLoading(true)

	try {
		const { data, error } = await useMyFetch(`/instructions/${instructionId}`)
		if (!error.value && data.value) {
			panelRef.value?.openInstruction(data.value, { initialVersionNumber: opts?.initialVersionNumber ?? null })
			return
		}
	} catch {}
	panelRef.value?.setInstructionLoading(false)
	// The fetch failed — most often because the instruction is gone (rejecting
	// an AI-suggested create deletes it) or is scoped to an agent this user
	// can't see. Opening the modal on an id-only stub renders an empty create
	// form that looks like a blank instruction, so say what happened instead.
	notifyInstructionUnavailable()
}

function notifyInstructionUnavailable() {
	toast.add({
		title: t('reportView.instructionUnavailableTitle'),
		description: t('reportView.instructionUnavailableBody'),
		color: 'red',
	})
}

async function editTrainingInstruction(inst: { instructionId: string }) {
	try {
		const { data, error } = await useMyFetch(`/instructions/${inst.instructionId}`)
		if (!error.value && data.value) {
			editingTrainingInstruction.value = data.value
			showTrainingInstructionModal.value = true
			return
		}
	} catch {}
	notifyInstructionUnavailable()
}

function visibleInstructions(m: ChatMessage) {
	// Show every loaded instruction (including system-category ones) so the
	// count and popover match the agent trace modal, which lists all of them.
	return m._loaded_instructions || []
}

// ---- Agent check-in (trigger_source='checkin') strip helpers ----
// The strip's prompt.meta carries {checkin_id, outcome, run_completion_id,
// notify_subject}; outcome is stamped after the follow-up run finishes.
const expandedCheckinIds = ref<Set<string>>(new Set())
function checkinMeta(m: any): any {
	return (m as any)?.trigger_source === 'checkin' ? (m?.prompt?.meta || {}) : null
}
// The run's reply for a strip: linked by meta once stamped, else the next
// check-in system message after the strip.
function checkinReply(strip: any): any {
	const id = checkinMeta(strip)?.run_completion_id
	if (id) return messages.value.find((x: any) => x.id === id) || null
	const i = messages.value.indexOf(strip)
	for (let j = i + 1; j < messages.value.length; j++) {
		const x: any = messages.value[j]
		if (x.role === 'external') break
		if (x.role === 'system' && x.trigger_source === 'checkin') return x
	}
	return null
}
// Outcome of a check-in strip. The server stamps meta.outcome just after the
// run ends — which can land after the page's end-of-run refresh — so derive it
// from the reply itself until then (a successful notify call ⇒ sent).
function checkinOutcome(strip: any): string {
	const meta = checkinMeta(strip) || {}
	if (meta.outcome) return meta.outcome
	if (strip?.status === 'in_progress') return 'running'
	const reply = checkinReply(strip)
	if (!reply || reply.status === 'in_progress') return strip?.status === 'error' ? 'failed' : 'running'
	const notified = (reply.completion_blocks || []).some((b: any) => {
		const te = b?.tool_execution
		if (!te || te.tool_name !== 'notify') return false
		return te.status ? te.status === 'success' : te.success !== false
	})
	if (notified) return 'sent'
	if (reply.status === 'error' || strip?.status === 'error') return 'failed'
	return 'ran_quiet'
}
function isQuietCheckinStrip(m: any): boolean {
	return m?.role === 'external' && (m as any)?.trigger_source === 'checkin' && checkinOutcome(m) === 'ran_quiet'
}
function toggleCheckinExpand(id: string) {
	const next = new Set(expandedCheckinIds.value)
	if (next.has(id)) next.delete(id)
	else next.add(id)
	expandedCheckinIds.value = next
}
function isQuietCheckinReplyCollapsed(msg: any): boolean {
	const strip = messages.value.find((x: any) =>
		x.role === 'external' && (x as any).trigger_source === 'checkin' && checkinReply(x)?.id === msg.id)
	if (!strip || checkinOutcome(strip) !== 'ran_quiet') return false
	return !expandedCheckinIds.value.has(strip.id)
}

function isScheduledSystemExpanded(msg: ChatMessage): boolean {
	// Find the preceding user message with the same scheduled_prompt_id
	const idx = messages.value.indexOf(msg)
	if (idx > 0) {
		const prev = messages.value[idx - 1]
		if (prev.scheduled_prompt_id === msg.scheduled_prompt_id && prev.role === 'user') {
			return expandedScheduledIds.value.has(prev.id)
		}
	}
	return true
}

const _df = useFormatDate()
function formatScheduledDate(date?: string) {
	if (!date) return ''
	return _df.formatDateTime(date)
}

function formatMessageDate(date?: string) {
	if (!date) return ''
	return _df.format(date, {
		month: 'short', day: 'numeric',
		hour: 'numeric', minute: '2-digit'
	})
}

// ---- Run duration (completion footer) ----
// Server timestamps are naive-UTC (no Z suffix) — parse them as UTC or the
// elapsed time is off by the local timezone offset.
function parseServerTimestamp(v: any): number | null {
	if (!v) return null
	const s = String(v)
	const t = Date.parse(/Z|[+-]\d{2}:?\d{2}$/.test(s) ? s : s + 'Z')
	return Number.isNaN(t) ? null : t
}

// Client-measured run time. The server stamps AgentExecution.total_duration_ms
// only after the run's tail work lands, which is deliberately *after*
// completion.finished is emitted (agent_v2 emits early so the UI flips out of
// "thinking" immediately). So on the live path we measure it here; the server
// value takes over once it arrives.
//
// Keyed by the *server* completion id, never the `system-<ts>` placeholder id:
// the refetch that follows a run swaps the placeholder for the server row, and
// a placeholder-keyed entry would be orphaned the moment it lands.
const clientRunMs = ref<Map<string, number>>(new Map())

function runKey(m: ChatMessage): string {
	return String(m.system_completion_id || m.id)
}

// Same format as the prompt box's live thinking timer (PromptBoxV2), so the
// final number reads as the natural end of the counter the user just watched.
const { durationMs: formatWholeSecondsMs } = useFormatDuration()
function formatRunDuration(ms: number): string {
	return formatWholeSecondsMs(Math.max(0, Math.round(ms / 1000)) * 1000)
}

// Live elapsed time beside the working dot, ticking once a second while any
// run is in progress (one shared clock; stopped when nothing is live). Counts
// from the turn's created_at — the same origin completion.finished measures
// clientRunMs from — so the final "Worked for" continues the number shown.
const liveNowMs = ref(Date.now())
let liveClock: ReturnType<typeof setInterval> | null = null
watch(hasInProgressCompletion, (on) => {
	if (typeof window === 'undefined') return
	if (on && !liveClock) {
		liveNowMs.value = Date.now()
		liveClock = setInterval(() => { liveNowMs.value = Date.now() }, 1000)
	} else if (!on && liveClock) {
		clearInterval(liveClock)
		liveClock = null
	}
}, { immediate: true })
onBeforeUnmount(() => { if (liveClock) clearInterval(liveClock) })
function liveElapsed(m: ChatMessage): string {
	if (m.status !== 'in_progress') return ''
	const started = parseServerTimestamp(m.created_at)
	if (started === null) return ''
	const ms = liveNowMs.value - started
	return ms >= 1000 ? formatRunDuration(ms) : ''
}

// Hide sub-2s runs — same threshold GenericTool uses for tool durations, so
// trivial turns don't carry a noisy "1s".
const MIN_RUN_DURATION_MS = 2000

function runDurationLabel(m: ChatMessage): string {
	const ms = (typeof m.total_duration_ms === 'number' && m.total_duration_ms > 0)
		? m.total_duration_ms
		: clientRunMs.value.get(runKey(m))
	if (typeof ms !== 'number' || ms < MIN_RUN_DURATION_MS) return ''
	return formatRunDuration(ms)
}

// ---- Inbound webhook event-entry helpers ----
function webhookSourceIcon(source?: string): string {
	switch ((source || '').toLowerCase()) {
		case 'github': return 'heroicons-code-bracket-square'
		case 'jira': return 'heroicons-bug-ant'
		case 'linear': return 'heroicons-view-columns'
		// Machine-turn events (trigger_source doubles as external_platform)
		case 'eval_run': return 'heroicons-beaker'
		case 'wait': return 'heroicons-clock'
		case 'tool_job': return 'heroicons-arrow-down-on-square-stack'
		case 'checkin': return 'heroicons-arrow-path-rounded-square'
		case 'sub_agent_wave': return 'heroicons-squares-2x2'
		default: return 'heroicons-bolt'
	}
}
// Locale-aware label for machine-turn event strips; the server-side summary
// (English) is only the fallback for webhook events / older rows. Keyed on
// trigger_source (exposed by completions_v2; message_type is not).
const watchEvent = (m: any) => (m?.trigger_source === 'watch' ? m?.prompt?.meta || m?.prompt?.event?.meta || null : null)
function machineEventLabel(m: any): string {
	const meta = m?.prompt?.meta
	const src = (m as any)?.trigger_source
	if (src === 'sub_agent_message') return t('events.subAgentQuestion')
	if (meta && src === 'watch') {
		const value = valueText(meta, t)
		return t('watches.eventTitle', { title: meta.title || '' }) + (value ? ` · ${value}` : '')
	}
	if (meta && src === 'eval_run') return evalRunFinishedLabel(meta, t)
	if (meta && src === 'wait') {
		return t('events.waitResumed', { reason: meta.reason || '' })
	}
	if (meta && src === 'tool_job') {
		const key = ['success', 'error', 'stopped', 'interrupted'].includes(meta.status) ? meta.status : 'error'
		return t(`events.toolJob.${key}`, { tool: meta.tool_name || '', duration: meta.duration || '' })
	}
	if (meta && src === 'sub_agent_wave') {
		const counts = Object.entries(meta.counts || {}).map(([k, n]) => `${n} ${t(`tools.delegate.outcomes.${k}`, k)}`).join(' · ')
		return t(meta.timed_out ? 'events.subAgentWaveDoneTimedOut' : 'events.subAgentWaveDone', { total: meta.total ?? 0, counts })
	}
	if (src === 'checkin') {
		const outcome = checkinOutcome(m)
		if (outcome === 'running') return t('events.checkin.running')
		if (outcome === 'failed') return t('events.checkin.failed')
		if (outcome === 'sent') {
			return meta?.notify_subject
				? t('events.checkin.sentWithSubject', { subject: meta.notify_subject })
				: t('events.checkin.sent')
		}
		if (outcome === 'ran_quiet') return t('events.checkin.quiet')
		return t('events.checkin.label')
	}
	return m.prompt?.summary || m.prompt?.content
}
// Silent session events (role='event'): which kinds render a UI strip. Mirrors
// backend EVENT_UI_VISIBLE (app/ai/context/session_events.py) — most kinds are
// LLM-only and stay hidden in the timeline.
const EVENT_UI_VISIBLE = new Set<string>([
	'run_stopped',
	'eval_run_started',
	'llm_changed',
	'file_uploaded',
	'file_removed',
	'agent_scope_changed',
	'report_shared',
	'report_published',
	'report_unpublished',
	'artifact_shared',
	'artifact_unshared',
	'artifact_schedule_set',
	'artifact_schedule_changed',
	'artifact_schedule_removed',
	'artifact_version_reverted',
	'instruction_accepted',
	'instruction_rejected',
])
function isEventUiVisible(m: any): boolean {
    // The stopped completion already has its own indicator. Retain the event
    // for history, but don't create another transcript row (and two gaps).
    if (m?.message_type === 'run_stopped' && messages.value.some((c: any) =>
        c.id === m.prompt?.meta?.completion_id && c.status === 'stopped')) return false
	return EVENT_UI_VISIBLE.has((m?.message_type as string) || '')
}

// Whether an eval-run event reports a passing run. `meta.status === 'success'`
// means every case passed; any failure/error run is stored as 'error'.
const EVAL_EVENT_ICONS = {
	success: ['heroicons-check-circle', 'text-green-500'],
	no_checks: ['heroicons-minus-circle', 'text-ink-muted'],
	error: ['heroicons-x-circle', 'text-red-400'],
}
const evalEventIcon = (m: any) => EVAL_EVENT_ICONS[evalRunEventOutcome(m?.prompt?.meta)]
// Leading icon for a machine event strip — reflects the EVAL OUTCOME (not the
// wake-delivery status of the completion, which is always 'success' once the
// woken agent turn runs).
function machineEventIcon(m: any): string {
	const src = (m as any)?.trigger_source
	if (src === 'eval_run') return evalEventIcon(m)[0]
	if (src === 'wait') return 'heroicons-clock'
	if (src === 'watch') return 'heroicons-eye'
	if (src === 'tool_job') {
		const st = m?.prompt?.meta?.status
		return st === 'success' ? 'heroicons-check-circle' : st === 'stopped' ? 'heroicons-stop-circle' : 'heroicons-exclamation-triangle'
	}
	if (src === 'sub_agent_wave') return 'heroicons-squares-2x2'
	if (src === 'checkin') {
		const outcome = checkinOutcome(m)
		if (outcome === 'running') return 'heroicons-arrow-path'
		if (outcome === 'failed') return 'heroicons-x-circle'
		return outcome === 'sent' ? 'heroicons-bell-alert' : 'heroicons-arrow-path-rounded-square'
	}
	return m.status === 'error' ? 'heroicons-x-circle' : 'heroicons-check-circle'
}
function machineEventIconClass(m: any): string {
	const src = (m as any)?.trigger_source
	if (src === 'eval_run') return evalEventIcon(m)[1]
	if (src === 'checkin') {
		const outcome = checkinOutcome(m)
		if (outcome === 'running') return 'text-blue-400 animate-spin'
		if (outcome === 'failed') return 'text-red-400'
		if (outcome === 'sent') return 'text-blue-500'
	}
	return 'text-ink-muted'
}
// Inbound webhook events expand to show the delivery that caused the run —
// body, and the (credential-stripped) headers the sender used.
const expandedWebhookIds = ref<Set<string>>(new Set())
function toggleWebhookEvent(id: string) {
	const next = new Set(expandedWebhookIds.value)
	next.has(id) ? next.delete(id) : next.add(id)
	expandedWebhookIds.value = next
}
function webhookHeaders(m: any): Record<string, string> | null {
	const h = m?.prompt?.meta?.headers
	return h && Object.keys(h).length ? h : null
}
function webhookRawPayload(m: any): string {
	const raw = m?.prompt?.raw
	if (raw === undefined || raw === null) return m?.prompt?.summary || ''
	try { return typeof raw === 'string' ? raw : JSON.stringify(raw, null, 2) } catch { return String(raw) }
}

function webhookDecision(m: any): any {
	return m?.completion?.decision || null
}
function webhookActed(m: any): boolean {
	const d = webhookDecision(m)
	return !!(d && d.act)
}

// The answer prose the timeline shows (same text expression as the block template),
// as raw markdown; reasoning and tool cards are left out.
function responseText(m: ChatMessage): string {
	return visibleBlocks(m)
		.filter((b: any) => b.status !== 'error' && b.tool_execution?.tool_name !== 'clarify')
		.map((b: any) => stripCitations(b.content || b.plan_decision?.final_answer || b.plan_decision?.assistant || '').trim())
		.filter(Boolean)
		.join('\n\n')
}

function copyToClipboard(text?: string, messageId?: string) {
	if (!text) return
	copyText(text).then(() => {
		if (messageId) {
			copiedMessageId.value = messageId
			setTimeout(() => { copiedMessageId.value = null }, 1500)
		}
	}).catch(() => {
		toast.add({ title: t('share.copyFailed'), color: 'red' })
	})
}

function getScheduledStats(userMsg: ChatMessage): string | null {
	// Find the paired system message
	const idx = messages.value.indexOf(userMsg)
	if (idx < 0 || idx >= messages.value.length - 1) return null
	const sysMsg = messages.value[idx + 1]
	if (!sysMsg || sysMsg.scheduled_prompt_id !== userMsg.scheduled_prompt_id || sysMsg.role !== 'system') return null
	const blocks = sysMsg.completion_blocks || []
	if (!blocks.length) return null

	let queries = 0
	let artifacts = 0
	for (const b of blocks) {
		const te = b.tool_execution
		if (!te || te.status !== 'success') continue
		if (te.tool_name === 'create_data' && te.created_step_id) queries++
		if (te.tool_name === 'create_artifact' || te.tool_name === 'edit_artifact') artifacts++
	}

	const parts: string[] = []
	parts.push(`${blocks.length} step${blocks.length !== 1 ? 's' : ''}`)
	if (queries) parts.push(`${queries} quer${queries !== 1 ? 'ies' : 'y'}`)
	if (artifacts) parts.push(`${artifacts} artifact${artifacts !== 1 ? 's' : ''}`)
	return parts.join(', ')
}

async function loadScheduledPrompts() {
    try {
        const { data } = await useMyFetch(`/reports/${report_id}/scheduled-prompts`)
        scheduledPrompts.value = (data.value as any[]) || []
    } catch {
        scheduledPrompts.value = []
    }
    // Start/stop the background poll based on whether this report has scheduled prompts
    if (scheduledPrompts.value.length > 0) {
        startScheduledCompletionsPoll()
    } else {
        stopScheduledCompletionsPoll()
    }
}

async function loadReportSummary() {
    try {
        const { data } = await useMyFetch(`/reports/${report_id}/summary`)
        const res = data.value as any
        summaryQueries.value = res?.queries || []
        summaryLists.value = res?.lists || []
        summarySubAgents.value = res?.sub_agents || []
        summaryInstructions.value = (res?.instructions || []).map((i: any) => ({
            instructionId: i.instruction_id,
            title: i.title,
            category: i.category,
            isEdit: i.is_edit,
            lineCount: i.line_count,
            messageId: i.message_id,
            buildId: i.build_id,
            state: i.state,
        }))
        pendingTrainingBuild.value = res?.pending_training_build || null
        await loadPendingBuildDiff()
    } catch {
        summaryQueries.value = []
        summaryLists.value = []
        summaryInstructions.value = []
        pendingTrainingBuild.value = null
        pendingTrainingBuildDiff.value = null
    }
}

async function deleteScheduledPrompt(sp: any) {
    try {
        await useMyFetch(`/reports/${report_id}/scheduled-prompts/${sp.id}`, { method: 'DELETE' })
        await loadScheduledPrompts()
    } catch {}
}

async function toggleScheduledPromptActive(sp: any) {
    try {
        await useMyFetch(`/reports/${report_id}/scheduled-prompts/${sp.id}`, {
            method: 'PUT',
            body: { is_active: !sp.is_active },
        })
        await loadScheduledPrompts()
    } catch {}
}

function editScheduledPrompt(sp: any) {
    editingScheduledPrompt.value = sp
    showEditScheduledPromptModal.value = true
}

// Open the edit modal for a task created/cancelled from a chat tool result.
// The task may not be in the loaded list yet (just created), so refresh first.
async function openScheduledTaskById(taskId: string) {
    if (!taskId) return
    let sp = scheduledPrompts.value.find((s: any) => s.id === taskId)
    if (!sp) {
        await loadScheduledPrompts()
        sp = scheduledPrompts.value.find((s: any) => s.id === taskId)
    }
    if (sp) editScheduledPrompt(sp)
}

// Fork state — extract forked queries and artifact ref from the fork summary completion
const forkedQueries = ref<any[]>([])

async function enrichForkedQueries() {
    // The panel is fetched once, so it must not be fetched before a fork's
    // queries have been filled in — it would cache empty steps that only a
    // manual reload replaced. This runs from two independent paths (the
    // completions load and the hydration watcher), in either order; deferring
    // until the status is known and settled means whichever runs last sees
    // the filled steps. Hydration can finish in ~0.3s — often before the
    // page's first status read — so "is it still running?" alone is not
    // enough: the panel may already have been fetched mid-hydration.
    if (!forkStatusChecked.value || forkHydrating.value) return
    const forkSummary = messages.value.find((m: any) => m.is_fork_summary)
    if (!forkSummary?.fork_asset_refs) {
        forkedQueries.value = []
        return
    }
    const queryRefs = (forkSummary.fork_asset_refs as any[]).filter((r: any) => r.type === 'query')
    const enriched = await Promise.all(queryRefs.map(async (qRef: any) => {
        try {
            const { data } = await useMyFetch(`/api/queries/${qRef.id}/default_step`)
            const step = (data.value as any)?.step || null
            const toolExecution = step ? {
                id: `fork-${qRef.id}`,
                tool_name: 'query',
                status: 'success',
                created_step: step,
            } : null
            return {
                id: qRef.id,
                title: qRef.title || 'Untitled Query',
                description: qRef.description || '',
                toolExecution,
            }
        } catch {
            return {
                id: qRef.id,
                title: qRef.title || 'Untitled Query',
                description: qRef.description || '',
                toolExecution: null,
            }
        }
    }))
    forkedQueries.value = enriched
}

const forkedArtifactRef = computed(() => {
    const forkSummary = messages.value.find((m: any) => m.is_fork_summary)
    if (!forkSummary?.fork_asset_refs) return null
    const artifactRef = (forkSummary.fork_asset_refs as any[]).find((ref: any) => ref.type === 'artifact')
    return artifactRef || null
})

// ── Fork hydration ──────────────────────────────────────────────────────────
// A fork of a delegated (user_required) source is returned before its queries
// have run: they are filled in by a background pass, under the forker's own
// credentials, a fraction of a second to a few seconds later. Rendering right
// away painted an empty dashboard and an empty query panel that only a manual
// reload fixed. So a fork's dashboard and query panel wait on
// /fork_status, and load once hydration has settled.
//
// It also keeps the queries to ONE run. The dashboard's mount fires
// refresh-on-view; mounted mid-hydration it would rerun every query
// underneath the hydration pass. Mounting after it, the backend skips that
// rerun — hydration stamped last_run_at, so the data reads as fresh.
// A conversation's fork names its conversation; a fork from a published
// dashboard's page names the dashboard (phase 8). Both show the same banner
// and wait for hydration the same way.
const isFork = computed(() => !!((report.value as any)?.forked_from_id || (report.value as any)?.forked_from_artifact_id))
const forkStatusChecked = ref(false)
const forkHydrating = ref(false)
const forkNothingRan = ref(false)
// Hydration is a few seconds of work at fork creation, and the backend stops
// reporting a step as hydrating once it is FORK_HYDRATION_STALE_SECONDS (300)
// old. Any fork older than that window therefore cannot be hydrating, so it
// needs no status request at all — and must not be held behind the waiting
// state while one is in flight. That covers every fork opened from a list
// later on, and every fork of a system-only source, which never hydrates.
// Double the backend window, so a client clock off by minutes still asks.
const FORK_HYDRATION_WINDOW_MS = 600_000
// Bumped when hydration settles, to remount the dashboard on the filled data.
const artifactFrameKey = ref(0)
const FORK_HYDRATION_POLL_MS = 1000
// Must outlast the server's own patience: fork_service treats a pending step
// as settled only once its heartbeat is FORK_HYDRATION_STALE_SECONDS (300s)
// old, so a client that gave up sooner — this was 120 — dropped its spinner
// onto a still-empty dashboard while `fork_status` was answering "hydrating"
// and refresh-on-view was still skipping for it. Nothing then filled the page
// until a manual reload. Keep the two in step.
const FORK_HYDRATION_STALE_SECONDS = 300
const FORK_HYDRATION_MAX_POLLS = Math.ceil((FORK_HYDRATION_STALE_SECONDS * 1000) / FORK_HYDRATION_POLL_MS) + 5
let forkHydrationTimer: ReturnType<typeof setTimeout> | null = null

// A fork young enough to still be hydrating. Anything else — a non-fork, or a
// fork created longer ago than the backend's staleness window — is never
// gated, so the waiting state is reached only by the forks it was written for.
const forkMayHydrate = computed(() => {
    const r = report.value as any
    if (!isFork.value || !r?.created_at) return false
    // Naive UTC on the wire (the backend stores utcnow()); only stamp a zone
    // onto a value that carries none, or the parse turns to NaN.
    const raw = String(r.created_at)
    const created = Date.parse(/(Z|[+-]\d{2}:?\d{2})$/.test(raw) ? raw : `${raw}Z`)
    if (!Number.isFinite(created)) return true  // unparseable: ask, don't guess
    return Date.now() - created < FORK_HYDRATION_WINDOW_MS
})

const reportDeleted = computed(() => report.value?.status === 'archived')
// A fork whose queries could not run is retired by the server; its page says so.
const retiredFork = computed(() => isFork.value && (forkMayHydrate.value || forkNothingRan.value))

// Non-forks never wait; a fresh fork waits until its status is known and
// settled. A fork none of whose queries ran stays on its explanation whatever
// else is true — the window above can lapse while a slow hydration finishes,
// and falling through to the empty dashboard is what this gate exists to
// prevent.
const forkReady = computed(() =>
    !forkNothingRan.value
    && (!forkMayHydrate.value || (forkStatusChecked.value && !forkHydrating.value)))

async function fetchForkHydrating(): Promise<boolean> {
    try {
        const { data } = await useMyFetch(`/api/reports/${report_id}/fork_status`)
        return !!(data.value as any)?.hydrating
    } catch {
        // A status we cannot read must not trap the page behind a spinner.
        return false
    }
}

async function watchForkHydration() {
    if (!forkMayHydrate.value) {
        forkStatusChecked.value = true
        await enrichForkedQueries()
        return
    }
    forkHydrating.value = await fetchForkHydrating()
    forkStatusChecked.value = true
    if (!forkHydrating.value) {
        // Settled before we asked — the common case for any fork opened from a
        // link after its hydration finished, and for an outright refusal, which
        // settles in the time it takes the provider to say no. This path used
        // to skip the archived check that `onForkHydrated` does, so a fork
        // hydration had retired rendered as an empty dashboard — the one
        // outcome the "nothing ran" explanation exists to prevent.
        if (report.value?.status === 'archived') {
            forkNothingRan.value = true
            return
        }
        // Possibly settled after the completions load already tried the panel
        // (and deferred). Fetch it now.
        await enrichForkedQueries()
        return
    }

    let polls = 0
    const tick = async () => {
        polls += 1
        if (await fetchForkHydrating() && polls < FORK_HYDRATION_MAX_POLLS) {
            forkHydrationTimer = setTimeout(tick, FORK_HYDRATION_POLL_MS)
            return
        }
        forkHydrationTimer = null
        await onForkHydrated()
    }
    forkHydrationTimer = setTimeout(tick, FORK_HYDRATION_POLL_MS)
}

async function onForkHydrated() {
    await loadReport()
    // A fork none of whose queries could run is retired server-side
    // (archived) — say so instead of showing it as an empty dashboard.
    if (report.value?.status === 'archived') {
        forkNothingRan.value = true
        forkHydrating.value = false
        return
    }
    forkHydrating.value = false
    artifactFramePrefetch.value = null
    artifactFrameKey.value += 1
    await enrichForkedQueries()
}

onBeforeUnmount(() => {
    if (forkHydrationTimer) clearTimeout(forkHydrationTimer)
    forkHydrationTimer = null
})

const nonSeedMessages = computed(() => {
    return messages.value.filter((m: any) => !m.is_fork_summary)
})

// Split screen state
const isSplitScreen = ref(false)
const leftPanelWidth = ref(450)
const isResizing = ref(false)
const initialMouseX = ref(0)
const initialPanelWidth = ref(0)

// Live prompt mode (mirrors PromptBoxV2 selection; initialised from report once loaded)
const currentPromptMode = ref<'chat' | 'training'>('chat')
provide('trainingChat', {
	active: computed(() => currentPromptMode.value === 'training'),
	sendMessage: (text: string) => currentPromptMode.value === 'training' && sendFromOutsideTheBox(text),
})
// Draft text pushed into the prompt box without auto-submitting (e.g. training session).
const prefillText = ref('')
// A report persisted before deep mode was removed still carries mode='deep';
// treat any retired mode as chat rather than letting it reach the selector.
watch(() => report.value?.mode, (m) => { if (m) currentPromptMode.value = m === 'training' ? 'training' : 'chat' }, { immediate: true })

// Right panel view mode
const rightPanelView = ref<'artifact' | 'agent' | 'summary' | 'file' | 'data' | 'list' | 'broadcast' | 'subAgent'>('artifact')

// A document/image opened from a read_file card into the side panel. Transient
// by nature — it exists only while a file is selected, which is why it gets a
// conditional tab rather than a permanent one. Switching tabs keeps it so the
// user can come back; the tab's close button is what clears it.
const panelFile = ref<{
	fileId: string
	kind: 'pdf' | 'image' | 'model'
	targetPage?: number | null
	pagesTotal?: number | null
	imageFileIds?: string[] | null
	name?: string
} | null>(null)
// Same return-path bookkeeping as the data pane below.
const filePanelReturnView = ref<'artifact' | 'agent' | 'summary' | 'data'>('artifact')
const filePanelOpenedSplit = ref(false)

function openFilePreview(payload: any) {
	if (!payload?.fileId) return
	panelFile.value = payload
	// A phone has no side panel: the document takes the whole screen instead.
	if (isMobile.value) {
		mobileView.value = 'file'
		return
	}
	if (rightPanelView.value !== 'file') filePanelReturnView.value = rightPanelView.value
	if (!isSplitScreen.value) {
		filePanelOpenedSplit.value = true
		toggleSplitScreen()
	}
	rightPanelView.value = 'file'
}

// Chat pane width as a fraction of the window, per panel view. A document
// viewer earns the most room: while a PDF is open, reading it IS the task.
// 280 matches the floor the manual resizer enforces, so a narrow window can
// never programmatically produce a pane the user could not drag back.
const PANEL_LEFT_RATIO: Record<string, number> = {
	summary: 0.55,
	agent: 0.45,
}
const DEFAULT_LEFT_RATIO = 0.37
const MIN_LEFT_PANEL_WIDTH = 280

function leftWidthFor(view: string): number {
	const ratio = PANEL_LEFT_RATIO[view] ?? DEFAULT_LEFT_RATIO
	return Math.max(MIN_LEFT_PANEL_WIDTH, Math.round(window.innerWidth * ratio))
}

function closeFilePanel() {
	panelFile.value = null
	if (mobileView.value === 'file') mobileView.value = 'chat'
	const openedSplit = filePanelOpenedSplit.value
	filePanelOpenedSplit.value = false
	if (rightPanelView.value !== 'file') return
	// A data view only exists while its result is open.
	const back = filePanelReturnView.value
	rightPanelView.value = back === 'data' && !panelData.value ? 'artifact' : back
	// Opening the file is what opened the panel, so closing it closes the
	// panel too instead of landing on whatever tab sat underneath.
	if (openedSplit && isSplitScreen.value) toggleSplitScreen()
}

// A query result (create_data / read_query / …) opened from its inline card
// into the side panel, the way a document opens from a read_file card. The
// tool execution object is the same one the timeline renders, so the panel
// tracks the card (new default step, visualization edits) for free.
const panelData = ref<{
	toolExecution: any
	title: string
	visual: boolean
	key: string
} | null>(null)
// The view that was showing when the data pane opened, so closing it goes
// back there (dashboard, agent, summary…) rather than always to the dashboard.
const dataPanelReturnView = ref<'artifact' | 'agent' | 'summary' | 'file'>('artifact')
// Whether opening the data pane is what opened the side panel. If so, closing
// it closes the panel too — there was no view underneath to go back to.
const dataPanelOpenedSplit = ref(false)

function openDataPanel(payload: { toolExecution: any; title?: string; visual?: boolean }) {
	const te = payload?.toolExecution
	if (!te) return
	panelData.value = {
		toolExecution: te,
		title: payload.title || te?.created_widget?.title || te?.created_step?.title || '',
		visual: !!payload.visual,
		key: String(te.id || te.created_step_id || Date.now()),
	}
	if (isMobile.value) return
	if (rightPanelView.value !== 'data') dataPanelReturnView.value = rightPanelView.value
	if (!isSplitScreen.value) {
		dataPanelOpenedSplit.value = true
		toggleSplitScreen()
	}
	rightPanelView.value = 'data'
}

function closeDataPanel() {
	panelData.value = null
	const openedSplit = dataPanelOpenedSplit.value
	dataPanelOpenedSplit.value = false
	if (rightPanelView.value !== 'data') return
	// A file view only exists while its file is open.
	const back = dataPanelReturnView.value
	rightPanelView.value = back === 'file' && !panelFile.value ? 'artifact' : back
	if (openedSplit && isSplitScreen.value) toggleSplitScreen()
}

// A list opened from a submit_<list> card, the way a file or a result opens.
// While open, every submit to that list in this chat is merged into the grid
// as it finishes, and the count streams while the agent is still writing.
const panelList = ref<{ listId: string; dsId: string; name: string; list: any | null } | null>(null)
const listPanelReturnView = ref<'artifact' | 'agent' | 'summary' | 'file' | 'data'>('artifact')
const listPanelOpenedSplit = ref(false)
const listPaneRef = ref<any>(null)

async function openListPanel(payload: { listId: string; dsId: string; name?: string }) {
	if (!payload?.listId || !payload?.dsId) return
	if (panelList.value?.listId !== payload.listId) {
		panelList.value = { listId: payload.listId, dsId: payload.dsId, name: payload.name || '', list: null }
		const { data } = await useMyFetch<any>(`/api/data_sources/${payload.dsId}/lists/${payload.listId}`, { method: 'GET' })
		if (panelList.value?.listId !== payload.listId) return
		if (!data.value) { closeListPanel(); return }
		panelList.value.list = data.value
	}
	if (isMobile.value) return
	if (rightPanelView.value !== 'list') listPanelReturnView.value = rightPanelView.value as any
	if (!isSplitScreen.value) {
		listPanelOpenedSplit.value = true
		toggleSplitScreen()
	}
	rightPanelView.value = 'list'
}

// Broadcast panel: opened by a broadcast card ('broadcast:open') or ?broadcast=<id>.
const panelBroadcastId = ref<string | null>(null)
const broadcastPanelReturnView = ref<string>('artifact')
const broadcastPanelOpenedSplit = ref(false)
function openBroadcastPanelView(id: string) {
	panelBroadcastId.value = id
	if (isMobile.value) return
	if (rightPanelView.value !== 'broadcast') broadcastPanelReturnView.value = rightPanelView.value
	if (!isSplitScreen.value) {
		broadcastPanelOpenedSplit.value = true
		toggleSplitScreen()
	}
	rightPanelView.value = 'broadcast'
}
function closeBroadcastPanel() {
	panelBroadcastId.value = null
	const openedSplit = broadcastPanelOpenedSplit.value
	broadcastPanelOpenedSplit.value = false
	if (rightPanelView.value !== 'broadcast') return
	const back = broadcastPanelReturnView.value as any
	rightPanelView.value = (back === 'data' && !panelData.value) || (back === 'file' && !panelFile.value) || (back === 'list' && !panelList.value) ? 'artifact' : back
	if (openedSplit && isSplitScreen.value) toggleSplitScreen()
}
// Sub-agent run panel: a child's whole run, opened from its delegate card.
const panelSubAgentId = ref<string | null>(null)
const subAgentPanelReturnView = ref<string>('artifact')
const subAgentPanelOpenedSplit = ref(false)
const panelSubAgentTitle = computed(() => (panelSubAgentId.value && subAgentById.value[panelSubAgentId.value]?.title) || '')
function openSubAgentRunPanel(id: string) {
	if (!id) return
	panelSubAgentId.value = id
	if (isMobile.value) return
	if (rightPanelView.value !== 'subAgent') subAgentPanelReturnView.value = rightPanelView.value
	if (!isSplitScreen.value) {
		subAgentPanelOpenedSplit.value = true
		toggleSplitScreen()
	}
	rightPanelView.value = 'subAgent'
}
function closeSubAgentRunPanel() {
	panelSubAgentId.value = null
	const openedSplit = subAgentPanelOpenedSplit.value
	subAgentPanelOpenedSplit.value = false
	if (rightPanelView.value !== 'subAgent') return
	const back = subAgentPanelReturnView.value as any
	rightPanelView.value = (back === 'data' && !panelData.value) || (back === 'file' && !panelFile.value) || (back === 'list' && !panelList.value) || (back === 'broadcast' && !panelBroadcastId.value) ? 'artifact' : back
	if (openedSplit && isSplitScreen.value) toggleSplitScreen()
}
function onBroadcastOpen(e: any) { const id = e?.detail?.id; if (id) openBroadcastPanelView(id) }

// Summary → Broadcasts: this conversation's broadcasts. Loaded with the page,
// again whenever the Summary tab opens, and after a broadcast is sampled or
// approved, so status and counts are current.
const summaryBroadcasts = ref<any[]>([])
async function loadSummaryBroadcasts() {
	try {
		const { data } = await useMyFetch(`/broadcasts?report_id=${report_id}`)
		summaryBroadcasts.value = ((data.value as any)?.items as any[]) || []
	} catch {
		summaryBroadcasts.value = []
	}
}
function onBroadcastChanged() { loadSummaryBroadcasts() }
watch(rightPanelView, (v) => { if (v === 'summary') loadSummaryBroadcasts() })
onMounted(() => {
	loadSummaryBroadcasts()
	window.addEventListener('broadcast:sampled', onBroadcastChanged)
	window.addEventListener('broadcast:approved', onBroadcastChanged)
	window.addEventListener('broadcast:changed', onBroadcastChanged)
})
onUnmounted(() => {
	window.removeEventListener('broadcast:sampled', onBroadcastChanged)
	window.removeEventListener('broadcast:approved', onBroadcastChanged)
	window.removeEventListener('broadcast:changed', onBroadcastChanged)
})
onMounted(() => {
	window.addEventListener('broadcast:open', onBroadcastOpen)
	const q = useRoute().query.broadcast
	if (typeof q === 'string' && q) openBroadcastPanelView(q)
})
onUnmounted(() => window.removeEventListener('broadcast:open', onBroadcastOpen))

function closeListPanel() {
	panelList.value = null
	const openedSplit = listPanelOpenedSplit.value
	listPanelOpenedSplit.value = false
	if (rightPanelView.value !== 'list') return
	const back = listPanelReturnView.value
	rightPanelView.value = (back === 'data' && !panelData.value) || (back === 'file' && !panelFile.value) ? 'artifact' : back
	if (openedSplit && isSplitScreen.value) toggleSplitScreen()
}

// Submit calls in this chat that target the open list.
const listPaneSubmits = computed(() => {
	const id = panelList.value?.listId
	const out: any[] = []
	if (!id) return out
	for (const m of messages.value) {
		for (const b of ((m as any).completion_blocks || [])) {
			const te = b?.tool_execution
			if (!te || typeof te.tool_name !== 'string' || !te.tool_name.startsWith('submit_')) continue
			const target = te.result_json?.list_id || te.arguments_json?.list_id || te.arguments_json?._progress?.list_id
			if (target === id) out.push(te)
		}
	}
	return out
})
const listPaneWriting = computed(() => listPaneSubmits.value.reduce((n, te) => {
	if (te.status !== 'running' && te.status !== 'in_progress') return n
	const p = te.arguments_json?._progress?.records ?? (Array.isArray(te.arguments_json?.records) ? te.arguments_json.records.length : 0)
	return n + (p || 0)
}, 0))
// Calls already reflected in the grid. Seeded when the pane opens so history
// does not replay; anything that succeeds afterwards is merged and flashed.
const listPaneSeen = new Set<string>()
// Keyed by what the call wrote, not the tool execution id: the id changes
// when the chat reloads messages from the server after a turn, which would
// otherwise replay old saves as new ones.
const finishedKey = (te: any) => (te.result_json?.records || []).map((r: any) => `${r.row_id}:${r.action}`).sort().join(',') || `${te.id}`
watch(() => panelList.value?.listId, () => {
	listPaneSeen.clear()
	for (const te of listPaneSubmits.value) if (te.status === 'success') listPaneSeen.add(finishedKey(te))
}, { immediate: true })
watch(() => listPaneSubmits.value.filter(te => te.status === 'success' && te.result_json?.success !== false).map(finishedKey).join('|'), () => {
	for (const te of listPaneSubmits.value) {
		if (te.status !== 'success' || te.result_json?.success === false) continue
		const k = finishedKey(te)
		if (listPaneSeen.has(k)) continue
		listPaneSeen.add(k)
		listPaneRef.value?.applySubmit?.(te.result_json?.records || [])
	}
})

// Mobile view mode (full-screen single section on narrow screens)
const mobileView = ref<'chat' | 'summary' | 'dashboard' | 'agent' | 'file'>('chat')
const isMobile = ref(false)

function checkMobile() {
	isMobile.value = window.innerWidth < 768
}

// On mobile the chat is unmounted while another tab is shown, so its scroll
// position would reset to the top on return. Remember where the reader was
// (pre-flush: the old container is still in the DOM) and put them back.
let chatScrollSnapshot: { top: number; following: boolean } | null = null
watch(mobileView, (view, prev) => {
	if (!isMobile.value) return
	// Leaving the file view (header X or another tab) closes the file.
	if (prev === 'file' && view !== 'file') panelFile.value = null
	if (prev === 'chat' && view !== 'chat') {
		const el = scrollContainer.value
		chatScrollSnapshot = el ? { top: el.scrollTop, following: isFollowing.value } : null
	} else if (view === 'chat' && prev !== 'chat') {
		const snap = chatScrollSnapshot
		chatScrollSnapshot = null
		nextTick(() => {
			if (!snap || snap.following) { forceScrollToBottom(); return }
			const el = scrollContainer.value
			if (!el) return
			isFollowing.value = false
			el.scrollTop = snap.top
			lastScrollTop = el.scrollTop
		})
	}
})

if (import.meta.client) {
	checkMobile()
	window.addEventListener('resize', checkMobile)
}

// Completion id currently wired up to forward Office.js results back to the backend.
const currentOfficeJsCompletionId = ref<string | null>(null)

const hasArtifacts = ref(false)
const reportArtifacts = ref<any[]>([])

// Toggle states
const collapsedReasoning = ref<Set<string>>(new Set())
const expandedToolDetails = ref<Set<string>>(new Set())
// Track blocks where user has manually toggled reasoning (so we don't auto-collapse them)
const manuallyToggledReasoning = ref<Set<string>>(new Set())



// Refs for reasoning content elements (used for dynamic ref binding)
const reasoningRefs = ref<Map<string, HTMLElement | null>>(new Map())

function setReasoningRef(blockId: string, el: HTMLElement | null) {
	if (el) {
		reasoningRefs.value.set(blockId, el)
	} else {
		reasoningRefs.value.delete(blockId)
	}
}

function scrollReasoningToBottom(blockId: string) {
	const el = reasoningRefs.value.get(blockId)
	if (el) {
		el.scrollTop = el.scrollHeight
	}
}


function isRealCompletion(m: ChatMessage): boolean {
    // During streaming we use a temporary client id like "system-<ts>".
    // Only allow feedback UI when we have a real backend id (UUID) either in
    // system_completion_id or in id.
    const cid = (m.system_completion_id || m.id) || ''
    // UUID v4 pattern (loose): 8-4-4-4-12 hex
    const uuidRe = /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/
    return uuidRe.test(cid)
}

// A request refused by the org's PII policy: say so in the reader's language,
// naming the model and the rules (never the values).
function piiBlockedMessage(err: any): string | null {
  if (!err || typeof err !== 'object' || err.code !== 'pii_blocked') return null
  if (err.detector_unavailable) {
    return err.model
      ? t('reportView.piiDetectorUnavailable', { model: err.model })
      : t('reportView.piiDetectorUnavailableNoModel')
  }
  const rules = Array.isArray(err.rules) ? err.rules.join(', ') : ''
  return err.model
    ? t('reportView.piiBlocked', { model: err.model, rules })
    : t('reportView.piiBlockedNoModel', { rules })
}

function getMessageError(m: any): string | null {
  const pii = piiBlockedMessage(m?.completion?.error)
  if (pii) return pii
  if (typeof m?.error_message === 'string' && m.error_message.trim()) return m.error_message.trim()
  try {
    const content = m?.completion?.content
    if (typeof content === 'string' && content.trim()) return content.trim()
  } catch {}
  const blocks = m?.completion_blocks || []
  for (let i = blocks.length - 1; i >= 0; i--) {
    const b = blocks[i]
    if (b?.status === 'error' && typeof b?.content === 'string' && b.content.trim()) {
      return b.content.trim()
    }
  }
  return null
}


// Helper functions for block types
function isBlockFinalized(block: CompletionBlock): boolean {
	return !!(block.plan_decision?.analysis_complete || block.completed_at || block.status === 'stopped')
}

function hasCompletedContent(block: CompletionBlock): boolean {
	return !!(block.content || block.tool_execution || block.status === 'completed' || block.status === 'stopped' || block.plan_decision?.analysis_complete || block.plan_decision?.final_answer)
}

// Streamed process output kept per stream while a tool runs (the result
// carries the last 20 KB of each; this is the same order of size).
const LIVE_OUTPUT_MAX_CHARS = 64 * 1024


function shouldUseToolComponent(toolExecution: ToolCall): boolean {
	return getToolComponent(toolExecution.tool_name) !== null
}

// `tool_action` is a discriminator that most tools leave at the placeholder
// "tool_call", which rendered as the meaningless "write_file → tool_call".
// Only show it when it says something the tool name doesn't. Mirrored in the
// share view's fallback.
function toolActionLabel(toolExecution: ToolCall): string {
	const action = toolExecution?.tool_action
	if (!action || action === 'tool_call' || action === toolExecution?.tool_name) return ''
	return ` → ${action}`
}

function shouldShowToolWidgetPreview(toolExecution: ToolCall | undefined): boolean {
	if (!toolExecution) return false
	
  // Only show for generic code-execution tools with success status.
  // Tools with a specialized component (e.g., create_widget, create_data) handle their own preview.
  const showForTools = ['create_and_execute_code', 'execute_code', 'execute_sql']
	return showForTools.includes(toolExecution.tool_name) && 
	       toolExecution.status === 'success' &&
	       (toolExecution.created_widget || toolExecution.created_step)
}

// The run-activity dot: one circle at the message's tail for every live
// frame (rules in composables/runWorkingDot.ts).
function showWaitingIndicator(message: ChatMessage): boolean {
    return isRunWorking(message, visibleBlocks(message), isAwaitingUser)
}
function getThoughtProcessLabel(block: CompletionBlock): string {
	// Handle stopped blocks
	if (block.status === 'stopped') {
		return t('reportView.thoughtProcess')
	}

	// Measured reasoning time. A tool's code generation (create_data,
	// inspect_data) streams its reasoning into this same block, so the two add.
	const metricsAny: any = (block.plan_decision as any)?.metrics || (block.plan_decision as any)?.metrics_json
	const measured = [metricsAny?.thinking_ms, (block.tool_execution as any)?.sub_timings_json?.codegen_reasoning_ms]
		.filter((ms): ms is number => typeof ms === 'number' && isFinite(ms) && ms >= 0)
	if (measured.length) {
		const secs = Math.max(0, Math.round(measured.reduce((a, b) => a + b, 0) / 1000))
		return t('reportView.thoughtForSeconds', { seconds: secs })
	}

	// Calculate duration from started_at to completed_at if available
	if (block.started_at && block.completed_at) {
		const startTime = new Date(block.started_at).getTime()
		const endTime = new Date(block.completed_at).getTime()
		const durationMs = endTime - startTime
		const durationSeconds = Math.round(durationMs / 1000)

		// Sanity check for unreasonable durations (over 30 minutes)
		if (durationSeconds > 1800) {
			return t('reportView.stopped')
		}

		return t('reportView.thoughtForSeconds', { seconds: durationSeconds })
	}

	// No reasoning time recorded. The tool's own duration is not one — it covers
	// code generation and execution, and already shows on the tool row.

	// Default fallback
	return t('reportView.thoughtProcess')
}



// Auto-collapse reasoning when content becomes available (but respect user's manual toggle)
// Only watch the last system message to avoid iterating ALL messages on every token
const lastSystemMessage = computed(() => 
	[...messages.value].reverse().find(m => m.role === 'system')
)

watch(
	// Watch only block IDs and their completion status, not deep content
	() => lastSystemMessage.value?.completion_blocks?.map(b => ({
		id: b.id,
		hasContent: hasCompletedContent(b),
		hasTool: !!b.tool_execution
	})),
	(blocks) => {
		if (!blocks) return
		for (const b of blocks) {
			// Auto-collapse when content exists OR when tool execution exists
			if ((b.hasContent || b.hasTool) && !collapsedReasoning.value.has(b.id) && !manuallyToggledReasoning.value.has(b.id)) {
				collapsedReasoning.value.add(b.id)
			}
		}
	},
	{ deep: true }
)

// Split screen toggles reflow the chat column; keep the bottom pinned only
// when the reader was already following.
watch(() => isSplitScreen.value, (open) => {
    // Once the user closes the panel themselves, a later close of the data /
    // file tab must not collapse a panel they reopened some other way.
    if (!open) {
        dataPanelOpenedSplit.value = false
        filePanelOpenedSplit.value = false
    }
    nextTick(() => setTimeout(followScrollToBottom, 80))
})

// Adjust left panel width based on active right panel tab
watch(rightPanelView, (view) => {
    if (!isSplitScreen.value || isResizing.value) return
    leftPanelWidth.value = leftWidthFor(view)
    // Summary keeps the sidebar; every other view wants the horizontal room.
    if (view !== 'summary') collapseSidebar()
})

function toggleReasoning(messageId: string) {
	const wasCollapsed = isReasoningCollapsed(messageId)
	manuallyToggledReasoning.value.add(messageId)
	if (wasCollapsed) {
		collapsedReasoning.value.delete(messageId)
	} else {
		collapsedReasoning.value.add(messageId)
	}
}

function isReasoningCollapsed(messageId: string) {
	return !manuallyToggledReasoning.value.has(messageId) || collapsedReasoning.value.has(messageId)
}

function toggleToolDetails(toolId: string) {
	if (expandedToolDetails.value.has(toolId)) {
		expandedToolDetails.value.delete(toolId)
	} else {
		expandedToolDetails.value.add(toolId)
	}
}

function isToolDetailsExpanded(toolId: string) {
	return expandedToolDetails.value.has(toolId)
}

// Get attached images from a message's files
function getAttachedImages(message: ChatMessage) {
	const files = message.files || []
	return files.filter((f: any) => (f.content_type || '').startsWith('image/'))
}

// promptMentionsToRefs moved to ~/utils/mentions (imported below) — the share
// view renders the same prompts and must resolve their mentions identically.

// Image preview modal
const imagePreviewModalRef = ref<InstanceType<typeof ImagePreviewModal> | null>(null)

// ---------------------------------------------------------------------------
// The moment of folding. A run folds when its final message completes, which
// removes everything above the answer in one frame. Measured on a long run:
// - answer off screen (the turn is pinned, the reader never scrolled): it
//   comes up right under the question — fine, nothing to hold;
// - answer on screen (the reader followed it down): the browser's own scroll
//   anchoring keeps most of it in place, but once the page is shorter than the
//   reader's scroll position the answer jumps up by what cannot be absorbed
//   (about 170px in the measurement), and Safari has no scroll anchoring.
// So when the answer was on screen, keep its first line where it was (by
// scrolling, unless the turn pin owns the scroll), and slide the remainder up
// over 220ms instead of jumping. A report opened already finished, or folding
// for any other reason than its run finishing here, is left alone.
// ---------------------------------------------------------------------------
const FOLD_SETTLE_MS = 220
// Runs already folded when the transcript loaded are not "folding now".
let foldedRunsSeen: Set<string> | null = null
watch(completionsLoaded, (loaded) => {
	foldedRunsSeen = loaded ? new Set(runActivities.value.keys()) : null
}, { immediate: true, flush: 'sync' })
watch(
	() => [...runActivities.value.keys()].join(','),
	(keyList) => {
		const keys = keyList ? keyList.split(',') : []
		const previous = foldedRunsSeen
		if (previous === null) return
		foldedRunsSeen = new Set(keys)
		const container = scrollContainer.value
		if (!container || typeof window === 'undefined') return
		const view = container.getBoundingClientRect()
		for (const id of keys) {
			if (previous.has(id)) continue
			const fold = runActivities.value.get(id)
			const firstAnswerId = fold?.answerIds?.[0] ?? fold?.finalBlockId
			const el = firstAnswerId ? container.querySelector(`[data-block-id="${CSS.escape(String(firstAnswerId))}"]`) as HTMLElement | null : null
			if (!el) continue
			const rect = el.getBoundingClientRect()
			if (rect.top >= view.bottom || rect.bottom <= view.top) continue
			const before = rect.top
			nextTick(() => {
				if (!el.isConnected) return
				let drift = el.getBoundingClientRect().top - before
				if (Math.abs(drift) < 1) return
				if (pinnedId.value === null) {
					container.scrollTop += drift
					lastScrollTop = container.scrollTop
					drift = el.getBoundingClientRect().top - before
				}
				if (Math.abs(drift) < 1) return
				if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return
				const content = (el.closest('.assistant-content') as HTMLElement | null) || el
				content.animate(
					[{ transform: `translateY(${-drift}px)` }, { transform: 'translateY(0)' }],
					{ duration: FOLD_SETTLE_MS, easing: 'cubic-bezier(0.2, 0, 0, 1)' },
				)
			})
		}
	},
	{ flush: 'pre' },
)

function openImagePreview(file: any) {
	imagePreviewModalRef.value?.open(file)
}

function scrollToMessage(messageId: string, stepId?: string) {
	const container = scrollContainer.value
	if (!container) return
	// If a stepId is provided, try to scroll to the specific tool execution block first
	if (stepId) {
		const stepEl = container.querySelector(`[data-step-id="${stepId}"]`) as HTMLElement
		if (stepEl) {
			stepEl.scrollIntoView({ behavior: 'smooth', block: 'center' })
			return
		}
	}
	const el = container.querySelector(`[data-message-id="${messageId}"]`) as HTMLElement
	if (el) {
		el.scrollIntoView({ behavior: 'smooth', block: 'center' })
	}
}

// Measure after Vue commits, then follow once per paint. Re-check intent at
// execution time so an upward gesture wins over a queued follow request.
function scrollToBottom({ force = false }: { force?: boolean } = {}) {
  if (force) forceNextScroll = true
  if (scrollRAF !== null || typeof window === 'undefined') return
  nextTick(() => {
    if (scrollRAF !== null) return
    scrollRAF = window.requestAnimationFrame(() => {
      scrollRAF = null
      const forced = forceNextScroll
      forceNextScroll = false
      if (!forced && !isFollowing.value) return
      const container = scrollContainer.value
      if (!container) return
      const target = Math.max(0, container.scrollHeight - container.clientHeight)
      if (Math.abs(target - container.scrollTop) > AT_BOTTOM_EPS) container.scrollTop = target
      lastScrollTop = container.scrollTop
    })
  })
}

// Whether an upward wheel gesture that started at `target` is consumed before
// it reaches the transcript container. Wheel events bubble from nested
// scrollers (wide tables, code blocks, the thinking panel), so the gesture only
// belongs to the conversation if no element between the target and the
// container takes it: one that can still scroll up, or one that blocks scroll
// chaining (overscroll-behavior contain/none) even at its top.
function nestedScrollerOwnsUpwardWheel(target: EventTarget | null, container: HTMLElement): boolean {
  let el = target instanceof Element ? target : null
  while (el && el !== container) {
    if (el instanceof HTMLElement) {
      const style = window.getComputedStyle(el)
      const scrollsY = /^(auto|scroll|overlay)$/.test(style.overflowY) && el.scrollHeight > el.clientHeight + 1
      if (scrollsY) {
        if (el.scrollTop > 0) return true
        if (style.overscrollBehaviorY === 'contain' || style.overscrollBehaviorY === 'none') return true
      }
    }
    el = el.parentElement
  }
  return false
}

// Upward wheel over the conversation releases following at once — before the
// scroll event lands, so a queued pin (including a forced one) can't pull the
// reader back down in the same frame. onScroll still applies the position rule
// as a fallback for scrollbar drags, keyboard and touch.
function onFollowWheel(event: WheelEvent) {
  if (event.deltaY !== 0) endPinHold()
  if (event.deltaY >= 0) return
  const container = scrollContainer.value
  if (!container || nestedScrollerOwnsUpwardWheel(event.target, container)) return
  isFollowing.value = false
  forceNextScroll = false
}

// Opening or closing a block in the conversation (the generated code, a saved
// query's values, thinking) keeps the view where the reader clicked: without
// this, a reader at the bottom is followed down to the end of what opened.
// Scrolling back to the bottom, or the jump pill, resumes following.
function onTranscriptToggleClick(event: MouseEvent) {
  const target = event.target instanceof Element ? event.target : null
  if (!target?.closest('[aria-expanded]')) return
  isFollowing.value = false
  forceNextScroll = false
}

// Intentional scroll: initial load, the user sending/steering a message, the
// jump pill. Re-engages following.
function forceScrollToBottom() {
  endPinHold()
  pinMinHeightPx.value = 0
  isFollowing.value = true
  scrollToBottom({ force: true })
}

// Background scroll: new tokens/blocks, a timeline reload, a reflow. Only
// pins when the reader is already following; never moves a reader who has
// scrolled away.
function followScrollToBottom() {
  if (!isFollowing.value || pinnedId.value !== null) return
  scrollToBottom()
}

// Token events and deferred child layout share the same pending frame.
function scheduleFollowScroll() {
  updatePinSpacer()
  followScrollToBottom()
}

// Layout offset of `el` within the scroll content, ignoring any in-flight
// translate (the turn-enter animation) so the pin lands where it settles.
function offsetInContainer(el: Element, container: HTMLElement): number {
  const transform = getComputedStyle(el).transform
  const shift = transform && transform !== 'none' ? new DOMMatrix(transform).m42 : 0
  return el.getBoundingClientRect().top - shift - container.getBoundingClientRect().top + container.scrollTop
}

// Bottom of the real transcript content (last message), in scroll coordinates.
function contentEndIn(container: HTMLElement): number | null {
  const items = transcriptContent.value?.querySelectorAll('li[data-message-id]')
  const last = items && items.length ? items[items.length - 1] : null
  return last ? offsetInContainer(last, container) + (last as HTMLElement).offsetHeight : null
}

function updateContentBelow() {
  const container = scrollContainer.value
  if (!container) return
  const end = contentEndIn(container)
  hasContentBelow.value = end !== null && end - container.scrollTop > container.clientHeight + AT_BOTTOM_EPS
}

// While a turn is held, the transcript is at least tall enough for that turn
// to stay pinOffsetPx below the top of the view, and the view follows the turn.
// Otherwise the floor stays put until the reader scrolls, and then only ever
// shrinks, to the least that keeps the current position valid (plus slack),
// so it never parks the reader in blank space and never jumps the view.
function updatePinSpacer(trim = false, anchor = true) {
  const container = scrollContainer.value
  const content = transcriptContent.value
  if (!container || !content) return
  const contentTop = offsetInContainer(content, container)
  const padBottom = parseFloat(getComputedStyle(container).paddingBottom) || 0
  const el = pinnedId.value && pinScrolled ? container.querySelector(`[data-scroll-key="${CSS.escape(pinnedId.value)}"]`) : null
  if (el) {
    const target = offsetInContainer(el, container) - pinOffsetPx
    const floor = Math.ceil(target + container.clientHeight - padBottom - contentTop + PIN_SLACK_PX)
    if (floor > pinMinHeightPx.value) {
      pinMinHeightPx.value = floor
      content.style.minHeight = `${floor}px` // now, so the anchor below isn't clamped
    }
    // Anchor to the turn, not to a scroll offset: content above it (a chart
    // re-rendering, the previous answer reloading) can change height after
    // the pin, which would slide the prompt out of view into the blank floor.
    if (anchor && pinScrollRAF === null && Math.abs(container.scrollTop - target) > 2) {
      container.scrollTop = target
      lastScrollTop = container.scrollTop
    }
  } else if (trim && pinMinHeightPx.value > 0) {
    const needed = Math.ceil(container.scrollTop + container.clientHeight - padBottom - contentTop + PIN_SLACK_PX)
    pinMinHeightPx.value = Math.max(0, Math.min(pinMinHeightPx.value, needed))
  }
  updateContentBelow()
}

function cancelPinScroll() {
  if (pinScrollRAF !== null && typeof window !== 'undefined') window.cancelAnimationFrame(pinScrollRAF)
  pinScrollRAF = null
}

// Eased scroll (ease-out cubic). Instant under reduced motion.
function animateScrollTo(container: HTMLElement, target: number) {
  cancelPinScroll()
  const max = Math.max(0, container.scrollHeight - container.clientHeight)
  const to = Math.min(max, Math.max(0, target))
  const from = container.scrollTop
  const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  if (reduce || Math.abs(to - from) < 2) {
    container.scrollTop = to
    lastScrollTop = container.scrollTop
    return
  }
  const startedAt = performance.now()
  const step = (now: number) => {
    const t = Math.min(1, (now - startedAt) / PIN_SCROLL_MS)
    container.scrollTop = from + (to - from) * (1 - Math.pow(1 - t, 3))
    lastScrollTop = container.scrollTop
    pinScrollRAF = t < 1 ? window.requestAnimationFrame(step) : null
  }
  pinScrollRAF = window.requestAnimationFrame(step)
}

// The user just sent `messageId`. Its answer streams in below it without the
// view chasing the bottom. Every submission moves the prompt near the top.
function pinTurnToTop(messageId: string) {
  // The server replaces optimistic IDs on reload, but preserves _render_key.
  // Use that same stable identity for both the DOM and the scroll hold.
  const message = messages.value.find(m => String(m.id) === String(messageId))
  const scrollKey = String(message?._render_key || messageId)
  pinnedId.value = scrollKey
  pinScrolled = false
  isFollowing.value = false
  forceNextScroll = false
  if (typeof window === 'undefined') return
  nextTick(() => window.requestAnimationFrame(() => {
    const container = scrollContainer.value
    const el = container?.querySelector(`[data-scroll-key="${CSS.escape(scrollKey)}"]`) as HTMLElement | null
    if (!container || !el || pinnedId.value !== scrollKey) return
    const top = offsetInContainer(el, container)
    // Keep the preceding answer's footer fully visible above the new prompt.
    let previous = el.previousElementSibling
    let footer: Element | null = null
    while (previous && !footer) {
      footer = previous.querySelector('[data-completion-footer]')
      previous = previous.previousElementSibling
    }
    const footerTop = footer ? offsetInContainer(footer, container) : null
    const topGap = footerTop === null ? PIN_TOP_GAP_PX : Math.max(PIN_TOP_GAP_PX, top - footerTop + 12)
    pinOffsetPx = topGap
    pinScrolled = true
    // Size the floor only: anchoring here would snap the view to the turn in
    // one frame, and the eased scroll below would have nothing left to do.
    updatePinSpacer(false, false)
    // Start the ease now, before the pin watch's first frame, so the watch
    // sees a scroll in flight and holds off anchoring until it lands.
    animateScrollTo(container, offsetInContainer(el, container) - pinOffsetPx)
    startPinWatch()
  }))
}

function startPinWatch() {
  if (pinWatchRAF !== null || typeof window === 'undefined') return
  const tick = () => {
    if (!pinScrolled || pinnedId.value === null) { pinWatchRAF = null; return }
    updatePinSpacer()
    pinWatchRAF = window.requestAnimationFrame(tick)
  }
  pinWatchRAF = window.requestAnimationFrame(tick)
}

function stopPinWatch() {
  if (pinWatchRAF !== null && typeof window !== 'undefined') window.cancelAnimationFrame(pinWatchRAF)
  pinWatchRAF = null
}

// The reader took over (wheel/touch) or asked for the bottom: stop holding.
function endPinHold() {
  if (pinnedId.value === null) return
  pinnedId.value = null
  pinScrolled = false
  cancelPinScroll()
  stopPinWatch()
  updatePinSpacer()
  // Resume following only if the reader is genuinely at the bottom already;
  // otherwise a late layout change (feedback row, title) would move them.
  const container = scrollContainer.value
  if (container) isFollowing.value = container.scrollHeight - container.scrollTop - container.clientHeight <= AT_BOTTOM_EPS
}

watch([scrollContainer, transcriptContent], ([container, content]) => {
  transcriptResizeObserver?.disconnect()
  transcriptResizeObserver = null
  if (!container || !content || typeof ResizeObserver === 'undefined') return
  transcriptResizeObserver = new ResizeObserver(scheduleFollowScroll)
  transcriptResizeObserver.observe(container)
  transcriptResizeObserver.observe(content)
}, { flush: 'post' })

function jumpToLatest() {
  forceScrollToBottom()
}

// Land at the bottom once, then keep catching up with content that mounts
// late — but as background follow-scrolls, so a reader who has already
// started scrolling up keeps their place. (Forcing every catch-up re-engaged
// following and yanked them back down ~650ms after load.)
function scheduleInitialScroll() {
    forceScrollToBottom()
    for (const delay of [80, 160, 320, 640]) setTimeout(followScrollToBottom, delay)
}

// Resolve which completion block a tool.* streaming event targets.
// Concurrent multi-tool dispatch keys every tool event by block_id, so two
// tools streaming at once each land on their own card. Legacy events (older
// backends, kickoff path) carry no block_id and fall back to the last block —
// the pre-concurrency behavior.
function resolveToolEventBlock(sysMessage: any, payload: any) {
	const blocks = sysMessage?.completion_blocks
	if (!blocks?.length) return undefined
	if (payload?.block_id) {
		const match = blocks.find((b: any) => String(b.id) === String(payload.block_id))
		if (match) return match
	}
	if (payload?.tool_execution_id) {
		const match = blocks.find((b: any) => b.tool_execution?.id === payload.tool_execution_id)
		if (match) return match
	}
	return blocks[blocks.length - 1]
}

// create_data visualization refinements seen on this page, by tool execution.
// A block.upsert can carry a snapshot of the tool execution taken before the
// refinement (the background persist), and would otherwise undo it.
const vizRefinedByTe = new Map<string, any>()

function applyVizRefinement(te: any, payload: any) {
	const rj = { ...(te.result_json || {}) }
	delete rj.viz_pending
	if (payload.refined && payload.data_model) {
		rj.data_model = payload.data_model
		if (payload.view) rj.view = payload.view
		if (te.created_step) te.created_step = { ...te.created_step, data_model: payload.data_model }
		if (Array.isArray(te.created_visualizations) && te.created_visualizations[0] && payload.view) {
			te.created_visualizations = [{ ...te.created_visualizations[0], view: payload.view }, ...te.created_visualizations.slice(1)]
		}
	}
	te.result_json = rj
}

function reapplyVizRefinement(te: any) {
	const payload = te?.id ? vizRefinedByTe.get(String(te.id)) : null
	if (payload) applyVizRefinement(te, payload)
}

async function handleStreamingEvent(eventType: string | null, payload: any, sysMessageIndex: number, opts: { ownStream?: boolean } = {}) {
	// ownStream: this event came from the prompt THIS viewer just sent (default),
	// vs. the watcher attaching to a run started elsewhere (another tab, another
	// user, a scheduled run). Artifact creations only take over the pane for
	// the viewer's own runs.
	const ownStream = opts.ownStream !== false
	// Artifact state must converge even when transcript blocks have not arrived
	// (or were replaced during reconnect). It is not a chat-block side effect.
	if (eventType === 'tool.finished' && payload.status === 'success' &&
		(payload.tool_name === 'create_artifact' || payload.tool_name === 'edit_artifact')) {
		hasArtifacts.value = true
		const artifactId = payload.result_json?.artifact_id
		// Retain the target while the frame is unmounted (e.g. Summary is open).
		if (ownStream && artifactId) requestedArtifactId.value = artifactId
		window.dispatchEvent(new CustomEvent('artifact:created', {
			detail: { report_id, artifact_id: artifactId, select: ownStream }
		}))
		void checkHasArtifacts()
	}
	// The agent changed an artifact's publish state, sharing or schedule: the
	// pane's Publish / Share controls re-read it.
	if (eventType === 'tool.finished' && payload.status === 'success' && payload.tool_name === 'artifact_settings' &&
		(payload.result_json?.changed || []).length) {
		window.dispatchEvent(new CustomEvent('artifact:settings-changed', {
			detail: { report_id, artifact_id: payload.result_json?.artifact_id }
		}))
	}
	// A document the viewer's own run just wrote opens in the side pane, the
	// way a new dashboard does — otherwise it sits behind an "Open document"
	// click. Runs started elsewhere only refresh the list, never take over.
	// Also when the tool reports a failure: a revision nobody can receive is saved.
	if (eventType === 'tool.finished' && BROADCAST_TOOLS.includes(payload.tool_name)) {
		announceBroadcastChanged(payload.result_json?.broadcast_id)
	}
	if (eventType === 'tool.finished' && payload.status === 'success' && payload.tool_name === 'create_doc') {
		const docId = payload.result_json?.doc_id
		if (docId) {
			hasArtifacts.value = true
			if (ownStream) requestedArtifactId.value = docId
			window.dispatchEvent(new CustomEvent('artifact:created', {
				detail: { report_id, artifact_id: docId, select: ownStream }
			}))
			if (ownStream) void handleOpenArtifact({ artifactId: docId })
			void checkHasArtifacts()
		}
	}
	// The server titled the report from the prompt (it fires seconds after
	// send, while the run is still going). Report-scoped, not tied to a chat
	// message, so it is handled before the sysMessage guard below.
	if (eventType === 'report.title.updated') {
		const newTitle = typeof payload?.title === 'string' ? payload.title.trim() : ''
		const sameReport = !payload?.report_id || String(payload.report_id) === String(report_id)
		if (newTitle && sameReport && report.value && report.value.title !== newTitle) {
			// Patching report.value drives the header input (ReportHeader watches
			// it and types the title in) and the browser tab via useHead.
			report.value = { ...report.value, title: newTitle }
			// And the sidebar list in layouts/default.vue, which already listens
			// for this. `generated: true` tells it to play the reveal animation
			// rather than swapping the text silently, as a manual rename does.
			try {
				window.dispatchEvent(new CustomEvent('report:updated', {
					detail: { id: report_id, title: newTitle, generated: true }
				}))
			} catch {}
		}
		return
	}
	if (!eventType || sysMessageIndex === -1) return

	if (!messages.value[sysMessageIndex]) return

	const sysMessage = messages.value[sysMessageIndex]

	switch (eventType) {
		case 'completion.started':
			// Update system message status
			sysMessage.status = 'in_progress'
			// Stash backend system completion id for stop-generation (sigkill)
			if (payload && payload.system_completion_id) {
				sysMessage.system_completion_id = payload.system_completion_id
				currentOfficeJsCompletionId.value = payload.system_completion_id
			}
			// Stamp the resolved model so the assistant avatar's LLM badge shows
			// live. The optimistic placeholder is created with model=undefined when
			// Auto/the router is selected (model_id=null); without this the badge
			// only appeared after a full reload.
			if (payload && payload.model && !sysMessage.model) {
				sysMessage.model = payload.model
			}
			// PII: the backend echoes the (display-redacted) prompt here. Patch the
			// optimistic user bubble in place so redaction is visible live, without
			// waiting for a reload. The user message is pushed immediately before the
			// system placeholder this event targets, so it sits at sysMessageIndex - 1.
			if (payload && typeof payload.user_prompt === 'string') {
				const userMessage = messages.value[sysMessageIndex - 1]
				if (userMessage && userMessage.role === 'user' && userMessage.prompt) {
					userMessage.prompt.content = payload.user_prompt
				}
			}
			break

		case 'completion.steering.applied':
			// The agent picked up steering message(s): flip their badge from
			// "Steered" to the applied state so the user sees the ack.
			// The ack also carries the step that picked them up, so the bubble
			// moves above that step live, not only after a reload.
			for (const sid of (payload?.ids || [])) {
				const sm = messages.value.find(m => String(m.id) === String(sid))
				if (sm) {
					sm.steering_applied = true
					if (typeof payload?.loop_index === 'number') sm.steering_loop_index = payload.loop_index
					if (payload?.applied_at) sm.steering_applied_at = payload.applied_at
				}
			}
			break

		case 'instructions.context':
			// Track which instructions were loaded (context build or tool calls)
			if (!sysMessage._loaded_instructions) sysMessage._loaded_instructions = []
			for (const inst of (payload?.instructions || [])) {
				if (inst?.id && !sysMessage._loaded_instructions.some((i: any) => i.id === inst.id)) {
					sysMessage._loaded_instructions.push({ ...inst, source: payload.source || 'context_build' })
				}
			}
			break

		case 'completion.effort':
			sysMessage.prompt = { ...(sysMessage.prompt || {}), reasoning_effort: payload.reasoning_effort }
			break

		case 'completion.language':
			sysMessage.prompt = { ...(sysMessage.prompt || {}), response_locale: payload.locale }
			break

		case 'completion.follow_ups':
			// Suggested follow-up questions (web sessions, org setting on).
			// Delivered live in-stream; also persisted on the completion so a
			// reload rehydrates them via loadCompletions.
			if (payload && Array.isArray(payload.questions)) {
				;(sysMessage as any).follow_ups = payload.questions
			}
			break

		case 'instructions.suggest.started':
			// Flip a flag so <KnowledgeGroup> renders immediately in a loading
			// state, even before the first harness block arrives.
			;(sysMessage as any)._harness_running = true
			break

		case 'instructions.suggest.partial':
			break
		case 'instructions.suggest.finished':
			;(sysMessage as any)._harness_running = false
			break

		case 'block.upsert':
			// Add or update a completion block
			if (payload.block) {
				const block = payload.block
				syncRoutedModel(sysMessage, block.tool_execution)
				if (!sysMessage.completion_blocks) {
					sysMessage.completion_blocks = []
				}

				// Find existing block or insert in-order by block_index (avoid resorting array)
				const existingIndex = sysMessage.completion_blocks.findIndex(b => b.id === block.id)
				if (existingIndex >= 0) {
					// Update existing block in place. Preserve any locally-populated
					// tool_execution placeholder (from the kickoff stream's decision.partial
					// handler) when the incoming payload doesn't carry a real one yet —
					// the early sync upsert after decision.final serializes tool_execution
					// as null because the bg INSERT hasn't landed, and a blind
					// Object.assign would wipe the args/name we already painted.
					const existing = sysMessage.completion_blocks[existingIndex]
					const incomingHasTE = block.tool_execution && (block.tool_execution as any).id
					const merged = { ...block }
					if (!incomingHasTE && existing.tool_execution) {
						delete (merged as any).tool_execution
					}
					// A mid-run upsert replaces the whole tool_execution object: keep an
					// approval this client already received while the tool still waits on it.
					const prevTE = existing.tool_execution as any
					const nextTE = (merged as any).tool_execution
					if (incomingHasTE) keepPendingApproval(prevTE, nextTE)
					adoptBuiltinToolName(nextTE, nextTE?.confirmation)
					// Same for the output a running tool has streamed so far
					// (run_in_sandbox): only this client holds it until the result lands.
					if (incomingHasTE && prevTE?.live_output && nextTE && !nextTE.live_output &&
						String(prevTE.id) === String(nextTE.id) && isToolRunning(nextTE.status)) {
						nextTE.live_output = prevTE.live_output
						if (!nextTE.progress_stage) nextTE.progress_stage = prevTE.progress_stage
					}
					// ... and for where a run_in_sandbox call said it runs (its first
					// progress event), which the stored row gets only with the result.
					if (incomingHasTE && prevTE?.sandbox_target && nextTE && !nextTE.sandbox_target &&
						String(prevTE.id) === String(nextTE.id)) {
						nextTE.sandbox_target = prevTE.sandbox_target
					}
					Object.assign(existing, merged)
					reapplyVizRefinement(existing.tool_execution)
				} else {
					adoptBuiltinToolName(block.tool_execution as any, (block.tool_execution as any)?.confirmation)
					// Stamp client arrival time (naive-UTC, matching server
					// timestamps): a skeleton upsert can arrive before its
					// started_at/created_at — without a fallback the steering
					// interleave briefly treats the new block as older than
					// the steer, then the bubble jumps once real times land.
					;(block as any)._client_arrived_at = new Date().toISOString().replace('Z', '')
					let insertPos = sysMessage.completion_blocks.length
					for (let i = 0; i < sysMessage.completion_blocks.length; i++) {
						const bi = sysMessage.completion_blocks[i]
						if ((bi?.block_index ?? Number.MAX_SAFE_INTEGER) > (block?.block_index ?? Number.MAX_SAFE_INTEGER)) {
							insertPos = i
							break
						}
					}
					sysMessage.completion_blocks.splice(insertPos, 0, block)
					reapplyVizRefinement(block.tool_execution)
				}
			}
			break

		case 'block.delta.text':
			// Update text snapshot for a specific block (full overwrite)
			// Mutate in-place to avoid triggering full array reactivity
			if (payload.block_id && payload.field && payload.text) {
				const block = sysMessage.completion_blocks?.find(b => b.id === payload.block_id)
				if (block) {
					if (payload.field === 'content') {
						block.content = payload.text
					} else if (payload.field === 'reasoning') {
						block.reasoning = payload.text
						if (!block.plan_decision) block.plan_decision = {}
						block.plan_decision.reasoning = payload.text
						// Auto-scroll reasoning box
						nextTick(() => scrollReasoningToBottom(payload.block_id))
					}
				}
			}
			break

		case 'block.delta.token':
			// Handle individual token streaming for real-time typing effect
			// Mutate in-place to avoid triggering full array reactivity on every token
			if (payload.block_id && payload.field && payload.token) {
				const block = sysMessage.completion_blocks?.find(b => b.id === payload.block_id)
				if (block) {
					const t = String(payload.token || '')
					if (payload.field === 'content') {
						block.content = (block.content || '') + t
					} else if (payload.field === 'reasoning') {
						block.reasoning = (block.reasoning || '') + t
						if (!block.plan_decision) block.plan_decision = {}
						block.plan_decision.reasoning = (block.plan_decision.reasoning || '') + t
						// Auto-scroll reasoning box
						nextTick(() => scrollReasoningToBottom(payload.block_id))
					}
				}
			}
			break

		case 'block.delta.text.complete':
			// Field finalization marker — no action needed, MarkdownRender handles it via :final
			break

		case 'block.delta.artifact':
			// Handle artifact changes (for progressive updates)
			if (payload.change && payload.change.type === 'step') {
				const block = sysMessage.completion_blocks?.find(b => b.tool_execution?.created_step_id === payload.change.step_id)
				if (block && block.tool_execution) {
					block.status = 'in_progress'
					// Merge streamed data_model fields into tool_execution.result_json for live UI updates
					const fields = payload.change.fields || {}
					if (fields.data_model) {
						block.tool_execution.result_json = block.tool_execution.result_json || {}
						const rj: any = block.tool_execution.result_json
						rj.data_model = { ...(rj.data_model || {}), ...fields.data_model }
						if (Array.isArray(fields.data_model.columns)) {
							const existing = new Map<string, any>((rj.data_model.columns || []).map((c: any) => [c.generated_column_name, c]))
							for (const col of fields.data_model.columns) existing.set(col.generated_column_name, col)
							rj.data_model.columns = Array.from(existing.values())
						}
					}
				}
			}
			break

		case 'tool.started':
			// Update block to show tool execution started
			if (payload.tool_name) {
				// Find the most recent block and update it
				const lastBlock = resolveToolEventBlock(sysMessage, payload)
				// Fuzzy fallback protection: when the payload carries no precise
				// block/tool_execution id, the resolver returns "most recent
				// block-ish" — with several calls of the SAME tool in one turn
				// (multi-edit runs) that can be the PREVIOUS call's block, and the
				// reset below would wipe its landed result back to a loading
				// card. A block whose result already reads success is never a
				// legitimate fuzzy target for a fresh start.
				const preciselyTargeted = !!(
					(payload.block_id && lastBlock && String(lastBlock.id) === String(payload.block_id)) ||
					(payload.tool_execution_id && lastBlock?.tool_execution?.id === payload.tool_execution_id)
				)
				if (lastBlock && !preciselyTargeted && lastBlock.tool_execution?.result_json?.success === true) {
					break
				}
				if (lastBlock) {
					if (!lastBlock.tool_execution) {
						lastBlock.tool_execution = {
							id: payload.tool_execution_id || `temp-${Date.now()}`,
							tool_name: payload.tool_name,
							status: 'running'
						}
					}
					// Reset result_json for fresh run to avoid stale shared references
					lastBlock.tool_execution.result_json = {}
					if (payload.backgroundable) {
						// "Run in background" posts to the row: swap a placeholder id
						// for the real one now, not at tool.finished.
						const realId = payload.tool_execution_id
						const curId = String(lastBlock.tool_execution.id || '')
						if (typeof realId === 'string' && /^[0-9a-f-]{36}$/i.test(realId) && (curId.startsWith('temp-') || curId.startsWith('kickoff-'))) {
							lastBlock.tool_execution.id = realId
						}
						;(lastBlock.tool_execution as any).backgroundable = true
						;(lastBlock.tool_execution as any).started_at ||= new Date().toISOString()
					}
					// Every tool card may read its inputs while running (e.g. the
					// search query). The per-tool branches below may still override.
					if (payload.arguments && !(lastBlock.tool_execution as any).arguments_json) {
						;(lastBlock.tool_execution as any).arguments_json = payload.arguments
					}
					// For describe_tables, stash the query so the UI can show it
					try {
						if (payload.tool_name === 'describe_tables' && payload.arguments) {
							const q = payload.arguments.query
							const qStr = Array.isArray(q) ? q.join(', ') : (typeof q === 'string' ? q : (q ? JSON.stringify(q) : 'tables'))
							;(lastBlock.tool_execution.result_json as any).search_query = q
							lastBlock.tool_execution.result_summary = `Searching ${qStr}…`
						}
						if (payload.tool_name === 'read_resources' && payload.arguments) {
							const q = payload.arguments.query
							const qStr = Array.isArray(q) ? q.join(', ') : (typeof q === 'string' ? q : (q ? JSON.stringify(q) : 'resources'))
							;(lastBlock.tool_execution.result_json as any).search_query = q
							lastBlock.tool_execution.result_summary = `Searching ${qStr}…`
						}
						if (payload.tool_name === 'describe_entity' && payload.arguments) {
							const nameOrId = payload.arguments.name_or_id || 'entity'
							;(lastBlock.tool_execution as any).arguments_json = payload.arguments
							lastBlock.tool_execution.result_summary = `Loading from catalog: "${nameOrId}"…`
						}
						if (payload.tool_name === 'create_artifact' && payload.arguments) {
							;(lastBlock.tool_execution as any).arguments_json = payload.arguments
							;(lastBlock.tool_execution as any).report_id = report_id
							const modeLabel = payload.arguments.mode === 'slides' ? 'presentation' : 'dashboard'
							lastBlock.tool_execution.result_summary = `Creating ${modeLabel}: "${payload.arguments.title || 'Untitled'}"…`
						}
						if (payload.tool_name === 'edit_artifact' && payload.arguments) {
							;(lastBlock.tool_execution as any).arguments_json = payload.arguments
						}
						if (payload.tool_name === 'inspect_data' && payload.arguments) {
							;(lastBlock.tool_execution as any).arguments_json = payload.arguments
						}
						if ((payload.tool_name === 'execute_mcp' || payload.tool_name === 'search_mcps' || payload.tool_name === 'search_tools' || payload.tool_name === 'call_tool' || payload.tool_name?.startsWith('mcp__')) && payload.arguments) {
							;(lastBlock.tool_execution as any).arguments_json = payload.arguments
						}
						if ((payload.tool_name === 'create_instruction' || payload.tool_name === 'edit_instruction') && payload.arguments) {
							;(lastBlock.tool_execution as any).arguments_json = payload.arguments
						}
						if (payload.tool_name === 'search_instructions' && payload.arguments) {
							;(lastBlock.tool_execution as any).arguments_json = payload.arguments
							const q = payload.arguments.query
							const qStr = Array.isArray(q) ? q.join(', ') : (typeof q === 'string' ? q : (q ? JSON.stringify(q) : 'instructions'))
							;(lastBlock.tool_execution.result_json as any).search_query = q
							lastBlock.tool_execution.result_summary = `Searching instructions for ${qStr}…`
						}
						if ((payload.tool_name === 'create_prompt' || payload.tool_name === 'edit_prompt') && payload.arguments) {
							;(lastBlock.tool_execution as any).arguments_json = payload.arguments
						}
						if ((payload.tool_name === 'search_prompts' || payload.tool_name === 'search_saved_queries') && payload.arguments) {
							;(lastBlock.tool_execution as any).arguments_json = payload.arguments
						}
						if (payload.tool_name === 'clarify' && payload.arguments) {
							;(lastBlock.tool_execution as any).arguments_json = payload.arguments
						}
					} catch {}
					lastBlock.status = 'in_progress'
				}
			}
			break

		case 'tool.progress':
			// Update tool execution progress on the latest block (best-effort) and stream data model deltas
			if (payload.tool_name) {
				const lastBlock = resolveToolEventBlock(sysMessage, payload)
				if (lastBlock) {
					if (!lastBlock.tool_execution) {
						lastBlock.tool_execution = {
							id: payload.tool_execution_id || `temp-${Date.now()}`,
							tool_name: payload.tool_name,
							status: 'running'
						}
					} else {
						lastBlock.tool_execution.status = 'running'
					}

					// Best-effort cancel of a running Office.js execution in the taskpane
					// (sigkill or timeout path from the backend tool).
					const cancelAction = payload.payload?.excel_action
					if (cancelAction && cancelAction.type === 'cancelOfficeJs' && isExcel.value) {
						try {
							window.parent.postMessage({
								type: 'cancelOfficeJs',
								data: JSON.stringify(cancelAction)
							}, window.location.origin)
						} catch (e) {
							console.warn('Failed to forward cancelOfficeJs to Excel taskpane:', e)
						}
					}

					// Record progress stage for tool-specific UIs
					// A liveness heartbeat (backgroundable tools) carries no stage.
					if (payload.payload && !payload.payload.heartbeat && lastBlock.tool_execution) {
						;(lastBlock.tool_execution as any).progress_stage = payload.payload.stage || null
						// The approval keepalive re-sends the card. tool.confirmation is
						// sent once, so a client that missed it (reconnect, reload, or the
						// event landing on another block) drew "Waiting for your approval"
						// with no buttons until the call timed out. Never re-open a card
						// the user already answered here, or hang one on a finished tool.
						const keepaliveCard = payload.payload.confirmation
						const keepaliveTe = lastBlock.tool_execution as any
						if (keepaliveCard?.confirmation_id &&
							['awaiting_confirmation', 'awaiting_approval'].includes(payload.payload.stage) &&
							!['success', 'error', 'stopped'].includes(keepaliveTe.status) &&
							!isConfirmationAnswered(keepaliveCard.confirmation_id) &&
							keepaliveTe.confirmation?.confirmation_id !== keepaliveCard.confirmation_id) {
							adoptBuiltinToolName(keepaliveTe, keepaliveCard)
							keepaliveTe.confirmation = keepaliveCard
						}
						// Capture icon for read_resources submit_search stage if provided
						if (payload.tool_name === 'read_resources' && payload.payload.stage === 'submit_search' && payload.payload.icon) {
							lastBlock.tool_execution.result_json = lastBlock.tool_execution.result_json || {}
							;(lastBlock.tool_execution.result_json as any).icon = payload.payload.icon
						}
						// Capture connection_name for execute_mcp when resolved
						if (payload.tool_name === 'execute_mcp' && payload.payload.stage === 'connection_resolved' && payload.payload.connection_name) {
							lastBlock.tool_execution.result_json = lastBlock.tool_execution.result_json || {}
                            Object.assign(lastBlock.tool_execution.result_json, {
                                connection_name: payload.payload.connection_name,
                                connection_type: payload.payload.connection_type,
                                execution_target: payload.payload.execution_target,
                            })
						}
						// Capture the 'auto' policy verdict for execute_mcp so MCPTool can show it.
						// Stored on the tool_execution (not result_json) so the final
						// tool.finished payload doesn't overwrite it.
						if (payload.tool_name === 'execute_mcp' && payload.payload.stage === 'auto_policy_decided') {
							;(lastBlock.tool_execution as any).auto_policy = {
								approved: !!payload.payload.approved,
								reason: payload.payload.reason || '',
								// Who decided (mode, read-only rule, judge…), for the card's label.
								decided_by: payload.payload.decided_by || null
							}
						}

						// run_in_sandbox: its first progress event says where it will run,
						// so the block can show it while the run is still going.
						if (payload.tool_name === 'run_in_sandbox' && payload.payload.environment) {
							;(lastBlock.tool_execution as any).sandbox_target = {
								environment: payload.payload.environment,
								network_policy: payload.payload.network_policy || null
							}
						}

						// create_demo_dataset: per-table generation progress for its card
						if (payload.tool_name === 'create_demo_dataset' && Array.isArray(payload.payload.tables)) {
							;(lastBlock.tool_execution as any).demo_progress = {
								done: payload.payload.done || 0,
								total: payload.payload.total || 0,
								tables: payload.payload.tables,
								agents: Array.isArray(payload.payload.agents) ? payload.payload.agents : null,
							}
						}

						// Capture code, attempt, and errors for create_data / inspect_data
						if ((payload.tool_name === 'create_data' || payload.tool_name === 'inspect_data') && payload.payload) {
							const p = payload.payload
							const te = lastBlock.tool_execution as any
							// Stream generated code from code_generated stage
							if (p.stage === 'generated_code' && p.code) {
								te.progress_code = p.code
							}
							// Track current attempt number
							if (typeof p.attempt === 'number') {
								te.progress_attempt = p.attempt
							}
							// A query waiting for a free slot on its connection (the
							// connection is at its concurrent-query limit).
							te.progress_slot = p.stage === 'waiting_for_slot'
								? { connection_name: p.connection_name || null, running: p.running ?? null, limit: p.limit ?? null, queued_ahead: p.queued_ahead ?? null }
								: null
							// The generated code is asking a language model about many
							// values (llm.decide / classify / extract ...): live counts.
							if (p.stage === 'llm') {
								te.progress_llm = { done: p.done ?? 0, total: p.total ?? 0, cached: p.cached ?? 0, model: p.model || null, op: p.op || null }
							} else if (p.stage === 'retry' || p.stage === 'generated_code') {
								te.progress_llm = null
							}
							// On retry, capture the error that triggered it
							if (p.stage === 'retry') {
								te.progress_errors = te.progress_errors || []
								// The error was already emitted via stdout before the retry event
							}
						}
					}

          // Progressive data model updates for create_widget tool
          if ((payload.tool_name === 'create_widget') && payload.payload) {
						const p = payload.payload
						// Ensure result_json.data_model structure exists
						lastBlock.tool_execution.result_json = lastBlock.tool_execution.result_json || {}
						const rj = lastBlock.tool_execution.result_json as any
						rj.data_model = rj.data_model || { type: null, columns: [], series: [] }

						if (p.stage === 'data_model_type_determined' && p.data_model_type) {
							rj.data_model.type = p.data_model_type
						}
						if (p.stage === 'column_added' && p.column) {
							const exists = (rj.data_model.columns || []).some((c: any) => c.generated_column_name === p.column.generated_column_name)
							if (!exists) {
								rj.data_model.columns.push(p.column)
							}
						}
						if (p.stage === 'series_configured' && Array.isArray(p.series)) {
							rj.data_model.series = p.series
						}
						if (p.stage === 'widget_creation_needed' && p.data_model) {
							rj.data_model = { ...rj.data_model, ...p.data_model }
						}
					}

					// Progressive visualization updates for create_data tool
					if (payload.tool_name === 'create_data' && payload.payload?.stage === 'visualization_inferred') {
						const p = payload.payload
						;(lastBlock.tool_execution as any).progress_visualization = {
							chart_type: p.chart_type,
							series: p.series || [],
							group_by: p.group_by
						}
					}
					// Visualization error for create_data tool
					if (payload.tool_name === 'create_data' && payload.payload?.stage === 'visualization_error') {
						;(lastBlock.tool_execution as any).progress_visualization_error = payload.payload.error
					}

					// Live progress for run_eval — case-by-case status updates
					if (payload.tool_name === 'run_eval' && payload.payload && typeof payload.payload.kind === 'string' && payload.payload.kind.indexOf('eval.') === 0) {
						const te: any = lastBlock.tool_execution
						te.eval_progress = te.eval_progress || {
							run_id: null,
							total: 0,
							finished: 0,
							passed: 0,
							failed: 0,
							status: '',
							cases: [],
						}
						const ep = te.eval_progress
						const p = payload.payload
						if (p.kind === 'eval.run_started') {
							ep.run_id = p.run_id || null
							ep.total = typeof p.total === 'number' ? p.total : (Array.isArray(p.case_ids) ? p.case_ids.length : 0)
							ep.status = 'in_progress'
							// Seed per-case rows so the list renders before any case finishes.
							const ids: string[] = Array.isArray(p.case_ids) ? p.case_ids : []
							const names: string[] = Array.isArray(p.case_names) ? p.case_names : []
							ep.cases = ids.map((cid: string, i: number) => ({
								case_id: cid,
								case_name: names[i] || '',
								status: 'init',
							}))
						} else if (p.kind === 'eval.case_started') {
							const row = ep.cases.find((c: any) => c.case_id === p.case_id)
							if (row) row.status = 'in_progress'
							else ep.cases.push({ case_id: p.case_id, case_name: p.case_name || '', status: 'in_progress' })
						} else if (p.kind === 'eval.case_finished') {
							const row = ep.cases.find((c: any) => c.case_id === p.case_id)
							if (row) {
								row.status = evalOutcome(p)
								row.failure_reason = p.failure_reason || null
							} else {
								ep.cases.push({ case_id: p.case_id, case_name: p.case_name || '', status: evalOutcome(p), failure_reason: p.failure_reason || null })
							}
							if (typeof p.passed_so_far === 'number') ep.passed = p.passed_so_far
							if (typeof p.failed_so_far === 'number') ep.failed = p.failed_so_far
							if (typeof p.errors_so_far === 'number') ep.errors = p.errors_so_far
							if (typeof p.unchecked_so_far === 'number') ep.unchecked = p.unchecked_so_far
							if (typeof p.finished_so_far === 'number') ep.finished = p.finished_so_far
						} else if (p.kind === 'eval.run_finished') {
							ep.status = p.status || 'success'
							if (typeof p.passed === 'number') ep.passed = p.passed
							if (typeof p.failed === 'number') ep.failed = p.failed
							if (typeof p.errors === 'number') ep.errors = p.errors
							if (typeof p.unchecked === 'number') ep.unchecked = p.unchecked
							if (typeof p.finished === 'number') ep.finished = p.finished
						}
					}

					// Progressive instruction drafts for suggest_instructions tool
					if (payload.tool_name === 'suggest_instructions' && payload.payload) {
						const p = payload.payload
						if (p.stage === 'instruction_added' && p.instruction) {
							lastBlock.tool_execution.result_json = lastBlock.tool_execution.result_json || {}
							const rj: any = lastBlock.tool_execution.result_json
							rj.drafts = Array.isArray(rj.drafts) ? rj.drafts : []
							const draft = { text: String(p.instruction.text || ''), category: p.instruction.category || null }
							if (draft.text) {
								rj.drafts.push(draft)
								lastBlock.status = 'in_progress'
							}
						}
					}

					// Visualizations resolved for create_artifact / edit_artifact
					if ((payload.tool_name === 'create_artifact' || payload.tool_name === 'edit_artifact') && payload.payload) {
						if (payload.payload.stage === 'visualizations_resolved' && Array.isArray(payload.payload.visualizations)) {
							;(lastBlock.tool_execution as any).progress_visualizations = payload.payload.visualizations
						}
					}

					// Progressive slide tracking for create_artifact tool
					if (payload.tool_name === 'create_artifact' && payload.payload) {
						const p = payload.payload
						// Artifact created with pending status - notify frontend
						if (p.stage === 'artifact_created' && p.artifact_id) {
							;(lastBlock.tool_execution as any).pending_artifact_id = p.artifact_id
							// Dispatch event so ArtifactFrame can show the pending artifact
							hasArtifacts.value = true
							try {
								window.dispatchEvent(new CustomEvent('artifact:created', {
									detail: {
										report_id: report_id,
										artifact_id: p.artifact_id,
										status: 'pending',
										select: ownStream
									}
								}))
							} catch {}
						}
						// Track generating progress
						if (p.stage === 'generating') {
							;(lastBlock.tool_execution as any).progress_stage = 'generating'
							;(lastBlock.tool_execution as any).progress_payload = { chars: p.chars }
						}
						// Track slides as they're generated
						if (p.stage === 'slide_generated') {
							;(lastBlock.tool_execution as any).progress_stage = 'generating_slides'
							const slides = (lastBlock.tool_execution as any).progress_slides || []
							// Mark previous slides as done
							for (let i = 0; i < slides.length; i++) {
								slides[i].status = 'done'
							}
							// Add new slide as generating
							while (slides.length <= p.slide_index) {
								slides.push({ status: slides.length === p.slide_index ? 'generating' : 'done' })
							}
							;(lastBlock.tool_execution as any).progress_slides = slides
						}
						// Store artifact info from arguments
						if (p.title) {
							lastBlock.tool_execution.arguments_json = lastBlock.tool_execution.arguments_json || {}
							;(lastBlock.tool_execution.arguments_json as any).title = p.title
						}
					}

					lastBlock.status = 'in_progress'
				}
			}
			break

		case 'tool.stdout':
			// Capture stdout messages (errors, execution logs) for create_data / inspect_data
			if (payload.tool_name) {
				const lastBlock = resolveToolEventBlock(sysMessage, payload)
				if (lastBlock?.tool_execution) {
					const te = lastBlock.tool_execution as any
					te.progress_stdout = te.progress_stdout || []
					const msg = typeof payload.payload === 'string' ? payload.payload : (payload.payload?.message || '')
					if (msg) {
						te.progress_stdout.push(msg)
					}
					// run_in_sandbox streams its process output as {stream, text}
					// chunks. Kept as the tail of each stream: the block shows it
					// while the run works and the result replaces it at the end.
					const chunk = payload.payload
					if (chunk && typeof chunk === 'object' && typeof chunk.text === 'string' && (chunk.stream === 'stdout' || chunk.stream === 'stderr')) {
						const live = te.live_output || { stdout: '', stderr: '' }
						const next = live[chunk.stream] + chunk.text
						te.live_output = { ...live, [chunk.stream]: next.length > LIVE_OUTPUT_MAX_CHARS ? next.slice(-LIVE_OUTPUT_MAX_CHARS) : next }
					}
				}
			}
			break

		case 'tool.confirmation':
			// Confirmation request from create_artifact / edit_artifact
			if (payload.tool_name) {
				const lastBlock = resolveToolEventBlock(sysMessage, payload)
				if (lastBlock) {
					// The confirmation can arrive before the block has a tool_execution
					// (same race tool.started / tool.progress cover). Dropping it left the
					// run waiting on a card that never rendered.
					// resolveToolEventBlock falls back to the last block when no id
					// matches. Only build the placeholder on the block the event
					// names (or, for an event with no block id, a block still in
					// progress), and never hang the approval on a tool that already
					// finished: both would draw a card (and a spinner) on an
					// unrelated row.
					const te = lastBlock.tool_execution as any
					const namesBlock = payload.block_id
						? String(lastBlock.id) === String(payload.block_id)
						: lastBlock.status === 'in_progress'
					if (!te && namesBlock) {
						lastBlock.tool_execution = {
							id: payload.tool_execution_id || `temp-${Date.now()}`,
							tool_name: payload.tool_name,
							status: 'running'
						}
					}
					const target = lastBlock.tool_execution as any
					if (target && !['success', 'error', 'stopped'].includes(target.status)) {
						// A built-in reached through search (call_tool) streams as
						// call_tool; the agent runs the tool itself, and its card is
						// the one that shows what is being approved (rows to delete,
						// branding to change). Left as call_tool, the block drew the
						// generic "Allow once / Always allow" prompt with none of it.
						adoptBuiltinToolName(target, payload.payload)
						target.confirmation = payload.payload
						target.progress_stage = 'awaiting_confirmation'
					}
				}
			}
			break

		case 'tool.partial':
			// Streamed partial output for tools
			if (payload.tool_name) {
				const lastBlock = resolveToolEventBlock(sysMessage, payload)
				if (lastBlock) {
					if (!lastBlock.tool_execution) {
						lastBlock.tool_execution = {
							id: payload.tool_execution_id || `temp-${Date.now()}`,
							tool_name: payload.tool_name,
							status: 'running'
						}
					}
					const fullAnswer = (payload.payload && typeof payload.payload.answer === 'string') ? payload.payload.answer : null
					const delta = (payload.payload && typeof payload.payload.delta === 'string') ? payload.payload.delta : null
					lastBlock.tool_execution.result_json = lastBlock.tool_execution.result_json || {}
					const rj: any = lastBlock.tool_execution.result_json
					if (fullAnswer !== null) {
						// Replace with accumulated answer (preferred)
						rj.answer = fullAnswer
						lastBlock.status = 'in_progress'
					} else if (delta) {
						// Backward-compatibility: append streaming delta
						rj.answer = (rj.answer || '') + delta
						lastBlock.status = 'in_progress'
					}
					// Forward Office.js execution (code runs + acked table writes)
					// to the Excel taskpane. Both action types carry id +
					// completion_id and are answered with an officeJsResult.
					const excelAction = payload.payload?.excel_action
					if (excelAction && (excelAction.type === 'runOfficeJs' || excelAction.type === 'applyToExcel') && isExcel.value) {
						try {
							window.parent.postMessage({
								type: excelAction.type,
								data: JSON.stringify(excelAction)
							}, window.location.origin)
						} catch (e) {
							console.warn('Failed to forward ' + excelAction.type + ' to Excel taskpane:', e)
						}
						if (excelAction.type === 'runOfficeJs' && lastBlock.tool_execution) {
							lastBlock.tool_execution.arguments_json = lastBlock.tool_execution.arguments_json || {}
							const aj: any = lastBlock.tool_execution.arguments_json
							if (excelAction.code && !aj.code) aj.code = excelAction.code
							if (excelAction.description && !aj.description) aj.description = excelAction.description
						}
					}
				}
			}
			break

		case 'widget.created':
			// No-op for now; this is displayed in the report UI elsewhere
			break

		case 'data_model.completed':
			// No-op; step/widget UIs will reflect final data model. Avoid logging unknown.
			break

		case 'tool.finished':
			// Update tool execution status
			if (payload.tool_name && payload.status) {
				// Prefer precise targeting when identifiers are available
				const blocks = sysMessage.completion_blocks || []
				let blockWithTool = blocks.find(b => (payload.block_id && b.id === payload.block_id)) 
					|| blocks.find(b => (payload.tool_execution_id && b.tool_execution?.id === payload.tool_execution_id))
					// Fallback: choose the most recent running/in-progress block for this tool
					|| [...blocks].reverse().find(b => 
						b.tool_execution?.tool_name === payload.tool_name && 
						(b.tool_execution?.status === 'running' || b.status === 'in_progress')
					)
					// Last fallback: most recent block with matching tool name
					|| [...blocks].reverse().find(b => b.tool_execution?.tool_name === payload.tool_name)

				if (blockWithTool?.tool_execution) {
					// Replace the synthetic kickoff-/temp- id with the real DB UUID once
					// the backend reports it — the form submit endpoint needs the real id.
					const realId = payload.tool_execution_id
					const looksLikeUuid = typeof realId === 'string' && /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/.test(realId)
					if (looksLikeUuid && typeof blockWithTool.tool_execution.id === 'string' &&
						(blockWithTool.tool_execution.id.startsWith('kickoff-') || blockWithTool.tool_execution.id.startsWith('temp-'))) {
						blockWithTool.tool_execution.id = realId
					}
					blockWithTool.tool_execution.status = payload.status
					blockWithTool.status = payload.status === 'success' ? 'success' : payload.status === 'stopped' ? 'stopped' : payload.status === 'background' ? 'completed' : 'error'
					if (payload.status === 'background') {
						// Detached: the step keeps running; ToolJobStrip polls it.
						;(blockWithTool.tool_execution as any).background_at = payload.background_at || new Date().toISOString()
						;(blockWithTool.tool_execution as any).backgroundable = true
					}
					if (payload.result_summary) {
						blockWithTool.tool_execution.result_summary = payload.result_summary
					}
					if (payload.result_json) {
						blockWithTool.tool_execution.result_json = payload.result_json
						syncRoutedModel(sysMessage, { tool_name: payload.tool_name, result_json: payload.result_json })
					}
					if (payload.duration_ms !== undefined) {
						blockWithTool.tool_execution.duration_ms = payload.duration_ms
					}
					if (payload.sub_timings_json) {
						;(blockWithTool.tool_execution as any).sub_timings_json = payload.sub_timings_json
					}
					if (payload.created_widget_id) {
						blockWithTool.tool_execution.created_widget_id = payload.created_widget_id
					}
					if (payload.created_step_id) {
						blockWithTool.tool_execution.created_step_id = payload.created_step_id
					}
					// Populate created_visualizations from the IDs sent by backend
					if (payload.created_visualization_ids && Array.isArray(payload.created_visualization_ids) && payload.created_visualization_ids.length > 0) {
						blockWithTool.tool_execution.created_visualizations = payload.created_visualization_ids.map((id: string) => ({ id }))
					}
					// If the dashboard was created successfully, open the dashboard pane
					if (payload.tool_name === 'create_dashboard' && payload.status === 'success') {
						if (!isSplitScreen.value) toggleSplitScreen()
					}
					// If the artifact was created successfully, mark all slides as done and dispatch event
					if (payload.tool_name === 'create_artifact' && payload.status === 'success') {
						// Mark all slides as done
						const slides = (blockWithTool.tool_execution as any).progress_slides || []
						for (const slide of slides) {
							slide.status = 'done'
						}
					}
					// write_to_excel now dispatches applyToExcel on tool.partial and
					// awaits the taskpane's ack (see the tool.partial handler above),
					// so there is nothing to forward at tool.finished anymore.
				}
			}
			break

		case 'visualization.refined': {
			// create_data's background visualization inference landed (or gave
			// up): swap in the refined data_model/view and clear `viz_pending`,
			// so a figure waiting on it draws and a result card re-renders. The
			// payload is remembered: a later block.upsert carrying an older
			// snapshot of this tool execution must not undo it.
			if (payload.tool_execution_id) vizRefinedByTe.set(String(payload.tool_execution_id), payload)
			const blocks = sysMessage.completion_blocks || []
			const blk = blocks.find((b: any) => payload.tool_execution_id && b.tool_execution?.id === payload.tool_execution_id)
				|| blocks.find((b: any) => payload.step_id && b.tool_execution?.created_step_id === payload.step_id)
			if (blk?.tool_execution) applyVizRefinement(blk.tool_execution, payload)
			if (payload.refined && typeof window !== 'undefined') {
				window.dispatchEvent(new CustomEvent('visualization:refined', { detail: {
					tool_execution_id: payload.tool_execution_id,
					step_id: payload.step_id,
					visualization_id: payload.visualization_id,
					data_model: payload.data_model,
					view: payload.view,
				} }))
			}
			break
		}

		case 'decision.partial':
		case 'decision.final':
			// Update plan decision information
			// Note: decision.final events may only contain analysis_complete/final_answer without reasoning/assistant
			if (payload.reasoning || payload.assistant || payload.final_answer !== undefined || payload.analysis_complete !== undefined) {
				const lastBlock = sysMessage.completion_blocks?.[sysMessage.completion_blocks.length - 1]
				if (lastBlock) {
					if (!lastBlock.plan_decision) {
						lastBlock.plan_decision = {}
					}
					if (payload.reasoning) {
						lastBlock.plan_decision.reasoning = payload.reasoning
					}
					if (payload.assistant) {
						lastBlock.plan_decision.assistant = payload.assistant
					}
					if (payload.final_answer) {
						lastBlock.plan_decision.final_answer = payload.final_answer
					}
					if (eventType === 'decision.final') {
						lastBlock.plan_decision.analysis_complete = payload.analysis_complete ?? true
					}
				}
			}
			// Tool kickoff: the planner emits action.name on ToolUseStart (~1s before
			// tool.started fires). Paint a placeholder tool_execution so the widget
			// renders immediately; the second decision.partial after ToolUseComplete
			// brings full args, and tool.started later flips status to running.
			if (payload.action?.name) {
				const lastBlock = sysMessage.completion_blocks?.[sysMessage.completion_blocks.length - 1]
				if (lastBlock) {
					const args = payload.action.arguments || {}
					const hasArgs = args && Object.keys(args).length > 0
					if (!lastBlock.tool_execution) {
						lastBlock.tool_execution = {
							id: `kickoff-${lastBlock.id}`,
							tool_name: payload.action.name,
							status: 'running',
							arguments_json: hasArgs ? args : undefined,
						} as any
					} else if (hasArgs) {
						;(lastBlock.tool_execution as any).arguments_json = args
					}
				}
			}
			break

		case 'context.compacting':
			// The agent is folding history synchronously before its next
			// request — show it, so a pause in the stream has an explanation.
			compactingNow.value = true
			break

		case 'context.compacted':
			compactingNow.value = false
			// A synchronous attempt that moved nothing just clears the row.
			if (payload?.status && payload.status !== 'compacted') break
			// Rolling context compaction ran: move the watermark-anchored
			// divider and refresh the usage popover (compacted counter +
			// context bar) without waiting for a reload.
			applyCompactionResult(payload)
			promptBoxRef.value?.refreshContextEstimate?.(true)
			break

		case 'completion.finished':
			compactingNow.value = false
			const completionStatus = (payload && typeof payload.status === 'string') ? payload.status : null
			// A turn that launched sub-agents ends while they run: pick the wave up now.
			loadSubAgents().catch(() => {})
			// Measure the run here: the server's total_duration_ms isn't stamped
			// yet at this point (see clientRunMs), so without this the footer
			// would show nothing until the next load.
			{
				const key = runKey(sysMessage)
				const startedAt = parseServerTimestamp(sysMessage.created_at)
				if (startedAt !== null && !clientRunMs.value.has(key)) {
					clientRunMs.value.set(key, Date.now() - startedAt)
				}
			}
			if (completionStatus) {
				if (sysMessage.status !== 'error' && sysMessage.status !== 'stopped') {
					sysMessage.status = completionStatus as any
				} else if (completionStatus === 'error') {
					sysMessage.status = 'error' as any
				}
				if (completionStatus === 'error') {
					const errPayload = payload?.error || {}
					const errMsg: string = (typeof errPayload === 'string' ? errPayload : null)
						|| piiBlockedMessage(errPayload)
						|| errPayload.message
						|| (errPayload.summary && errPayload.provider_message ? `${errPayload.summary}: ${errPayload.provider_message}` : (errPayload.summary || errPayload.provider_message))
						|| sysMessage.error_message
						|| ''
					if (errMsg) sysMessage.error_message = errMsg
					if (!sysMessage.completion_blocks?.some((b: any) => b.status === 'error')) {
						sysMessage.completion_blocks = sysMessage.completion_blocks || []
						sysMessage.completion_blocks.push({ id: `error-${Date.now()}`, block_index: 999, status: 'error', content: sysMessage.error_message || '' })
					}
				}
				// NOTE: do NOT flip isStreaming here. The knowledge harness continues
				// streaming SSE events (block.upsert/tool.*) after completion.finished
				// fires. Flipping isStreaming=false early opens a race window where
				// polling/refetch paths can wipe messages.value mid-stream. [DONE] is
				// the single source of truth for end-of-stream. Thumbs-up and
				// stop→submit UI should gate on sysMessage.status, not isStreaming.
			}
			// Unblock the prompt box so the user can submit new prompts while
			// the knowledge harness continues in the background.
			isCompletionInProgress.value = false
			// Note: loadReport and refreshContextEstimate are called after [DONE] to avoid blocking
			break

		case 'completion.error':
			// Dedicated error event; ensure UI flips to error state and capture the message
			sysMessage.status = 'error'
			isCompletionInProgress.value = false
			if (payload?.error) {
				const msg = typeof payload.error === 'string' ? payload.error : (payload.error.message || '')
				if (msg) sysMessage.error_message = String(msg)
				if (!sysMessage.completion_blocks?.some((b: any) => b.status === 'error')) {
					sysMessage.completion_blocks = sysMessage.completion_blocks || []
					sysMessage.completion_blocks.push({ id: `error-${Date.now()}`, block_index: 999, status: 'error', content: sysMessage.error_message })
				}
			}
			break

		case 'planner.retry':
			// Loop-level rescue: the run hit an internal error and is retrying
			// from its latest context (reason 'loop_error'). Surface it inline so
			// the user sees recovery instead of a silent stall. Other retry
			// reasons (invalid planner output) stay quiet — they're routine.
			try {
				if (payload?.reason === 'loop_error') {
					sysMessage.retry_notices = sysMessage.retry_notices || []
					sysMessage.retry_notices.push({
						attempt: Number(payload.attempt || sysMessage.retry_notices.length + 1),
						max_attempts: payload.max_attempts ? Number(payload.max_attempts) : undefined,
						message: payload.message ? String(payload.message) : undefined,
					})
				}
			} catch (e) {
				console.warn('planner.retry handler failed', e)
			}
			break

		case 'llm.error':
			try {
				const err = payload || {}
				const summary = String(err.summary || `${err.provider || 'LLM provider'} call failed`)
				const providerMessage = String(err.provider_message || '')
				if (!sysMessage.error_message) {
					sysMessage.error_message = piiBlockedMessage(err) || (providerMessage
						? (summary && summary !== providerMessage ? `${summary}: ${providerMessage}` : providerMessage)
						: summary)
				}
			} catch (e) {
				console.warn('llm.error handler failed', e)
			}
			break

		case 'llm.fallback':
			// Informational, not an error: the run continues on a substitute
			// model from the org's fallback order. The switch itself renders as
			// an inline route_model block (block.upsert) at the point it
			// happened; here we only update the avatar badge to the model that
			// actually serves and clear any error captured from the failed
			// attempt — the run is healthy again.
			try {
				const fb = payload || {}
				if (fb.to_model_id) sysMessage.model = String(fb.to_model_id)
				sysMessage.error_message = undefined
			} catch (e) {
				console.warn('llm.fallback handler failed', e)
			}
			break

		default:
			// Handle unknown events gracefully
			break
	}
}

// Live refresh for inbound webhook events: when a webhook-tagged completion is
// inserted/updated server-side (event entry created, 👀 → ✅), refresh the
// timeline. Guarded on `webhook_id` so a user's own messages never trigger it.
// Cross-tab / server-side changes to the open report (webhook runs, queued
// prompts dispatched, steering from another tab) used to arrive over an
// unauthenticated report WebSocket whose per-worker connection registry
// dropped events on multi-worker deployments. The DB-backed activity stream
// replaces it: any conversation change bumps the report's activity signature,
// the layout's stream delivers it here, and we reload the timeline — then
// attach to the new run's watch stream if one started.
let _webhookReloadTimer: any = null
const { activityFor: _activityForReport } = useReportActivity()
watch(() => _activityForReport(String(report_id)), (now, was) => {
	if (!now || !was) return
	const changed = now.state !== was.state || now.last_activity_at !== was.last_activity_at
	// This tab's own kickoff stream already covers its own run's events.
	if (!changed || isStreaming.value) return
	if (_webhookReloadTimer) clearTimeout(_webhookReloadTimer)
	_webhookReloadTimer = setTimeout(async () => {
		await loadCompletions({ skipEstimate: true })
		if (!isStreaming.value) {
			const inProgress = getLastInProgressSystem()
			if (inProgress) startWatchStream(String(inProgress.id))
		}
	}, 400)
}, { deep: true })

// A report-scoped file upload/removal writes a silent session event on the
// server. Reload the timeline so the event strip appears (debounced; skipped
// mid-stream — it'll be picked up by the reload that follows the run). We do
// NOT depend on the websocket for this.
let _filesChangedTimer: any = null
function onReportFilesChanged() {
	if (_filesChangedTimer) clearTimeout(_filesChangedTimer)
	_filesChangedTimer = setTimeout(() => {
		if (isStreaming.value) return
		loadCompletions({ skipEstimate: true })
	}, 500)
}

let completionLoadGeneration = 0
async function loadCompletions({ skipEstimate = false } = {}) {
	const generation = ++completionLoadGeneration
	try {
		const { data, error } = await useMyFetch(`/reports/${report_id}/completions?limit=${pageLimit}`)
		// A refresh may have started before a new prompt. Its snapshot cannot
		// replace optimistic messages or newer streamed blocks. The owning
		// stream reloads canonical rows once it finishes.
		if (generation !== completionLoadGeneration || currentController) return
		const response = data.value as any
		if (error?.value || !response) {
			// useMyFetch resolves with { error } instead of throwing on the client.
			// A transient failure must not fall through as an empty response — that
			// would wipe the rendered transcript (and reset the pagination cursor).
			console.error('Error loading completions:', error?.value)
			// The conversation is owner-only. A viewer who only has the dashboard
			// (a shared artifact) can open this page but not its transcript — send
			// them to the surface they do have instead of retrying into an empty
			// workspace. Covers stale links: share notifications sent before the
			// link pointed at /r/{id}, and bookmarks.
			const status = (error?.value as any)?.statusCode || (error?.value as any)?.status
			if (status === 403) {
				// The backend stays the authority on who may read a transcript
				// (owner, full admin, project collaborator) — the page doesn't
				// re-derive that rule, it just honours the refusal.
				if (requestedDashboardId.value) {
					editRefused.value = true
					return
				}
				redirectingToViewer.value = true
				navigateTo(`/r/${report_id}`, { replace: true })
				return
			}
			if (messages.value.length === 0 && initialLoadRetries < 3) {
				initialLoadRetries++
				window.setTimeout(() => loadCompletions({ skipEstimate: true }), 1000 * initialLoadRetries)
			}
			return
		}
		const list = response?.completions || []
		// Older pages the reader already scrolled into (via
		// loadPreviousCompletions). A refresh returns only the latest page;
		// replacing the transcript with it would delete everything above the
		// viewport and jump the reader. Keep the messages older than the first
		// one the fresh page overlaps, and keep their pagination cursor.
		const freshIds = new Set(list.map((c: any) => String(c.id)))
		const overlapIdx = messages.value.findIndex(m => freshIds.has(String(m.id)) || freshIds.has(String((m as any).system_completion_id)))
		// A steering/fan-in row can be the first canonical overlap while the
		// preceding turn still has client ids. Replace that whole optimistic
		// pair, rather than preserving it as supposedly older history.
		const overlapStart = overlapIdx > 0 && String(messages.value[overlapIdx]?.id).startsWith('system-')
			&& String(messages.value[overlapIdx - 1]?.id).startsWith('user-') ? overlapIdx - 1 : overlapIdx
		const olderKept = overlapStart > 0 ? messages.value.slice(0, overlapStart) : []
		const freshMessages = list.map((c: any) => {
			// Override status if sigkill timestamp exists - this means it was stopped
			let status = c.status as ChatStatus
			if (c.sigkill && status === 'in_progress') {
				status = 'stopped'
			}
			
			const blocks = c.completion_blocks?.map((b: any) => ({
				id: b.id,
				seq: b.seq,
				block_index: b.block_index,
				loop_index: b.loop_index,
				phase: b.phase,
				title: b.title,
				icon: b.icon,
				status: b.status,
				content: b.content,
				reasoning: b.reasoning,
				plan_decision: b.plan_decision,
				tool_execution: b.tool_execution ? {
					id: b.tool_execution.id,
					tool_name: b.tool_execution.tool_name,
					tool_action: b.tool_execution.tool_action,
					status: (status === 'stopped' && b.tool_execution.status === 'running') ? 'stopped' : b.tool_execution.status,
					result_summary: b.tool_execution.result_summary,
					result_json: b.tool_execution.result_json,
					arguments_json: b.tool_execution.arguments_json,
					duration_ms: b.tool_execution.duration_ms,
					// Split of duration_ms (codegen, its reasoning, execution) for the thought label
					sub_timings_json: b.tool_execution.sub_timings_json,
					created_widget_id: b.tool_execution.created_widget_id,
					created_step_id: b.tool_execution.created_step_id,
					created_widget: b.tool_execution.created_widget,
					created_step: b.tool_execution.created_step,
					// Real visualization rows (id, status, view): without them the card
					// starts from a synthetic viz and refetches the query to find them.
					created_visualizations: b.tool_execution.created_visualizations,
					// Agents this call referenced, with their resolved icon_token —
					// the data tools' source icon comes from here.
					data_sources: b.tool_execution.data_sources,
					// Background runs (ToolJobStrip): the strip's clock, chip and poll.
					started_at: b.tool_execution.started_at,
					completed_at: b.tool_execution.completed_at,
					backgroundable: b.tool_execution.backgroundable,
					background_at: b.tool_execution.background_at,
					background_reason: b.tool_execution.background_reason,
					progress_json: b.tool_execution.progress_json,
					// A call paused for approval: without these a reload drops the card.
					review_state: b.tool_execution.review_state,
					confirmation: b.tool_execution.confirmation,
					progress_stage: b.tool_execution.progress_stage
				} : undefined
			})) || []

			// Auto-collapse reasoning for blocks that have content or tool execution
			for (const b of blocks) {
				if ((b.content || b.tool_execution) && !manuallyToggledReasoning.value.has(b.id)) {
					collapsedReasoning.value.add(b.id)
				}
			}
			
			return {
				id: c.id,
				role: c.role as ChatRole,
				status: status,
				model: c.model,
				prompt: c.prompt,
				completion: c.completion,
				completion_blocks: blocks,
				created_at: c.created_at,
				total_duration_ms: c.total_duration_ms ?? null,
				sigkill: c.sigkill,
				feedback_score: c.feedback_score,
				instruction_suggestions: c.instruction_suggestions,
				follow_ups: c.follow_ups || null,
				knowledge_harness_build: c.knowledge_harness_build || null,
				_loaded_instructions: c.loaded_instructions || undefined,
				files: c.files || [],
				// Marker rows (context compaction divider)
				message_type: c.message_type || null,
				// Fork summary fields
				is_fork_summary: c.is_fork_summary,
				source_report_id: c.source_report_id,
				fork_asset_refs: c.fork_asset_refs,
				// Scheduled prompt tag
				scheduled_prompt_id: c.scheduled_prompt_id || null,
				// 'steering' for messages injected into a running completion
				message_type: c.message_type || null,
				parent_id: c.parent_id || null,
				steering_applied_at: c.steering_applied_at || null,
				steering_loop_index: c.steering_loop_index ?? null,
				// Webhook / machine event entry fields
				external_platform: c.external_platform || null,
				webhook_id: c.webhook_id || null,
				trigger_source: c.trigger_source || null,
			}
		})
		// Placeholders created by the kickoff stream use client ids; the reload
		// swaps them for server ids. Keep the placeholder's key so the <li> (and
		// every tool card inside it) is patched in place instead of remounted —
		// a remount re-runs each card's mount-time fetches and flashes the UI.
		for (const old of messages.value) {
			const oldId = String(old.id)
			if (!oldId.startsWith('system-')) continue
			const cid = (old as any).system_completion_id
			const idx = cid ? freshMessages.findIndex((f: any) => String(f.id) === String(cid)) : -1
			if (idx < 0) continue
			freshMessages[idx]._render_key = old._render_key || oldId
			const oldPos = messages.value.indexOf(old)
			const prevOld = messages.value[oldPos - 1]
			const prevFresh = freshMessages[idx - 1]
			if (prevOld?.role === 'user' && String(prevOld.id).startsWith('user-') && prevFresh?.role === 'user') {
				prevFresh._render_key = prevOld._render_key || String(prevOld.id)
			}
		}
		for (const f of freshMessages) {
			if (f._render_key) continue
			const prev = messages.value.find(m => m._render_key && String(m.id) === String(f.id))
			if (prev) f._render_key = prev._render_key
		}
		// A snapshot read just before the tool asked must not take down a card
		// the watch stream has delivered since.
		keepPendingApprovals(messages.value, freshMessages)
		adoptPendingTools(freshMessages)
		messages.value = olderKept.length ? [...olderKept, ...freshMessages] : freshMessages
		pinDispatchedQueuedPrompts()
		// Update cursors (unless older pages are kept — their cursor still applies)
		if (!olderKept.length) {
			hasMore.value = !!response?.has_more
			cursorBefore.value = response?.next_before || null
		}
		// Place the compaction boundary from server state
		compactionWatermarkId.value = response?.compaction?.covers_until_completion_id || null
		if (response?.compaction?.covers_until_completion_id) applyCompactionResult(response.compaction)
		clearBoundaries.value = Array.isArray(response?.compaction?.clear_boundaries) ? response.compaction.clear_boundaries : []
        await nextTick()
        followScrollToBottom()
		if (!skipEstimate) {
			await promptBoxRef.value?.refreshContextEstimate?.()
		}
		await enrichForkedQueries()
		// Auto-expand the latest scheduled completion
		const lastScheduledUser = [...messages.value].reverse().find(m => m.scheduled_prompt_id && m.role === 'user')
		if (lastScheduledUser) {
			expandedScheduledIds.value.add(lastScheduledUser.id)
		}
	} catch (e) {
		console.error('Error loading completions:', e)
	} finally {
		completionsLoaded.value = true
	}
	// Lazily hydrate step data for whatever tool cards are already on screen
	await nextTick()
	observeStepContainers()
	// If the first page doesn't fill the viewport the container can't scroll, so
	// the top trigger would never fire — top up until scrollable or exhausted.
	if (hasMore.value) {
		const c = scrollContainer.value
		if (c && c.scrollHeight <= c.clientHeight) loadPreviousCompletions()
	}
}

// === Lazy step-data hydration ===
// The completions list embeds only a small PREVIEW of each step's result rows
// (see serializers/completion_v2.py) so the card paints instantly without the
// payload scaling with stored data. When a result is marked `truncated`, we
// fetch the complete set on demand — per widget card as it scrolls into view —
// via GET /api/steps/{id}, cache by step_id, and patch created_step.data back
// in reactively so every tool component (ToolWidgetPreview, DescribeEntityTool,
// WriteCsvTool, …) upgrades from preview to full unchanged. Small or
// live-streamed results already carry all their rows and are never fetched.
const stepDataCache = new Map<string, Promise<any>>()
let stepObserver: IntersectionObserver | null = null

function findToolExecutionByStepId(stepId: string): any | null {
	for (const m of messages.value) {
		for (const b of ((m as any).completion_blocks || [])) {
			const te = b.tool_execution
			if (!te) continue
			if (te.created_step?.id === stepId || te.created_step_id === stepId) return te
		}
	}
	return null
}

function stepNeedsFull(te: any): boolean {
	// Only the capped preview shipped inline — fetch the rest. Full/small and
	// live-streamed results have no `truncated` marker and need no request.
	return !!te?.created_step?.data?.truncated
}

function hydrateStepData(stepId: string) {
	if (!stepId || stepDataCache.has(stepId)) return
	const te = findToolExecutionByStepId(stepId)
	if (!te || !stepNeedsFull(te)) return
	const p = (async () => {
		try {
			const { data } = await useMyFetch(`/api/steps/${stepId}`)
			const step = data.value as any
			const rows = step?.data ?? {}
			const target = findToolExecutionByStepId(stepId)
			if (target) {
				if (target.created_step) target.created_step = { ...target.created_step, data: rows }
				if (target.created_widget?.last_step) {
					target.created_widget = {
						...target.created_widget,
						last_step: { ...target.created_widget.last_step, data: rows },
					}
				}
			}
			return rows
		} catch (e) {
			stepDataCache.delete(stepId) // allow a later retry
			return null
		}
	})()
	stepDataCache.set(stepId, p)
}

function observeStepContainers() {
	if (typeof IntersectionObserver === 'undefined' || typeof document === 'undefined') return
	if (!stepObserver) {
		stepObserver = new IntersectionObserver((entries) => {
			for (const entry of entries) {
				if (!entry.isIntersecting) continue
				const el = entry.target as HTMLElement
				const stepId = el.getAttribute('data-step-id')
				if (stepId) hydrateStepData(stepId)
				stepObserver?.unobserve(el)
			}
		}, { rootMargin: '300px' })
	}
	document.querySelectorAll<HTMLElement>('.tool-execution-container[data-step-id]').forEach((el) => {
		const id = el.getAttribute('data-step-id')
		if (id && !stepDataCache.has(id)) stepObserver!.observe(el)
	})
}

// Load previous page (older completions) and prepend while preserving scroll anchor
let loadMoreFailures = 0
let loadMoreTopUpTimer: number | null = null

// While the viewport sits at the very top no further scroll events fire, so an
// attempt that failed (transient 5xx/network) or prepended nothing would strand
// the user — hasMore still true, spinner gone, and nothing left to re-trigger
// the load short of scrolling down and back up. After every attempt, if the
// user is still pinned near the top, keep going: immediately after progress,
// with backoff after failures.
function scheduleTopUpIfPinned(progressed: boolean) {
    const container = scrollContainer.value
    if (!container || !hasMore.value) return
    if (container.scrollTop > 64) return
    // Success but no progress means the server isn't advancing the cursor —
    // don't spin on it; a later scroll can retry.
    if (!progressed && loadMoreFailures === 0) return
    if (loadMoreFailures > 5) return
    const delay = loadMoreFailures > 0 ? Math.min(500 * 2 ** (loadMoreFailures - 1), 8000) : 50
    if (loadMoreTopUpTimer !== null) clearTimeout(loadMoreTopUpTimer)
    loadMoreTopUpTimer = window.setTimeout(() => {
        loadMoreTopUpTimer = null
        loadPreviousCompletions()
    }, delay)
}

async function loadPreviousCompletions(opts: { until?: string } = {}) {
    if (isLoadingMore.value || !hasMore.value) return
    const container = scrollContainer.value
    if (!container) return
    isLoadingMore.value = true
    const prevHeight = container.scrollHeight
    let progressed = false
    try {
        let qs = cursorBefore.value ? `&before=${encodeURIComponent(cursorBefore.value)}` : ''
        // until: one widened page that reaches down to that message (jumps).
        if (opts.until) qs += `&until=${encodeURIComponent(opts.until)}`
        const { data, error } = await useMyFetch(`/reports/${report_id}/completions?limit=${pageLimit}${qs}`)
        const response = data.value as any
        if (error?.value || !response) {
            // useMyFetch resolves with { error } instead of throwing on the
            // client, so a failure reaching the cursor updates below would
            // clobber hasMore/cursorBefore and silently kill pagination.
            loadMoreFailures++
            return
        }
        loadMoreFailures = 0
        const list: any[] = response?.completions || []
        const newItems: ChatMessage[] = list.map((c: any) => {
            let status = c.status as ChatStatus
            if (c.sigkill && status === 'in_progress') status = 'stopped'
            
            const blocks = c.completion_blocks?.map((b: any) => ({
                id: b.id,
                seq: b.seq,
                block_index: b.block_index,
                loop_index: b.loop_index,
                phase: b.phase,
                title: b.title,
                icon: b.icon,
                status: b.status,
                content: b.content,
                reasoning: b.reasoning,
                plan_decision: b.plan_decision,
                tool_execution: b.tool_execution ? {
                    id: b.tool_execution.id,
                    tool_name: b.tool_execution.tool_name,
                    tool_action: b.tool_execution.tool_action,
                    status: (status === 'stopped' && b.tool_execution.status === 'running') ? 'stopped' : b.tool_execution.status,
                    result_summary: b.tool_execution.result_summary,
                    result_json: b.tool_execution.result_json,
                    arguments_json: b.tool_execution.arguments_json,
                    duration_ms: b.tool_execution.duration_ms,
                    // Split of duration_ms (codegen, its reasoning, execution) for the thought label
                    sub_timings_json: b.tool_execution.sub_timings_json,
                    created_widget_id: b.tool_execution.created_widget_id,
                    created_step_id: b.tool_execution.created_step_id,
                    created_widget: b.tool_execution.created_widget,
                    created_step: b.tool_execution.created_step,
                    // Real visualization rows (id, status, view): without them the card
                    // starts from a synthetic viz and refetches the query to find them.
                    created_visualizations: b.tool_execution.created_visualizations,
                    // Agents this call referenced, with their resolved icon_token —
                    // the data tools' source icon comes from here.
                    data_sources: b.tool_execution.data_sources,
                    // Background runs (ToolJobStrip): the strip's clock, chip and poll.
                    started_at: b.tool_execution.started_at,
                    completed_at: b.tool_execution.completed_at,
                    backgroundable: b.tool_execution.backgroundable,
                    background_at: b.tool_execution.background_at,
                    background_reason: b.tool_execution.background_reason,
                    progress_json: b.tool_execution.progress_json,
                    // A call paused for approval: without these a reload drops the card.
                    review_state: b.tool_execution.review_state,
                    confirmation: b.tool_execution.confirmation,
                    progress_stage: b.tool_execution.progress_stage
                } : undefined
            })) || []

            // Auto-collapse reasoning for blocks that have content or tool execution
            for (const b of blocks) {
                if ((b.content || b.tool_execution) && !manuallyToggledReasoning.value.has(b.id)) {
                    collapsedReasoning.value.add(b.id)
                }
            }
            
            return {
                id: c.id,
                role: c.role as ChatRole,
                status,
                model: c.model,
                prompt: c.prompt,
                completion_blocks: blocks,
                created_at: c.created_at,
                total_duration_ms: c.total_duration_ms ?? null,
                sigkill: c.sigkill,
                feedback_score: c.feedback_score,
                instruction_suggestions: c.instruction_suggestions,
                follow_ups: c.follow_ups || null,
                files: c.files || [],
                scheduled_prompt_id: c.scheduled_prompt_id || null,
                message_type: c.message_type || null,
                // Steering rows render inside their parent turn
                parent_id: c.parent_id || null,
                steering_applied_at: c.steering_applied_at || null,
                steering_loop_index: c.steering_loop_index ?? null,
                completion: c.completion,
                // Webhook / machine event entry fields
                external_platform: c.external_platform || null,
                webhook_id: c.webhook_id || null,
                trigger_source: c.trigger_source || null,
            }
        })
        adoptPendingTools(newItems)
        // Dedupe by id and prepend
        const existingIds = new Set(messages.value.map(m => m.id))
        const toPrepend = newItems.filter(m => !existingIds.has(m.id))
        if (toPrepend.length > 0) {
            progressed = true
            messages.value = [...toPrepend, ...messages.value]
            await nextTick()
            // Keep viewport anchored to previous items
            const newHeight = container.scrollHeight
            container.scrollTop = newHeight - prevHeight
        }
        const prevCursor = cursorBefore.value
        hasMore.value = !!response?.has_more
        cursorBefore.value = response?.next_before || null
        if (cursorBefore.value !== prevCursor) progressed = true
        // Observe the newly prepended tool cards for lazy step-data hydration
        await nextTick()
        observeStepContainers()
    } catch (e) {
        // keep hasMore/cursorBefore as-is on error
        loadMoreFailures++
    } finally {
        isLoadingMore.value = false
        scheduleTopUpIfPinned(progressed)
    }
}

function onScroll() {
    const container = scrollContainer.value
    if (!container) return
    updatePinSpacer(true)
    // Infinite scroll trigger near top
    if (!isLoadingMore.value && hasMore.value) {
        const thresholdTop = 64
        if (container.scrollTop <= thresholdTop) {
            loadPreviousCompletions()
        }
    }

    // Position-based fallback: onFollowWheel releases upward wheel gestures
    // first; this covers scrollbar drags, keyboard and touch. Content growth
    // doesn't fire scroll events (scrollTop is unchanged), so this runs for
    // user scrolling, our own pins and the prepend anchor adjustment above.
    //   - at the bottom → following (a pin landing, or the reader returning);
    //   - scrollTop moved UP → the reader left; stop following;
    //   - scrollTop moved DOWN but not to the bottom → keep the current state.
    //     This is the pin-vs-growth race: a pin lands, a tall block renders in
    //     the same frame, and the event reads "far from bottom" although the
    //     reader never touched the wheel — the next pin catches up. It is also
    //     the prepend adjustment (state already false, stays false).
    const top = container.scrollTop
    const distanceFromBottom = container.scrollHeight - (top + container.clientHeight)
    //   Any upward move stops following, even inside the follow zone — otherwise
    //   a reader whose first wheel ticks stay within FOLLOW_ZONE_PX is pinned
    //   straight back down, again and again, while content keeps arriving.
    //   (A downward clamp from shrinking content leaves us at the very bottom,
    //   hence the AT_BOTTOM_EPS guard.)
    if (top < lastScrollTop && distanceFromBottom > AT_BOTTOM_EPS) isFollowing.value = false
    else if (distanceFromBottom <= FOLLOW_ZONE_PX && pinnedId.value === null) isFollowing.value = true
    lastScrollTop = top
}

// Whether a run of this conversation used one of the owner's private
// connections (Monitoring then shows others that it ran, not what was said).
// Asked again after each run: a conversation becomes private while it runs.
const monitoringPrivate = ref(false)
async function loadMonitoringPrivacy() {
	if (!isReportOwner.value) return
	try {
		const { data, error } = await useMyFetch(`/api/reports/${report_id}/monitoring-privacy`)
		if (!error.value && data.value) monitoringPrivate.value = (data.value as any).private === true
	} catch {}
}

async function loadReport() {
	const { data, error } = await useMyFetch(`/api/reports/${report_id}`)
	if (error.value || !data.value) {
		reportNotFound.value = true
		reportLoaded.value = true
		return
	}
	report.value = data.value
	reportLoaded.value = true
	loadMonitoringPrivacy()
	// Notify the sidebar (layouts/default.vue) so it can refresh this report's
	// title in its recent-reports list without a route change. The title is
	// generated server-side after the agent finishes, so loadReport() (called
	// on [DONE]) is the moment the fresh title becomes available here.
	try {
		if (data.value?.id) {
			window.dispatchEvent(new CustomEvent('report:updated', {
				detail: { id: data.value.id, title: data.value.title }
			}))
		}
	} catch {}
}

// Ensure dashboard pane opens only when currently closed
const handleOfficeJsResult = async (event: MessageEvent) => {
    // Only accept messages from the hosting taskpane (same-origin parent).
    // The Excel taskpane is served from the same BOW instance as the report,
    // so cross-origin or same-tab-script posts must be rejected.
    if (event.source !== window.parent) return
    if (event.origin !== window.location.origin) return
    const data = event.data
    if (!data || data.type !== 'officeJsResult') return
    let parsed: any = data.data
    try { if (typeof parsed === 'string') parsed = JSON.parse(parsed) } catch { return }
    if (!parsed || !parsed.id) return
    const { id, completion_id: echoedCompletionId, ...body } = parsed
    // Prefer the echoed completion_id (embedded in the runOfficeJs action by
    // the backend). Falling back to the ref covers older tool calls that
    // dispatched before the echo was added. If both are missing we silently
    // drop — which was the silent-drop bug; warn loudly so it's debuggable.
    const completionId = echoedCompletionId || currentOfficeJsCompletionId.value
    if (!completionId) {
        console.warn('[bow-officejs] dropping result — no completion_id (echoed or ref). tool_call_id=', id)
        return
    }
    try {
        await useMyFetch(`/api/completions/${completionId}/tool-results/${id}`, {
            method: 'POST',
            body,
        })
    } catch (e) {
        console.warn('[bow-officejs] POST officeJsResult failed', { tool_call_id: id, completion_id: completionId, error: e })
    }
}

onMounted(() => {
    window.addEventListener('dashboard:ensure_open', () => {
        if (!isSplitScreen.value) toggleSplitScreen()
    })
    window.addEventListener('artifact:open', ((ev: CustomEvent) => {
        handleOpenArtifact({ artifactId: ev.detail?.artifact_id })
    }) as EventListener)
    window.addEventListener('message', handleOfficeJsResult)
    // A report mutation (model / data-source / sharing change) emits a silent
    // session event server-side — reload the timeline so its strip appears.
    // Scoped to this report; reuses the debounced, mid-stream-safe reload.
    window.addEventListener('report:mutated', onReportMutated as EventListener)
    window.addEventListener('report:updated', onReportUpdatedEvent as EventListener)
    window.addEventListener('prompt:rerun-for-completion', onRerunForCompletion as EventListener)
})
onBeforeUnmount(() => window.removeEventListener('prompt:rerun-for-completion', onRerunForCompletion as EventListener))

// A sign-in card (request_agent_signin) asks to re-send the question its
// completion answered, once the user has connected the agent it needed.
function onRerunForCompletion(ev: CustomEvent) {
	const completionId = ev.detail?.completionId
	const list = messages.value
	const idx = completionId
		? list.findIndex(m => m.id === completionId || (m as any).system_completion_id === completionId)
		: list.length - 1
	for (let i = (idx < 0 ? list.length - 1 : idx); i >= 0; i--) {
		if (list[i].role === 'user' && canRerunPrompt(list[i])) {
			rerunPrompt(list[i])
			return
		}
	}
}

// Mirror a report's agent scope into the user's default (memberships
// default_data_source_ids), the same store the home-page prompt box persists
// to — so changing agents inside a report also seeds the next new report.
// selectedAgents is read-only here; selectAgents writes it, tripping the
// debounced PUT /users/me/default_agents watcher in useAgent.
const { selectAgents, selectedAgents, selectFolders } = useAgent()

// A child (the dashboard pane's rename) changed this report's title. The
// page owns `report` and passes it down as a prop, so it is the one that
// has to absorb the new title — the tab (useHead) and the pane follow.
function onReportUpdatedEvent(ev: CustomEvent) {
    const detail = ev?.detail || {}
    if (!detail.id || String(detail.id) !== String(report_id)) return
    if (typeof detail.title !== 'string' || !report.value) return
    if (report.value.title !== detail.title) report.value = { ...report.value, title: detail.title }
}

function onReportMutated(ev: CustomEvent) {
    const rid = ev?.detail?.reportId
    if (rid && String(rid) !== String(report_id)) return
    // Only genuine user toggles dispatch this with `ids` (persistSelectionIfReport);
    // report hydration never does, so opening a report can't silently overwrite the
    // default. Guard against a no-op re-save when the scope already matches.
    if (ev?.detail?.kind === 'data_sources' && Array.isArray(ev.detail.ids)) {
        if (Array.isArray(ev.detail.folderIds)) selectFolders(ev.detail.folderIds)
        const ids = ev.detail.ids.map((id: any) => String(id))
        const current = [...selectedAgents.value]
        if (!(ids.length === current.length && ids.every((id: string, i: number) => id === current[i]))) {
            selectAgents(ids)
        }
    }
    onReportFilesChanged()
}
onBeforeUnmount(() => {
    window.removeEventListener('report:mutated', onReportMutated as EventListener)
    window.removeEventListener('report:updated', onReportUpdatedEvent as EventListener)
})

// When a tool finishes saving a new step, broadcast the default step change if we have enough info
// Track last dispatched step to avoid duplicate events during streaming
const lastDispatchedStepId = ref<string | null>(null)

watch(
    // Only watch the created step ID, not deep message content
    () => {
        const last = [...messages.value].reverse().find(m => m.role === 'system')
        const lastBlock = last?.completion_blocks?.slice(-1)[0]
        return lastBlock?.tool_execution?.created_step?.id || null
    },
    (stepId) => {
        if (!stepId || stepId === lastDispatchedStepId.value) return
        lastDispatchedStepId.value = stepId
        
        try {
            const last = [...messages.value].reverse().find(m => m.role === 'system')
            const te = last?.completion_blocks?.slice(-1)[0]?.tool_execution as any
            if (te?.created_step?.query_id) {
                window.dispatchEvent(new CustomEvent('query:default_step_changed', {
                    detail: { query_id: te.created_step.query_id, step: te.created_step }
                }))
            }
        } catch {}
    }
)

// One request per report open (not per card, and not repeated inside
// ArtifactFrame): the latest artifact seeds both the shared
// "Added to Dashboard" state and ArtifactFrame's initial selection.
async function loadLatestArtifact(): Promise<void> {
    try {
        const { data } = await useMyFetch(`/api/artifacts/report/${report_id}/latest`)
        latestArtifact.value = data.value || null
        const ids = (data.value as any)?.content?.visualization_ids
        activeArtifactVizIds.value = Array.isArray(ids) ? ids.map((id: any) => String(id)) : []
    } catch (e) {
        // Best-effort: broadcasts from ArtifactFrame remain the live source.
    }
}

// ArtifactFrame's first requests (its artifact's queries + the viewer
// identity), started here as soon as the artifact id is known instead of when
// the frame mounts — which waits on the report, the workspace loads and a
// full page render, and then queues behind the ~20 requests the rest of the
// page fires at that moment. Consumed once by the frame (ArtifactFrame
// `prefetch` prop); cleared whenever the frame is remounted to refresh.
const artifactFramePrefetch = shallowRef<any | null>(null)
let artifactFramePrefetchStarted = false
function startArtifactFramePrefetch(artifactId: string) {
    // Initial page load only — later checkHasArtifacts() calls (after an
    // artifact is created/edited) leave the frame to fetch for itself.
    if (!artifactId || artifactFramePrefetchStarted) return
    artifactFramePrefetchStarted = true
    // ArtifactFrame renders with the development React build.
    ensureArtifactLibs(artifactPageLibs({ reactBuild: 'development', babel: false, pdf: false }))
    artifactFramePrefetch.value = {
        artifactId,
        // As the frame asks for it: used as it came, never written to (useMyFetch noClone).
        queries: useMyFetch(`/api/queries?report_id=${report_id}&artifact_id=${artifactId}`, { noClone: true } as any),
        viewerContext: useMyFetch('/api/users/me/viewer_context'),
    }
}

// Check if the report has any artifacts
async function checkHasArtifacts(): Promise<boolean> {
    try {
        const { data } = await useMyFetch(`/artifacts/report/${report_id}`)
        const artifacts = Array.isArray(data.value) ? data.value : []
        reportArtifacts.value = artifacts
        hasArtifacts.value = artifacts.length > 0
        if (hasArtifacts.value) startArtifactFramePrefetch(requestedArtifactId.value || (artifacts[0] as any).id)
        if (hasArtifacts.value) await loadLatestArtifact()
        return hasArtifacts.value
    } catch (e) {
        reportArtifacts.value = []
        hasArtifacts.value = false
        return false
    }
}

// Sidebar control (for collapsing when entering split screen)
const { collapse: collapseSidebar } = useSidebar()

function toggleSplitScreen() {
	// On mobile there is no split layout — surface the dashboard as a
	// full-screen tab instead of opening the side panel.
	if (isMobile.value) {
		mobileView.value = mobileView.value === 'dashboard' ? 'chat' : 'dashboard'
		return
	}
	nextTick(() => {
		isSplitScreen.value = !isSplitScreen.value
		if (isSplitScreen.value) {
			leftPanelWidth.value = leftWidthFor(rightPanelView.value)
			collapseSidebar()
		}
        followScrollToBottom()
	})
}

function startResize(e: MouseEvent) {
	isResizing.value = true
	initialMouseX.value = e.clientX
	initialPanelWidth.value = leftPanelWidth.value
		document.addEventListener('mousemove', handleResize)
	document.addEventListener('mouseup', stopResize)
	document.body.style.userSelect = 'none'
}

function handleResize(e: MouseEvent) {
	if (!isResizing.value) return
	const minWidth = 280
	const maxWidth = window.innerWidth * 0.8
	const dx = e.clientX - initialMouseX.value
	// Under RTL the chat panel is visually on the right and the resizer sits
	// on its right edge, so a rightward drag shrinks it.
	const newWidth = initialPanelWidth.value + (isRtl.value ? -dx : dx)
	leftPanelWidth.value = Math.min(Math.max(newWidth, minWidth), maxWidth)
	// Trigger scroll to bottom during live resize to maintain scroll position
    followScrollToBottom()
}

function stopResize() {
	isResizing.value = false
	document.removeEventListener('mousemove', handleResize)
	document.removeEventListener('mouseup', stopResize)
	document.body.style.userSelect = 'auto'
}

onUnmounted(() => {
	setActiveReport(null)
	if (_webhookReloadTimer) clearTimeout(_webhookReloadTimer)
	if (import.meta.client) {
		window.removeEventListener('resize', checkMobile)
	}
	window.removeEventListener('message', handleOfficeJsResult)
	document.removeEventListener('mousemove', handleResize)
	document.removeEventListener('mouseup', stopResize)
	document.body.style.userSelect = 'auto'
    window.removeEventListener('resize', followScrollToBottom)
	if (loadMoreTopUpTimer !== null) { clearTimeout(loadMoreTopUpTimer); loadMoreTopUpTimer = null }
	transcriptResizeObserver?.disconnect()
	transcriptResizeObserver = null
	cancelPinScroll()
	stopPinWatch()
	// Cancel any pending animation frame for scroll
	if (scrollRAF !== null && typeof window !== 'undefined') {
		window.cancelAnimationFrame(scrollRAF)
	}
	// Stop any polling timers and stream watchers
	stopPollingInProgressCompletion()
	stopScheduledCompletionsPoll()
	stopWatchStream()
	stopKickoffWatchdog()
	document.removeEventListener('visibilitychange', onStreamVisibilityChange)
	// Clear reasoning refs
	reasoningRefs.value.clear()
	// Tear down lazy step-data hydration
	try { stepObserver?.disconnect() } catch {}
	stepObserver = null
	stepDataCache.clear()
})


// Handle opening an artifact from CreateArtifactTool
async function handleOpenArtifact(payload: { artifactId?: string; loading?: boolean }) {
	// Record BEFORE flipping the view: switching panes may remount ArtifactFrame,
	// and the seed has to be readable by the time its onMounted runs.
	if (payload.artifactId) requestedArtifactId.value = payload.artifactId
	if (isMobile.value) {
		// On mobile there is no split layout — surface the dashboard as a
		// full-screen tab. Set the view directly (not via toggleSplitScreen,
		// which toggles): reports with a dashboard pre-set isSplitScreen=true
		// on load, so the old `if (!isSplitScreen) toggleSplitScreen()` guard
		// never fired here and tapping the artifact card did nothing.
		mobileView.value = 'dashboard'
	} else {
		// Switch to artifact view and ensure split screen is open
		if (!isSplitScreen.value) toggleSplitScreen()
		// Switch to artifact panel
		rightPanelView.value = 'artifact'
	}
	// If artifactId provided, dispatch event to ArtifactFrame to select this artifact
	// If loading is true, just open the pane - ArtifactFrame will show loading state
	// and artifact:created event will trigger selection when ready
	//
	// Wait for the pane to actually render first. ArtifactFrame and ChatSummary
	// sit in the SAME v-if chain on the right panel, so opening the summary
	// unmounts the frame — and every click from the summary therefore lands
	// while no `artifact:select` listener exists. Dispatching synchronously here
	// dropped the event, the frame then mounted with no selection and fell back
	// to artifactsList[0] (the newest artifact), so picking any row always
	// opened whichever artifact was regenerated last. nextTick resolves after
	// the mount flush, by which point onMounted has registered the listener.
	if (payload.artifactId) {
		await nextTick()
		try {
			window.dispatchEvent(new CustomEvent('artifact:select', {
				detail: { artifact_id: payload.artifactId }
			}))
		} catch {}
	}
}

function abortStream() {
	if (currentController) {
		currentController.abort()
		currentController = null
	}
	// Stop any resume stream so it doesn't immediately re-attach to the run
	// we're killing.
	stopWatchStream()
	// Signal backend to stop the running agent loop if we know the server-side id
	try {
					const sysMsg = [...messages.value].reverse().find(m => m.role === 'system' && m.status === 'in_progress')
		// system_completion_id is only set by the kickoff stream. After a
		// refresh the message comes from loadCompletions, where its id IS the
		// server-side completion id (kickoff placeholders use "system-<ts>").
		const rawId = String(sysMsg?.id ?? '')
		const systemId = (sysMsg as any)?.system_completion_id
			|| (rawId && !rawId.startsWith('system-') ? rawId : undefined)
		if (systemId) {
			useMyFetch(`/api/completions/${systemId}/sigkill`, { method: 'POST' })
			// Mark locally as stopped for immediate UI feedback
			const msgIndex = messages.value.findIndex(m => m.id === sysMsg?.id)
			if (msgIndex !== -1) {
				// Force Vue reactivity by replacing the entire array
				const newMessages = [...messages.value]
				const updatedMessage = { ...newMessages[msgIndex], status: 'stopped' as ChatStatus }
				
				// Also update all completion blocks and their tool executions to stopped status
				if (updatedMessage.completion_blocks) {
					updatedMessage.completion_blocks = updatedMessage.completion_blocks.map(block => ({
						...block,
						status: block.status === 'in_progress' ? 'stopped' as ChatStatus : block.status,
						completed_at: block.completed_at || new Date().toISOString(),
						tool_execution: block.tool_execution?.status === 'running' ? { ...block.tool_execution, status: 'stopped' } : block.tool_execution
					}))
				}
				
				newMessages[msgIndex] = updatedMessage
				messages.value = newMessages
				
				// Force a nextTick update
				nextTick(() => {
				})
			}
		}
	} catch (e) {
		console.error('Failed to send sigkill:', e)
	}
	isStreaming.value = false
	isCompletionInProgress.value = false
}

// Resolve the server-side id of the running system completion.
// system_completion_id is only set by the kickoff stream; after a refresh the
// message id IS the server id (kickoff placeholders use "system-<ts>").
function resolveRunningSystemId(): string | undefined {
	const sysMsg = [...messages.value].reverse().find(m => m.role === 'system' && m.status === 'in_progress')
	const rawId = String(sysMsg?.id ?? '')
	return (sysMsg as any)?.system_completion_id
		|| (rawId && !rawId.startsWith('system-') ? rawId : undefined)
}

// Prompts this tab queued. When the dispatcher starts one, it is pinned like a
// direct send (see pinDispatchedQueuedPrompts); its run arrives over the
// timeline reload + watch stream rather than onSubmitCompletion.
const queuedFromHere = new Set<string>()
function pinDispatchedQueuedPrompts() {
	for (const id of [...queuedFromHere]) {
		const m = messages.value.find(x => String(x.id) === id)
		if (!m) continue
		if (m.status === 'queued') continue
		queuedFromHere.delete(id)
		pinTurnToTop(id)
	}
}

// Queue a prompt while a completion runs. The backend persists it as a
// status='queued' user row; the dispatcher starts it when the run finishes.
async function onQueuePrompt(data: { text: string, mentions: any[]; mode?: string; model_id?: string; reasoning_effort?: string | null; file_ids?: string[] }) {
	const text = data.text.trim()
	if (!text) return
	try {
		const { data: resp, error: queueError } = await useMyFetch(`/reports/${report_id}/completions`, {
			method: 'POST',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({
				prompt: {
					content: text,
					mentions: data.mentions || [],
					mode: data.mode || 'chat',
					model_id: data.model_id || null,
			harness_id: (data as any).harness_id || null,
					reasoning_effort: data.reasoning_effort || null,
					platform: isExcel.value ? 'excel' : null,
					artifact_version_id: openVersion.value?.version_id || null,
					file_ids: data.file_ids ?? undefined,
				},
				queue: true
			})
		})
		if (queueError.value) {
			const limited = (queueError.value as any)?.data?.error_code === 'prompt.rate_limited'
			toast.add({ title: limited ? t('errors.promptRateLimitedTitle') : t('errors.generic'), description: getErrorMessage(queueError.value), color: limited ? 'amber' : 'red' })
			return
		}
		const created = (resp.value as any)?.completions?.[0]
		if (created?.id) queuedFromHere.add(String(created.id))
		if (created && !messages.value.some(m => m.id === created.id)) {
			messages.value.push({
				id: created.id,
				role: 'user',
				status: (created.status || 'queued') as ChatStatus,
				prompt: created.prompt,
				files: created.files || [],
				created_at: created.created_at,
			})
		}
	} catch (e) {
		console.error('Failed to queue prompt:', e)
	}
}

// Promote a queued prompt into the running completion ("steer now" chip action).
async function onSteerQueuedPrompt(queuedId: string) {
	const systemId = resolveRunningSystemId()
	if (!systemId) return
	try {
		const { data: resp } = await useMyFetch(`/api/completions/${systemId}/steer`, {
			method: 'POST',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({ queued_completion_id: queuedId })
		})
		const r = resp.value as any
		if (r?.status === 'steered') {
			const idx = messages.value.findIndex(m => m.id === queuedId)
			if (idx !== -1) {
				const newMessages = [...messages.value]
				// created_at moves to the server's promotion time so the pending
				// bubble interleaves at steer time, not at the original queue
				// time. The server clock, not this browser's: blocks carry server
				// timestamps, and a skewed client clock would misplace it.
				newMessages[idx] = {
					...newMessages[idx],
					status: 'success' as ChatStatus,
					message_type: 'steering',
					parent_id: systemId,
					created_at: r.created_at || newMessages[idx].created_at,
				}
				messages.value = newMessages
				forceScrollToBottom()
			}
		} else if (r?.status === 'queued') {
			toast.add({ title: t('reportView.steerQueuedFallback'), color: 'amber' })
			await loadCompletions({ skipEstimate: true })
		} else {
			toast.add({ title: t('common.error'), description: t('reportView.steerFailed'), color: 'red' })
		}
	} catch (e) {
		console.error('Failed to steer queued prompt:', e)
		toast.add({ title: t('common.error'), description: t('reportView.steerFailed'), color: 'red' })
	}
}

async function onRemoveQueuedPrompt(queuedId: string) {
	try {
		await useMyFetch(`/api/completions/${queuedId}/queued`, { method: 'DELETE' })
		messages.value = messages.value.filter(m => m.id !== queuedId)
	} catch (e) {
		console.error('Failed to remove queued prompt:', e)
	}
}

function openTraceModal(completionId: string) {
	selectedCompletionForTrace.value = completionId
	showTraceModal.value = true
}

// A run is active (streamed here, resumed after refresh, or started elsewhere):
// a new prompt goes to the queue, the same way the prompt box behaves.
const isRunBusy = computed(() => isStreaming.value || isCompletionInProgress.value || hasInProgressCompletion.value)

function canRerunPrompt(m: ChatMessage) {
	return !!report.value && isReportOwner.value
		&& m.status !== 'queued'
		// A steering message was injected into a running turn: on its own it
		// is not a prompt that can start one.
		&& m.message_type !== 'steering'
		&& !!(m.prompt?.content || '').trim()
}

// Rerun: send the same prompt again as a new turn at the bottom, with its
// mentions, attached files, mode, model and reasoning effort.
// It goes through the prompt box's send gates (prepareRerun), and falls back to
// the box's model when the earlier one is no longer available to this user.
let rerunPreparing = false
async function rerunPrompt(m: ChatMessage) {
	if (!canRerunPrompt(m) || rerunPreparing) return
	const p = m.prompt || {}
	rerunPreparing = true
	let ready: { model_id: string | null } | null | undefined
	try {
		ready = await promptBoxRef.value?.prepareRerun?.(p.model_id)
	} finally {
		rerunPreparing = false
	}
	if (!ready) return
	const files = (m.files || []).map(f => ({ id: f.id, filename: f.filename, content_type: f.content_type }))
	const payload = {
		text: p.content || '',
		mentions: p.mentions || [],
		mode: p.mode || currentPromptMode.value,
		model_id: ready.model_id || undefined,
		reasoning_effort: p.reasoning_effort || null,
		files,
		file_ids: files.map(f => String(f.id)),
	}
	if (isRunBusy.value) onQueuePrompt(payload)
	else onSubmitCompletion(payload)
}

// Rewind: remove a prompt and everything after it from the
// conversation and the agent's context, then put the prompt back into the box
// to edit and resend. Widgets/queries/dashboards built in those turns stay.
function canRewindPrompt(m: ChatMessage) {
	return !!report.value && isReportOwner.value
		&& m.status !== 'queued'
		&& m.message_type !== 'steering'
		// Optimistic rows have no server id yet.
		&& !String(m.id).startsWith('user-')
}

const showRewindConfirm = ref(false)
const rewinding = ref(false)
const rewindTarget = ref<ChatMessage | null>(null)
// What the confirmation counts: the server's count of transcript rows that go
// (dry run), or until it answers, the prompt and every later message shown.
const rewindServerCount = ref<number | null>(null)
const rewindCount = computed(() => {
	if (rewindServerCount.value != null) return rewindServerCount.value
	const target = rewindTarget.value
	if (!target) return 0
	const idx = messages.value.findIndex(m => m.id === target.id)
	if (idx < 0) return 0
	return messages.value.slice(idx).filter(m => m.role === 'user' || m.role === 'system').length
})

const rewindMemoriesCount = ref(0)

async function askRewind(m: ChatMessage) {
	if (!canRewindPrompt(m) || isRunBusy.value) return
	rewindTarget.value = m
	rewindMemoriesCount.value = 0
	rewindServerCount.value = null
	showRewindConfirm.value = true
	// Dry run: how many memories came from the turns that would go (they are
	// kept; the dialog says so). Best effort — the dialog works without it.
	try {
		const { data } = await useMyFetch(`/reports/${report_id}/rewind`, {
			method: 'POST',
			body: { completion_id: m.id, dry_run: true },
		})
		const preview = data.value as any
		if (preview && rewindTarget.value?.id === m.id) {
			rewindMemoriesCount.value = Number(preview.memories_kept || 0)
			if (typeof preview.visible_removed_count === 'number') rewindServerCount.value = preview.visible_removed_count
		}
	} catch { /* preview only */ }
}

async function confirmRewind() {
	const target = rewindTarget.value
	if (!target || rewinding.value) return
	rewinding.value = true
	try {
		const { data, error } = await useMyFetch(`/reports/${report_id}/rewind`, {
			method: 'POST',
			body: { completion_id: target.id },
		})
		if (error.value) {
			toast.add({ title: t('reportView.rewindFailed'), description: getErrorMessage(error.value, t('errors.generic')), color: 'red' })
			return
		}
		const result = data.value as any
		const removed = new Set<string>((result?.removed_ids || []).map(String))
		messages.value = messages.value.filter(m => !removed.has(String(m.id)))
		applyClearResult(result)
		if (!result?.covers_until_completion_id) compactionWatermarkId.value = null
		showRewindConfirm.value = false
		// Put the prompt back into the box (reset first so the same text
		// re-applies even when the box already held it).
		prefillText.value = ''
		await nextTick()
		prefillText.value = result?.prompt?.content || target.prompt?.content || ''
		toast.add({ title: t('reportView.rewindDone'), color: 'green' })
		await loadCompletions()
		promptBoxRef.value?.refreshContextEstimate?.(true)
	} catch (e) {
		console.error('Failed to rewind:', e)
		toast.add({ title: t('reportView.rewindFailed'), description: getErrorMessage(e, t('errors.generic')), color: 'red' })
	} finally {
		rewinding.value = false
		if (!showRewindConfirm.value) rewindTarget.value = null
	}
}

// A starter or follow-up question is sent here, not through the box: wait for
// a permission-mode switch still being saved (the run reads the stored mode),
// and send nothing if that save failed (the box's toast says so).
async function permissionModeSettled(): Promise<boolean> {
	const settled = promptBoxRef.value?.permissionModeSettled
	return settled ? await settled() : true
}

// One such send at a time: nothing is sent while a run is starting or
// running, also not by a second click (or an app's second message) that
// waited for the same save as the first.
async function sendFromOutsideTheBox(text: string): Promise<boolean> {
	if (!text || isStreaming.value || isCompletionInProgress.value) return false
	if (!await permissionModeSettled()) return false
	// A run may have started while this waited.
	if (isStreaming.value || isCompletionInProgress.value) return false
	onSubmitCompletion({ text, mentions: [], mode: currentPromptMode.value })
	return true
}

function handleExampleClick(starter: string) {
	return sendFromOutsideTheBox(starter)
}

function handleFollowUpClick(question: string) {
	return sendFromOutsideTheBox(question)
}

// Handlers for feedback-triggered instruction suggestions
function handleSuggestionsLoading(message: ChatMessage) {
	message.instruction_suggestions_loading = true
}

function handleSuggestionsReceived(message: ChatMessage, suggestions: any[]) {
	message.instruction_suggestions_loading = false
	if (suggestions && suggestions.length > 0) {
		// Append new suggestions to existing ones (if any)
		if (!message.instruction_suggestions) {
			message.instruction_suggestions = []
		}
		message.instruction_suggestions.push(...suggestions)
	}
}

// State for QueryCodeEditorModal
const showQueryEditor = ref(false)
const queryEditorProps = ref<{
	queryId: string | null
	stepId: string | null
	initialCode: string
	title: string
}>({
	queryId: null,
	stepId: null,
	initialCode: '',
	title: ''
})

function handleEditQuery(payload: { queryId: string; stepId: string | null; initialCode: string; title: string }) {
	queryEditorProps.value = {
		queryId: payload.queryId,
		stepId: payload.stepId,
		initialCode: payload.initialCode,
		title: payload.title
	}
	showQueryEditor.value = true
}

function closeQueryEditor() {
	showQueryEditor.value = false
}

function onStepCreated(step: any) {
	// Handle step creation - could refresh the current view or update state
	console.log('Step created:', step)
	// Optionally refresh the completion or update the UI
}

// A route_model step (router escalation or decision, or LLM fallback) switches
// the model that serves the rest of the run. The backend stamps it onto the
// completion, so a reload shows it; mirror that live so the header names the
// model that actually answered rather than the one the run started on.
function syncRoutedModel(sysMessage: ChatMessage, te: any) {
	const rj = te?.result_json
	if (te?.tool_name === 'route_model' && rj?.routed && rj.model) sysMessage.model = String(rj.model)
}

function createSystemPlaceholder(id: string, model?: string, effort?: string | null): ChatMessage {
	return { id, role: 'system', status: 'in_progress', model: model || undefined,
		_animateEntry: true, prompt: { reasoning_effort: effort || undefined },
		created_at: new Date().toISOString().replace('Z', ''), completion_blocks: [] }
}

function onSubmitCompletion(data: { text: string, mentions: any[]; mode?: string; model_id?: string; reasoning_effort?: string | null; files?: { id: string; filename: string; content_type: string }[]; file_ids?: string[] }) {
	const text = data.text.trim()
	if (!text) return

	// Append user message with attached files (for immediate display).
	// Carry the mentions through so the optimistic bubble resolves mention chips
	// (e.g. multi-word data-source names like "@Sales Demo") immediately instead
	// of falling back to the word-only parser until the server reloads the row.
	const userMsg: ChatMessage = {
		id: `user-${Date.now()}`,
		role: 'user',
		// What was sent, so a Rerun of this bubble (before the server row
		// replaces it) repeats the same mode, model, effort and attachments.
		prompt: {
			content: text,
			mentions: data.mentions || [],
			mode: data.mode || 'chat',
			model_id: data.model_id || null,
			harness_id: (data as any).harness_id || null,
			reasoning_effort: data.reasoning_effort || undefined,
			file_ids: data.file_ids ?? undefined,
		},
		files: data.files || [],
		created_at: new Date().toISOString()
	}
	messages.value.push(userMsg)

	// Append placeholder system message for streaming
	const sysId = `system-${Date.now()}`
	const sysMsg = createSystemPlaceholder(sysId, data.model_id, data.reasoning_effort || report.value?.reasoning_effort)
	messages.value.push(sysMsg)
	pinTurnToTop(userMsg.id)

	// Stop any background polling/watching and start streaming
	stopPollingInProgressCompletion()
	stopWatchStream()

	// Start streaming
	if (isStreaming.value) abortStream()
	currentController = new AbortController()
	isStreaming.value = true
	isCompletionInProgress.value = true

	const requestBody = {
		prompt: {
			content: text,
			mentions: data.mentions || [],
			mode: data.mode || 'chat',
			model_id: data.model_id || null,
			harness_id: (data as any).harness_id || null,
			reasoning_effort: data.reasoning_effort || null,
			platform: isExcel.value ? 'excel' : null,
			artifact_version_id: openVersion.value?.version_id || null,
			// Rerun: the earlier turn's attachments (report files) ride along. An
			// empty list still marks a rerun, so it leaves images staged in the
			// composer for the user's next message.
			file_ids: data.file_ids ?? undefined,
			platform_context: isExcel.value && excelSelection.value ? {
				address: excelSelection.value.address,
				sheetName: excelSelection.value.sheetName,
				selectionValues: excelSelection.value.selectionValues,
				cellCount: excelSelection.value.cellCount,
				totalCellCount: excelSelection.value.totalCellCount,
				truncated: excelSelection.value.truncated,
				rowCount: excelSelection.value.rowCount,
				columnCount: excelSelection.value.columnCount,
			} : null,
		},
		stream: true
	}

	startStreaming(requestBody, sysId)
}

// A prompt the server refused before running it (rate limit): the turn ends
// as an error carrying the server's localized reason, and a toast says it too.
function showPromptRefused(idx: number, message: string) {
	if (idx !== -1) {
		const blocks = (messages.value[idx].completion_blocks || []).filter(b => b.status !== 'error')
		messages.value[idx] = {
			...messages.value[idx],
			status: 'error',
			completion_blocks: [...blocks, {
				id: `error-${Date.now()}`,
				block_index: 999,
				status: 'error',
				content: message,
				title: 'Error',
				icon: '❌',
			}],
		}
	}
	toast.add({ title: t('errors.promptRateLimitedTitle'), description: message, color: 'amber' })
}

async function startStreaming(requestBody: any, sysId: string) {

	const controller = currentController
	const ownsStream = () => currentController === controller
	let completionId = messages.value.find(m => m.id === sysId)?.system_completion_id
	const ensureSys = () => messages.value.findIndex(m =>
		m.id === sysId || (completionId && (m.id === completionId || m.system_completion_id === completionId))
	)
	kickoffStalled = false
	lastKickoffByteAt = Date.now()
	startKickoffWatchdog()
	try {
		const options: any = {
			method: 'POST',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({ ...requestBody, queue_if_busy: true }),
			signal: controller?.signal,
			stream: true,
			passStatuses: [429],
		}
		const raw: any = await useMyFetch(`/reports/${report_id}/completions`, options as any)
		const res: Response = (raw?.data?.value ?? raw?.data) as unknown as Response

		// Refused before the run started (the per-user prompt rate limit):
		// nothing runs server-side, so don't try to reconnect. Show the reason.
		if (res && res.status === 429) {
			let body: any = {}
			try { body = await res.json() } catch { /* not JSON */ }
			if (!ownsStream()) return
			showPromptRefused(ensureSys(), getErrorMessage({ data: body }, t('errors.promptRateLimitedGeneric')))
			return
		}
		if (!res?.ok || !res?.body) throw new Error(`Stream HTTP error: ${res?.status}`)

		if (res.headers.get('content-type')?.includes('application/json')) {
			const queued = await res.json()
			if (!ownsStream()) return
			const created = queued?.completions?.find((c: any) => c.role === 'user')
			if (created?.id) queuedFromHere.add(String(created.id))
			const idx = ensureSys()
			if (idx >= 0) {
				if (idx > 0 && String(messages.value[idx - 1].id).startsWith('user-')) messages.value.splice(idx - 1, 2)
				else messages.value.splice(idx, 1)
			}
			stopKickoffWatchdog()
			isStreaming.value = false
			currentController = null
			const busyId = queued?.busy_completion_id
			if (busyId && !messages.value.some(m => m.id === busyId || m.system_completion_id === busyId)) {
				messages.value.push({ ...createSystemPlaceholder(busyId), system_completion_id: busyId })
			}
			if (created?.id && !messages.value.some(m => m.id === created.id)) {
				messages.value.push({ id: created.id, role: 'user', status: created.status || 'queued', prompt: created.prompt, files: created.files || [], created_at: created.created_at })
			}
			// The receipt identifies the server turn even when history refresh is
			// slow or unavailable. Transfer busy-state ownership to its watcher.
			isCompletionInProgress.value = Boolean(busyId)
			if (busyId) startWatchStream(String(busyId))
			try { await loadCompletions() } catch (error) { console.error('Failed to refresh queued prompt:', error) }
			return
		}

		const reader = res.body!.getReader()
		const decoder = new TextDecoder()
		const delivery = createStreamDeliveryTracker('kickoff', res)
		let buffer = ''
		let currentEvent: string | null = null

		while (true) {
			const { done, value } = await reader.read()
			const readAt = performance.now()
			if (done) {
				break
			}
			if (!ownsStream()) return
			lastKickoffByteAt = Date.now()

			// Check if stream was aborted
			if (controller?.signal.aborted) {
				break
			}

			buffer += decoder.decode(value, { stream: true })

			let nlIndex: number
			while ((nlIndex = buffer.indexOf('\n')) >= 0) {
				if (!ownsStream()) return
				const line = buffer.slice(0, nlIndex).trimEnd()
				buffer = buffer.slice(nlIndex + 1)

				if (line.startsWith('event:')) {
					currentEvent = line.slice(6).trim()
				} else if (line.startsWith('data:')) {
					const dataStr = line.slice(5).trim()
					if (dataStr === '[DONE]') {
						reportStreamDelivery(delivery, completionId)
						// Refresh report data and context estimate after stream fully ends.
						// force=true: without it refreshContextEstimate early-returns after
						// its first fetch, leaving the context meter stale for the whole
						// session (and hiding post-turn auto-compaction).
						loadReport()
						loadReportSummary()
						// Deterministically replace streamed block objects with the
						// hydrated server rows. Cards that held a spinner while the
						// turn streamed (turnActive) resolve exactly once, from this
						// data — previously this reload only happened when the
						// report-activity watcher happened to fire.
						loadCompletions({ skipEstimate: true })
						promptBoxRef.value?.refreshContextEstimate?.(true)
						return
					}
					try {
						const parsed = JSON.parse(dataStr)
						delivery.observe(currentEvent, parsed, readAt)
						const payload = parsed.data ?? parsed
						if (currentEvent === 'completion.started' && payload?.system_completion_id) {
							completionId = payload.system_completion_id
						}
						const idx = ensureSys()
						if (idx !== -1) {
							await handleStreamingEvent(currentEvent, payload, idx)
							scheduleFollowScroll()
						}
					} catch (e) {
						// ignore non-JSON data lines
					}
				}
			}
		}
	} catch (err) {
		if (!ownsStream()) return
		console.error('Streaming error:', err)
		const idx = ensureSys()
		if (idx !== -1) {
			let errorMessage = 'An error occurred during streaming.'

			if (err instanceof Error) {
				if (err.name === 'AbortError') {
					// Check if this was a user-initiated stop (sigkill) vs connection abort
					const sysMsg = messages.value[idx]
					// If the main analysis already left 'in_progress', the SSE stream was
					// only still open for the knowledge-harness tail. Aborting it on a new
					// user submit should not downgrade the result to "Generation stopped" —
					// preserve whatever status the user has already seen (success with
					// thumbs up, error, or an existing 'stopped').
					if (sysMsg && sysMsg.status && sysMsg.status !== 'in_progress') {
						return
					}
					// Watchdog abort: the connection went silent (no bytes, no
					// heartbeats), not a user stop. Reconnect to the run.
					if (kickoffStalled) {
						kickoffStalled = false
						if (await recoverStreamAfterError(completionId || sysId, ownsStream) || !ownsStream()) return
					}
					if (sysMsg && sysMsg.system_completion_id) {
						// This was likely a user stop, mark as stopped without error
						messages.value[idx] = { ...messages.value[idx], status: 'stopped' }
						return // Don't add error block for user stops
					} else {
						// Connection was aborted for other reasons
						errorMessage = 'Stream was cancelled.'
						messages.value[idx] = { ...messages.value[idx], status: 'stopped' }
					}
				} else {
					// Network drop or HTTP error mid-stream. The agent keeps
					// running server-side, so reconnect to its watch stream
					// instead of surfacing a false error. Only mark error when
					// recovery itself fails.
					if (await recoverStreamAfterError(completionId || sysId, ownsStream) || !ownsStream()) return
					errorMessage = err.message.includes('Stream HTTP error')
						? `Connection error: ${err.message}`
						: `Error: ${err.message}`
					messages.value[idx] = { ...messages.value[idx], status: 'error' }
				}
			} else {
				if (await recoverStreamAfterError(completionId || sysId, ownsStream) || !ownsStream()) return
				messages.value[idx] = { ...messages.value[idx], status: 'error' }
			}
			
			// Add error block if not already present
			if (!messages.value[idx].completion_blocks?.some(b => b.status === 'error')) {
				if (!messages.value[idx].completion_blocks) {
					messages.value[idx].completion_blocks = []
				}
				messages.value[idx].completion_blocks!.push({
					id: `error-${Date.now()}`,
					block_index: 999,
					status: 'error',
					content: errorMessage,
					title: 'Error',
					icon: '❌'
				})
			}
		}
	} finally {
		if (ownsStream()) {
			stopKickoffWatchdog()
			isStreaming.value = false
			isCompletionInProgress.value = false
			currentController = null
		}
	}
}

// === SSE resume: re-attach to an in-progress completion's event stream ===
// GET /reports/{id}/completions/{completion_id}/stream is side-effect free and
// replays an idempotent block snapshot before live events, so it is safe to
// (re)connect any number of times — page refresh, network blips, backgrounded
// mobile tabs. Reconnects with backoff until [DONE]; falls back to polling
// only if the watch endpoint is persistently unreachable.
let watchController: AbortController | null = null
let watchTarget: string | null = null
let watchGeneration = 0
let watchWatchdogHandle: number | null = null
let lastWatchByteAt = 0

// Kickoff-stream stall detection (mobile networks can die silently: no error,
// no bytes). The server heartbeats every ~15s, so >45s of silence means the
// connection is dead — abort so the error path reconnects via watch stream.
const STREAM_STALL_MS = 45_000
let kickoffWatchdogHandle: number | null = null
let lastKickoffByteAt = 0
let kickoffStalled = false

function startKickoffWatchdog() {
	stopKickoffWatchdog()
	if (typeof window === 'undefined') return
	kickoffWatchdogHandle = window.setInterval(() => {
		if (isStreaming.value && Date.now() - lastKickoffByteAt > STREAM_STALL_MS) {
			kickoffStalled = true
			try { currentController?.abort() } catch {}
		}
	}, 5000)
}

// When a finished stream shows its tokens were held back on the way (a
// buffering proxy, TLS inspection, AV scanner: the answer appeared all at
// once), tell the backend so it lands in the server logs. Fire-and-forget, at
// most once per stream, never for streams that arrived live.
function reportStreamDelivery(delivery: ReturnType<typeof createStreamDeliveryTracker>, completionId: string | null | undefined) {
	const summary = delivery.summary()
	if (!completionId || !isBufferedDelivery(summary)) return
	console.warn(`[stream] live tokens were held back ${summary.holdback_ms} ms on the way to the browser and arrived all at once`, summary)
	useMyFetch(`/reports/${report_id}/completions/${completionId}/stream-diagnostics`, {
		method: 'POST',
		body: summary,
	}).catch(() => {})
}

function stopKickoffWatchdog() {
	if (kickoffWatchdogHandle !== null) {
		clearInterval(kickoffWatchdogHandle)
		kickoffWatchdogHandle = null
	}
}

// ---- Background tool runs (ToolJobStrip) ----
// A person started this run in the app (the server checks again): scheduled,
// webhook, chat-platform and machine-woken runs offer no "Run in background".
function runIsInteractive(m: any): boolean {
	const head = m?.parent_id ? messages.value.find((x: any) => String(x.id) === String(m.parent_id)) : null
	return ![m, head].some((x: any) => x && (
		x.trigger_source || x.webhook_id || x.scheduled_prompt_id
		|| (x.external_platform && x.external_platform !== 'web')
	))
}
// A step running in the background finished: reload its result and follow
// the agent's wake turn (it starts within seconds of the finish).
async function onToolJobFinished() {
	if (isStreaming.value || watchTarget) return
	for (let i = 0; i < 4; i++) {
		await loadCompletions({ skipEstimate: true })
		const sys = getLastInProgressSystem()
		if (sys) {
			if (!isStreaming.value && !watchTarget && !isPolling.value) startWatchStream(String(sys.id))
			return
		}
		await new Promise((r) => setTimeout(r, 1500))
	}
}

function getLastInProgressSystem(): ChatMessage | undefined {
	return [...messages.value].reverse().find(m => m.role === 'system' && m.status === 'in_progress')
}

function findWatchMessageIndex(completionId: string, sysId?: string): number {
	return messages.value.findIndex(m =>
		m.id === completionId
		|| (m as any).system_completion_id === completionId
		|| (sysId !== undefined && m.id === sysId)
	)
}

function stopWatchStream() {
	watchGeneration++
	watchTarget = null
	if (watchController) {
		try { watchController.abort() } catch {}
		watchController = null
	}
	stopWatchWatchdog()
}

function startWatchWatchdog() {
	stopWatchWatchdog()
	if (typeof window === 'undefined') return
	watchWatchdogHandle = window.setInterval(() => {
		if (Date.now() - lastWatchByteAt > STREAM_STALL_MS) {
			try { watchController?.abort() } catch {}
		}
	}, 5000)
}

function stopWatchWatchdog() {
	if (watchWatchdogHandle !== null) {
		clearInterval(watchWatchdogHandle)
		watchWatchdogHandle = null
	}
}

// Recover a broken kickoff stream: find the server-side completion id (from
// the started event, or the API if the POST died before it arrived) and
// re-attach via the watch stream. Returns false when there is nothing to
// re-attach to (the caller then surfaces the error).
async function recoverStreamAfterError(sysId: string, stillOwner: () => boolean = () => true): Promise<boolean> {
	const idx = findWatchMessageIndex(sysId, sysId)
	if (idx === -1) return false
	const msg = messages.value[idx]
	if (msg.status && msg.status !== 'in_progress') return false
	let cid = (msg as any).system_completion_id as string | undefined
	if (!cid && !String(msg.id).startsWith('system-')) cid = String(msg.id)
	if (!cid) {
		// The POST may have created the completion server-side before dying.
		try {
			const { data } = await useMyFetch(`/reports/${report_id}/completions?limit=5`)
			if (!stillOwner()) return false
			const list: any[] = (data.value as any)?.completions || []
			const inprog = [...list].reverse().find((c: any) => c.role === 'system' && c.status === 'in_progress')
			if (inprog) {
				cid = String(inprog.id)
				;(messages.value[idx] as any).system_completion_id = cid
			}
		} catch {}
	}
	if (!cid || !stillOwner()) return false
	startWatchStream(cid, { sysId, ownStream: true })
	return true
}

async function startWatchStream(completionId: string, opts: { sysId?: string; ownStream?: boolean } = {}) {
	if (!completionId || typeof window === 'undefined') return
	if (watchTarget === completionId) return
	stopWatchStream()
	stopPollingInProgressCompletion()
	watchTarget = completionId
	const gen = ++watchGeneration

	const stillMine = () => watchGeneration === gen
	const stillInProgress = () => {
		const idx = findWatchMessageIndex(completionId, opts.sysId)
		return idx !== -1 && messages.value[idx]?.status === 'in_progress'
	}

	let idleAttempts = 0
	try {
		while (stillMine() && stillInProgress()) {
			let sawDone = false
			let gotEvents = false
			try {
				watchController = new AbortController()
				lastWatchByteAt = Date.now()
				startWatchWatchdog()
				const raw: any = await useMyFetch(`/reports/${report_id}/completions/${completionId}/stream`, {
					method: 'GET',
					signal: watchController.signal,
					stream: true
				} as any)
				const res: Response = (raw?.data?.value ?? raw?.data) as unknown as Response
				if (!res?.ok || !res?.body) throw new Error(`Watch stream HTTP error: ${res?.status}`)
				;({ sawDone, gotEvents } = await consumeWatchStream(res, completionId, opts.sysId, gen, opts.ownStream === true))
			} catch (e) {
				// Aborted (superseded / watchdog) or network error — loop decides.
			} finally {
				if (stillMine()) stopWatchWatchdog()
			}
			if (!stillMine() || sawDone) return
			idleAttempts = gotEvents ? 0 : idleAttempts + 1
			if (idleAttempts >= 5) {
				// Watch endpoint persistently unreachable — degrade to polling
				// so the user still converges on the final result.
				watchTarget = null
				startPollingInProgressCompletion()
				return
			}
			await new Promise(r => setTimeout(r, Math.min(500 * 2 ** idleAttempts, 5000)))
		}
	} finally {
		if (stillMine()) {
			watchTarget = null
			watchController = null
		}
	}
}

// Parse and dispatch a watch SSE stream. Returns sawDone=true when the server
// closed the stream with [DONE] (terminal), gotEvents=true when at least one
// event was dispatched (used to reset reconnect backoff).
async function consumeWatchStream(res: Response, completionId: string, sysId: string | undefined, gen: number, ownStream = false): Promise<{ sawDone: boolean, gotEvents: boolean }> {
	const reader = res.body!.getReader()
	const decoder = new TextDecoder()
	const delivery = createStreamDeliveryTracker('watch', res)
	let buffer = ''
	let currentEvent: string | null = null
	let gotEvents = false

	while (true) {
		const { done, value } = await reader.read()
		const readAt = performance.now()
		if (done) break
		lastWatchByteAt = Date.now()
		if (watchGeneration !== gen) break
		buffer += decoder.decode(value, { stream: true })

		let nlIndex: number
		while ((nlIndex = buffer.indexOf('\n')) >= 0) {
			if (watchGeneration !== gen) return { sawDone: false, gotEvents }
			const line = buffer.slice(0, nlIndex).trimEnd()
			buffer = buffer.slice(nlIndex + 1)

			if (line.startsWith('event:')) {
				currentEvent = line.slice(6).trim()
			} else if (line.startsWith('data:')) {
				const dataStr = line.slice(5).trim()
				if (dataStr === '[DONE]') {
					reportStreamDelivery(delivery, sysId || completionId)
					// Terminal: converge on canonical persisted state.
					await loadCompletions({ skipEstimate: true })
					loadReport()
					loadReportSummary()
					promptBoxRef.value?.refreshContextEstimate?.()
					followScrollToBottom()
					return { sawDone: true, gotEvents: true }
				}
				try {
					const parsed = JSON.parse(dataStr)
					delivery.observe(currentEvent, parsed, readAt)
					const payload = parsed.data ?? parsed
					const idx = findWatchMessageIndex(completionId, sysId)
					// Report-scoped events (artifacts, the generated title) are not
					// tied to a chat message, so they must not be dropped when the
					// watcher has no message row to attach to yet.
					if (idx !== -1 || currentEvent === 'tool.finished' || currentEvent === 'report.title.updated') {
						gotEvents = true
						await handleStreamingEvent(currentEvent, payload, idx, { ownStream })
						scheduleFollowScroll()
					}
				} catch (e) {
					// ignore non-JSON data lines
				}
			}
		}
	}
	return { sawDone: false, gotEvents }
}

function onStreamVisibilityChange() {
	// Backgrounded mobile tabs freeze timers and silently kill sockets. On
	// return to foreground, force an immediate reconnect if the stream is
	// stale instead of waiting for the watchdog cadence.
	if (typeof document === 'undefined' || document.visibilityState !== 'visible') return
	if (watchTarget && Date.now() - lastWatchByteAt > 20_000) {
		try { watchController?.abort() } catch {}
	}
	if (isStreaming.value && Date.now() - lastKickoffByteAt > 20_000) {
		kickoffStalled = true
		try { currentController?.abort() } catch {}
	}
	// Nothing streaming or watching, but a completion is still in progress
	// (e.g. every reconnect path exhausted itself while hidden) — re-attach.
	if (!isStreaming.value && !watchTarget && !isPolling.value) {
		const sys = getLastInProgressSystem()
		if (sys) startWatchStream(String(sys.id))
	}
}

// === Polling fallback (only when the watch stream is unreachable) ===
const isPolling = ref<boolean>(false)
let pollHandle: number | null = null

function stopPollingInProgressCompletion() {
	if (pollHandle !== null) {
		clearTimeout(pollHandle)
		pollHandle = null
	}
	isPolling.value = false
}

async function startPollingInProgressCompletion() {
	if (isStreaming.value || isPolling.value) return
	const sys = getLastInProgressSystem()
	if (!sys) return

	isPolling.value = true
	// Backoff from 1.2s toward 5s — the fallback needs liveness, not load.
	let interval = 1200

	const tick = async () => {
		// If SSE streaming has (re)started, stop polling — SSE is the source of truth
		// and loadCompletions would wipe in-memory stream state.
		if (isStreaming.value || watchTarget) {
			stopPollingInProgressCompletion()
			return
		}
		try {
			await loadCompletions({ skipEstimate: true })
			const still = getLastInProgressSystem()
			if (!still) {
				stopPollingInProgressCompletion()
				promptBoxRef.value?.refreshContextEstimate?.()
				return
			}
			interval = Math.min(interval * 1.25, 5000)
			pollHandle = window.setTimeout(tick, interval)
		} catch (e) {
			// keep polling on transient errors
			interval = Math.min(interval * 1.25, 5000)
			pollHandle = window.setTimeout(tick, interval)
		}
	}

	pollHandle = window.setTimeout(tick, interval)
}

// === Background poll to detect new scheduled completions ===
let scheduledPollHandle: number | null = null
const scheduledPollIntervalMs = 15_000

function startScheduledCompletionsPoll() {
	if (scheduledPollHandle !== null) return
	// Only poll if this report actually has scheduled prompts that can fire in the background
	if (!scheduledPrompts.value || scheduledPrompts.value.length === 0) return
	const tick = async () => {
		// Skip while streaming/watching (SSE is authoritative) or while tab is hidden
		if (isStreaming.value || watchTarget || (typeof document !== 'undefined' && document.hidden)) {
			scheduledPollHandle = window.setTimeout(tick, scheduledPollIntervalMs)
			return
		}
		try {
			const lastId = messages.value.length > 0 ? messages.value[messages.value.length - 1].id : null
			const { data } = await useMyFetch(`/reports/${report_id}/completions?limit=${pageLimit}`)
			const response = data.value as any
			const list: any[] = response?.completions || []
			const newLastId = list.length > 0 ? list[list.length - 1].id : null
			if (newLastId && newLastId !== lastId) {
				await loadCompletions()
			}
		} catch {}
		scheduledPollHandle = window.setTimeout(tick, scheduledPollIntervalMs)
	}
	scheduledPollHandle = window.setTimeout(tick, scheduledPollIntervalMs)
}

function stopScheduledCompletionsPoll() {
	if (scheduledPollHandle !== null) {
		clearTimeout(scheduledPollHandle)
		scheduledPollHandle = null
	}
}

function sendInitialMessageFromQuery() {
	const q = route.query
	let mentions: any[] = []
	try {
		const raw = typeof q.mentions === 'string' ? decodeURIComponent(q.mentions) : ''
		if (raw) mentions = JSON.parse(raw)
	} catch {}
	const mode = typeof q.mode === 'string' ? q.mode : 'chat'
	const model_id = typeof q.model_id === 'string' ? q.model_id : null
	const reasoning_effort = typeof q.reasoning_effort === 'string' ? q.reasoning_effort : null
	// Images attached in the composer before this report existed. They are
	// already on the report row; this only lets the first user bubble show
	// its chips instead of appearing bare until a reload.
	let files: any[] = []
	try {
		const rawFiles = typeof q.files === 'string' ? decodeURIComponent(q.files) : ''
		if (rawFiles) files = JSON.parse(rawFiles)
	} catch {}
	const text = q.new_message as string
	// A brand-new report has nothing older to page in. The first
	// loadCompletions normally settles this, but it yields to the live stream
	// started below, so hasMore would keep its optimistic default. Scrolling
	// within the short transcript would then "load older" — the server's
	// copy of this very turn — and show it twice until the [DONE] reload.
	hasMore.value = false
	const { new_message, mentions: _m, mode: _mo, model_id: _mi, reasoning_effort: _re, files: _f, ...rest } = q
	router.replace({ query: rest })
	onSubmitCompletion({ text, mentions, mode, model_id: model_id || undefined, reasoning_effort: reasoning_effort || null, files })
}

// `?prefill=1`: see onMounted. The text itself waits in sessionStorage under
// `bow.prefill:<report id>` (utils/composerPrefill.ts), never in the URL: it
// names tables and columns, and a URL is sent to the server on a reload and
// kept in the browser history. Read once, then removed. Also watched, for a
// navigation that reuses this page (from one conversation to another).
async function applyPrefillFromQuery() {
	if (!route.query.prefill) return
	const text = takeComposerPrefill(String(route.params.id || ''))
	const { prefill: _p, ...rest } = route.query
	router.replace({ query: rest })
	if (!text) return
	prefillText.value = ''
	await nextTick()
	prefillText.value = text
}
watch(() => route.query.prefill, (v) => { if (v) applyPrefillFromQuery() })

onMounted(async () => {
	// First prompt of a report just created from a draft (PromptBoxV2's
	// createReport). Send it before any load: the report is new, so nothing
	// below is needed first, and waiting on them is pure lag before the
	// answer starts. loadCompletions sees the live stream and leaves the
	// optimistic messages alone. The query is stripped so a reload or a
	// back-navigation can never send it a second time.
	if (route.query.new_message) sendInitialMessageFromQuery()

	// Load only the metadata needed to choose the initial workspace. Conversation,
	// and summary data have independent loading paths so one large
	// payload cannot hold the entire report page behind a full-screen spinner.
	const workspaceLoads = Promise.all([
		loadReport(),
		checkHasArtifacts(),
		loadScheduledPrompts()
	])
	const slowLoads = loadCompletions()
	setActiveReport(String(report_id)) // stream events for the open report never flag unread
	touchViewed()
	slowLoads.then(() => touchViewed()).catch(() => {})
	// Land at the bottom as soon as the conversation renders — not after the
	// slower workspace/summary loads below. Forcing it later re-engaged
	// following and yanked a reader who had already scrolled up back down.
	slowLoads.then(() => scheduleInitialScroll()).catch(() => {})

	await workspaceLoads
	// Resolves on the first status read; polling (if any) continues detached.
	await watchForkHydration()

	// Artifact reports load their filtered query/Step data inside ArtifactFrame.
	// Summary data is awaited only when summary is the initial pane.
	const opensSummary = !hasArtifacts.value
		&& ((report.value as any)?.query_count > 0
			|| (report.value as any)?.instruction_count > 0
			|| (report.value as any)?.has_scheduled_prompts)
	if (opensSummary) {
		await loadReportSummary()
	} else {
		window.setTimeout(() => {
			void loadReportSummary()
		}, 250)
	}

	// Auto-open right pane based on report metadata (available immediately from loadReport)
	// Skip auto-open in Excel mode — the taskpane is too narrow for split screen
	if (!isExcel.value) {
		// Opened on a broadcast (?broadcast=): keep that panel in front.
		if (panelBroadcastId.value) {
			isSplitScreen.value = true
			rightPanelView.value = 'broadcast'
			leftPanelWidth.value = Math.round(window.innerWidth * 0.45)
			collapseSidebar()
		} else if (hasArtifacts.value || (report.value as any)?.artifact_count > 0) {
			isSplitScreen.value = true
			rightPanelView.value = 'artifact'
			leftPanelWidth.value = Math.round(window.innerWidth * 0.37)
			collapseSidebar()
		} else if ((report.value as any)?.query_count > 0 || (report.value as any)?.instruction_count > 0 || (report.value as any)?.has_scheduled_prompts) {
			isSplitScreen.value = true
			rightPanelView.value = 'summary'
			leftPanelWidth.value = Math.round(window.innerWidth * 0.55)
		}
	}

	await slowLoads

	if (route.query.prompt && messages.value.length == 0) {
		// Pre-fill the prompt box without submitting (e.g. a training session draft).
		prefillText.value = route.query.prompt as string
	}
	// `prefill` fills the box in a conversation that already has messages too
	// (a dashboard's edit conversation, opened from "Fix with the agent"),
	// never sends, and is read once so a reload does not fill it again.
	applyPrefillFromQuery()

	// If a system message is still in progress (after refresh), re-attach to
	// its live SSE stream (watch endpoint); polling remains only as fallback.
	if (!isStreaming.value) {
		const inProgress = getLastInProgressSystem()
		if (inProgress) startWatchStream(String(inProgress.id))
	}
	document.addEventListener('visibilitychange', onStreamVisibilityChange)

	// Start background poll for new scheduled completions
	startScheduledCompletionsPoll()

    window.addEventListener('resize', followScrollToBottom)
})

</script>

<style scoped>
/* One spacing rule for both directions; hidden event rows add no gaps. */
.transcript-message:has(> *) ~ .transcript-message:has(> *) {
  margin-block-start: 2rem;
}
/* The user metadata row already adds separation above the answer. */
.transcript-message[data-message-role="user"] + .transcript-message[data-message-role="system"] {
  margin-block-start: 1rem;
}

.overflow-y-auto {
	overflow-y: auto !important;
}

/* Thinking box - collapsible reasoning */
.thinking-box {
	margin: 0;
}
.grouped-thinking {
    margin-block: 8px;
    padding-inline-start: 16px;
}

.thinking-header {
	display: flex;
	align-items: center;
	cursor: pointer;
	font-size: var(--bow-chat-font-size);
	line-height: var(--bow-chat-line-height);
	font-weight: 400;
	color: #6b7280;
	user-select: none;
}

.thinking-header:hover {
	color: rgb(var(--color-gray-700, 55 65 81));
}

.thinking-content {
	padding-block: 4px;
	padding-inline-start: 10px;
	padding-inline-end: 0;
	margin-top: 2px;
	margin-bottom: 4px;
	border-inline-start: 1px dashed #e5e7eb;
	font-size: 12px !important;
	line-height: 1.4;
	color: #6b7280;
}

.thinking-content :deep(*) {
	font-size: 12px !important;
	line-height: 1.4 !important;
}

.thinking-content :deep(.markdown-content) {
	--typewriter-fade-duration: 180ms;
	--stream-update-fade-duration: 180ms;
	font-size: 12px !important;
	line-height: 1.4 !important;
}

.thinking-content :deep(p) {
	font-size: 12px !important;
	margin: 0;
}

/* Tool execution - clear visual separation */
.tool-execution-container {
    margin: 0;
}
/* The transcript owns outer spacing; tool components own their interiors. */
.tool-execution-container > :deep(*) {
    margin-block: 0;
}
.response-block-body {
    display: flex;
    flex-direction: column;
    gap: 8px;
}
.response-block:has(> [data-testid="block-group-header"], > .block-content, > .response-block-body:not([style*="display: none"]) > :is(.thinking-box, .block-content, .run-step, .tool-execution-container, .tool-preview))
~ .response-block:has(> [data-testid="block-group-header"], > .block-content, > .response-block-body:not([style*="display: none"]) > :is(.thinking-box, .block-content, .run-step, .tool-execution-container, .tool-preview)) {
    margin-block-start: var(--response-block-gap, 16px);
}
.response-block:has(> [data-testid="block-group-header"]) > .response-block-body:not([style*="display: none"]) {
    margin-block-start: 8px;
}
.response-block.activity-only + .response-block.activity-only {
    --response-block-gap: 8px;
}

/* Activity stays compact; the answer keeps the larger separation. */
.response-block.run-activity {
    --response-block-gap: 6px;
}
.response-block.run-activity .tool-execution-container {
    margin-block-start: 0;
}
/* Group members use a tighter rhythm than separate transcript messages. */
.response-block.run-group-member + .response-block.run-group-member {
    --response-block-gap: 2px;
}
/* Activity and the answer share one left edge. */
.response-block.run-activity + .response-block:not(.run-activity) {
    margin-block-start: 20px;
}
.tool-preview > :deep(*) {
    margin-block: 0;
}

/* Block content - assistant messages */
.block-content {
	margin-bottom: 0;
	font-size: 13px;
}

/* Minimal typography akin to CompletionMessageComponent; append-only text
   entrance timing. */
.markdown-wrapper :deep(.markdown-content) {
    font-size: var(--bow-chat-font-size);
    line-height: var(--bow-chat-line-height);
    --typewriter-fade-duration: 180ms;
    --stream-update-fade-duration: 180ms;
    --typewriter-fade-ease: ease-out;
    --stream-update-fade-ease: ease-out;
    --list-item-marker: currentColor;
    --list-item-counter-marker: currentColor;
    contain: content;

    /* Code blocks (fenced with ```) — always LTR regardless of surrounding direction */
	pre {
		@apply bg-gray-50 p-4 rounded-lg mb-4 overflow-x-auto;
		white-space: pre-wrap;
		word-wrap: break-word;
		direction: ltr;
		unicode-bidi: isolate;
		text-align: left;
	}
	pre code {
		/* Reset inline code styles for code blocks */
		background: none;
		padding: 0;
		border-radius: 0;
		font-size: var(--bow-chat-font-size-2);
		line-height: 1.5;
		display: block;
		white-space: pre-wrap;
		word-wrap: break-word;
	}
	/* Inline code (single backticks) */
	code {
		@apply bg-gray-100 px-1.5 py-0.5 rounded font-mono;
		font-size: var(--bow-chat-font-size-2);
		color: rgb(var(--color-gray-700, 55 65 81));
		unicode-bidi: isolate;
		direction: ltr;
	}
	/* Links (source documents, emails, monday items) must read as links:
	   colored + underlined, opening in a new tab (markstream sets target). */
	a {
		@apply text-blue-600 underline decoration-blue-300 underline-offset-2 relative;
		transition: color 0.15s ease;
		overflow-wrap: anywhere;
	}
	a:hover {
		@apply text-blue-800 decoration-blue-600;
	}
	a::before {
		content: '';
		position: absolute;
		/* logical side so the hover icon sits before the link in RTL too */
		inset-inline-start: -18px;
		top: 50%;
		transform: translateY(-50%);
		width: 14px;
		height: 14px;
		background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' fill='none' viewBox='0 0 24 24' stroke-width='1.5' stroke='%236b7280'%3E%3Cpath stroke-linecap='round' stroke-linejoin='round' d='M13.5 6H5.25A2.25 2.25 0 003 8.25v10.5A2.25 2.25 0 005.25 21h10.5A2.25 2.25 0 0018 18.75V10.5m-10.5 6L21 3m0 0h-5.25M21 3v5.25'/%3E%3C/svg%3E");
		background-size: contain;
		background-repeat: no-repeat;
		opacity: 0;
		transition: opacity 0.15s ease;
	}
	a:hover::before {
		opacity: 1;
	}
	blockquote { @apply border-s-4 border-gray-200 ps-4 italic my-4; unicode-bidi: plaintext; }

	/* useMarkdownAutoDir stamps an explicit dir (dominant-direction estimate)
	   on these blocks; once stamped, isolate replaces plaintext so the stamped
	   dir governs alignment — plaintext keeps re-resolving from the first
	   strong character, which is exactly what mis-aligns an RTL sentence that
	   opens with a Latin token (see composables/useMarkdownAutoDir.ts). */
	:where(p, h1, h2, h3, h4, h5, h6, ul, ol, li, blockquote, table, th, td):is([dir="rtl"], [dir="ltr"]) {
		unicode-bidi: isolate;
	}
}

/* ─── Dark mode: markdown answer body ──────────────────────────────────────
   Every surface above is a hardcoded light literal (bg-white tables, bg-gray-50
   code slabs, text-gray-900 links), so on a dark page the answer renders white
   slabs with near-invisible text. Mirrors the palette in InstructionText.vue.

   The `.dark` class lives on <html> (Tailwind darkMode: 'class'), outside this
   component's scope, so — as in ChangelogModal/InstructionEditor — these are
   authored as :global and matched by the component's own wrapper classes.
   A `:global(.dark) .markdown-wrapper :deep(...)` prefix compiles to an
   invalid selector and silently drops. `.markdown-wrapper` stays in the chain
   because the light rules above compile to
   `.markdown-wrapper[data-v-…] .markdown-content <el>` — three class-level
   units — so a `.dark .markdown-content <el>` override would lose on
   specificity instead of winning by source order. */
:global(.dark .markdown-wrapper .markdown-content pre) {
	background-color: rgb(var(--color-gray-800, 31 41 55));
}
:global(.dark .markdown-wrapper .markdown-content code) {
	background-color: rgb(var(--color-gray-700, 55 65 81));
	color: #e5e7eb;
}
:global(.dark .markdown-wrapper .markdown-content pre code) {
	background: none;
	color: #e5e7eb;
}
:global(.dark .markdown-wrapper .markdown-content a) {
	color: #93c5fd;
}
:global(.dark .markdown-wrapper .markdown-content a:hover) {
	color: #bfdbfe;
}
:global(.dark .markdown-wrapper .markdown-content blockquote) {
	border-color: rgb(var(--color-gray-600, 75 85 99));
}



/* The turn just sent rises into place as the view eases it to the top. */
/* Fade only the avatar and model label, without shifting the response. */
@keyframes completion-enter {
  from { opacity: 0; }
  to { opacity: 1; }
}
.completion-enter {
  animation: completion-enter 180ms ease-out both;
}
@media (prefers-reduced-motion: reduce) {
  .completion-enter { animation: none; }
}

/* ⌘K jump target: a brief tint that fades out. */
@keyframes message-search-hit {
  0%, 35% { background-color: rgb(250 204 21 / 0.22); }
  100% { background-color: transparent; }
}
.message-search-hit {
  border-radius: 0.5rem;
  animation: message-search-hit 2s ease-out both;
}
@media (prefers-reduced-motion: reduce) {
  .message-search-hit { animation: none; outline: 2px solid rgb(250 204 21 / 0.6); outline-offset: 4px; }
}

@keyframes turn-enter {
  from { opacity: 0; transform: translateY(12px); }
  to { opacity: 1; transform: none; }
}
.turn-enter {
  animation: turn-enter 260ms ease-out both;
}
@media (prefers-reduced-motion: reduce) {
  .turn-enter { animation: none; }
  .markdown-wrapper :deep(.typewriter-enter-active) { transition: none !important; }
  .markdown-wrapper :deep(.text-node-stream-delta),
  .thinking-content :deep(.text-node-stream-delta) { animation: none !important; opacity: 1; }
}

/* Compact mode (Excel add-in) — smaller text throughout.
   The ramp follows rather than being bypassed: re-pointing the chat font
   one step down keeps the Excel pane at the 13px/12px it had, including
   the tool-card headers that now take `text-chat-2`, without a second set
   of rules that can drift from the first. */
.compact-messages {
	--bow-chat-font-size: 0.8125rem; /* 13px */
}
.compact-messages .block-content {
	font-size: 13px;
}
.compact-messages .markdown-wrapper :deep(.markdown-content) {
	font-size: 13px;
}
.compact-messages .markdown-wrapper :deep(.markdown-content pre code) {
	font-size: 12px;
}
.compact-messages .markdown-wrapper :deep(.markdown-content code) {
	font-size: 12px;
}
.compact-messages .thinking-header {
	font-size: 11px;
}
.compact-messages .thinking-content,
.compact-messages .thinking-content :deep(*),
.compact-messages .thinking-content :deep(.markdown-content),
.compact-messages .thinking-content :deep(p) {
	font-size: 11px !important;
}
.compact-messages li {
	font-size: 13px;
}

/* A pasted payload (JSON, a URL, a log line) can hold hundreds of characters
   with no break opportunity. `anywhere`, unlike `break-word`, also lowers the
   bubble's min-content width, so the flex column around it can shrink to the
   transcript instead of stretching it sideways. */
.user-bubble {
	min-width: 0;
	max-width: 100%;
	overflow-wrap: anywhere;
}

/*
 * Chat reading size.
 *
 * One size at every viewport, scaled by the reader's own preference
 * (`--bow-chat-font-size`, default 15px with a 1.6 line height — see
 * assets/css/tokens.css).
 * What this replaces was a `max-width: 767px` block that raised the
 * transcript to 15px on phones only, leaving the desktop transcript on the
 * 14px it inherited from the row's `text-sm` — so the product read *smaller*
 * on the machine people actually work on, and smaller than every comparable
 * chat surface measured.
 *
 * The secondary tiers use --bow-chat-font-size-2 rather than a pinned px
 * value, so a reader who scales up gets larger code and reasoning text too.
 * At the 15px default it is about 14px.
 */
.chat-messages:not(.compact-messages) .block-content,
.chat-messages:not(.compact-messages) .markdown-wrapper :deep(.markdown-content),
/* User bubbles: InstructionText renders .instruction-prose at 13px by
   default, which is the size it wants inside a settings panel, not inside a
   conversation. */
.chat-messages:not(.compact-messages) .user-bubble :deep(.instruction-prose),
.chat-messages:not(.compact-messages) .user-bubble :deep(.whitespace-pre-wrap) {
	font-size: var(--bow-chat-font-size);
	line-height: var(--bow-chat-line-height);
}
.chat-messages:not(.compact-messages) .markdown-wrapper :deep(.markdown-content pre code),
.chat-messages:not(.compact-messages) .markdown-wrapper :deep(.markdown-content code) {
	font-size: var(--bow-chat-font-size-2);
}
/* Collapsible reasoning stays secondary, but readable */
.chat-messages:not(.compact-messages) .thinking-header {
	font-size: var(--bow-chat-font-size-2);
}
.chat-messages:not(.compact-messages) .thinking-content,
.chat-messages:not(.compact-messages) .thinking-content :deep(*),
.chat-messages:not(.compact-messages) .thinking-content :deep(.markdown-content),
.chat-messages:not(.compact-messages) .thinking-content :deep(p) {
	font-size: var(--bow-chat-font-size-2) !important;
}


/* Identity and content share one row, mirrored for RTL responses. */
.assistant-content {
    position: relative;
}


@keyframes shimmer {
	0% { background-position: -100% 0; }
	100% { background-position: 100% 0; }
}

/* Shimmering label for an in-progress block group (matches the running
   state of the per-tool components, e.g. InspectDataTool). */
.tool-shimmer {
	animation: shimmer 1.6s linear infinite;
	background: linear-gradient(90deg, rgba(0,0,0,0) 0%, rgba(160,160,160,0.15) 50%, rgba(0,0,0,0) 100%);
	background-size: 300% 100%;
	background-clip: text;
}

/* Add fade transitions */
.fade-enter-active,
.fade-leave-active {
	transition: opacity 0.3s ease;
}

.fade-enter-from,
.fade-leave-to {
	opacity: 0;
}


/* Minimal shimmer for reconnect banner */
.poll-shimmer {
	background: linear-gradient(90deg, #888 0%, #999 25%, #ccc 50%, #999 75%, #888 100%);
	background-size: 200% 100%;
	-webkit-background-clip: text;
	background-clip: text;
	color: transparent;
	animation: shimmer 2s linear infinite;
	font-weight: 400;
	opacity: 1;
}
</style>
