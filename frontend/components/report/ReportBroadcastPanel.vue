<template>
  <!-- The Broadcast tab: a white card in the side pane, like a file preview.
       Header, a one-glance summary (setup folds open on Edit), the run, every
       recipient's message, and a footer that keeps approval in reach. -->
  <div class="h-full min-h-0 p-3 flex flex-col">
    <div class="flex-1 min-h-0 flex flex-col bg-white dark:bg-gray-900 rounded-xl border border-black/[0.08] dark:border-gray-800 overflow-hidden" data-testid="broadcast-panel">
      <!-- Picker when the report has several broadcasts -->
      <div v-if="items.length > 1" class="px-3 pt-2 flex items-center gap-1 overflow-x-auto border-b border-gray-100 dark:border-gray-800 pb-2">
        <button
          v-for="b in items" :key="b.id"
          class="text-xs px-2 py-1 rounded-md flex-shrink-0"
          :class="b.id === currentId ? 'bg-gray-100 dark:bg-gray-800 text-gray-900 dark:text-gray-100' : 'text-ink-muted hover:bg-gray-50 dark:hover:bg-gray-800'"
          @click="select(b.id)"
        ><bdi>{{ b.title }}</bdi></button>
      </div>

      <div v-if="loading && !bc" class="flex-1 flex items-center justify-center"><Spinner class="w-4 h-4" /></div>
      <div v-else-if="!bc" class="flex-1 flex items-center justify-center text-xs text-ink-muted px-6 text-center" data-testid="broadcast-panel-empty">
        {{ $t('broadcasts.panel.empty') }}
      </div>

      <template v-else>
        <!-- Header -->
        <div class="px-4 pt-3 pb-2.5 flex items-start gap-2.5 border-b border-gray-100 dark:border-gray-800">
          <span class="w-8 h-8 rounded-lg bg-blue-50 dark:bg-blue-950/50 text-blue-600 dark:text-blue-400 flex items-center justify-center flex-shrink-0">
            <Icon name="heroicons-megaphone" class="w-4 h-4" />
          </span>
          <div class="min-w-0 flex-1">
            <div class="text-sm font-semibold text-gray-900 dark:text-gray-100 truncate" dir="auto" data-testid="broadcast-panel-title">{{ bc.title }}</div>
            <div class="text-xs text-ink-muted flex flex-wrap items-center gap-x-1.5">
              <span class="px-1.5 rounded-full" :class="statusBadge">{{ $t(`broadcasts.status.${bc.status}`) }}</span>
              <span v-if="bc.owner">{{ $t('broadcasts.panel.owner', { name: bc.owner.name || bc.owner.email }) }}</span>
              <span>· {{ $t(`broadcasts.roles.${bc.role}`) }}</span>
              <span>· v{{ bc.version }}</span>
            </div>
          </div>
          <UDropdown v-if="canEdit" :items="menuItems" :popper="{ placement: 'bottom-end' }">
            <button class="p-1 rounded hover:bg-gray-100 dark:hover:bg-gray-800 text-ink-muted" data-testid="broadcast-panel-menu"><Icon name="heroicons-ellipsis-horizontal" class="w-4 h-4" /></button>
          </UDropdown>
        </div>

        <div class="flex-1 min-h-0 overflow-y-auto">
          <div v-if="error" class="mx-4 mt-3 text-xs text-red-600 rounded-md bg-red-50 dark:bg-red-950/40 px-2.5 py-1.5" data-testid="broadcast-panel-error" dir="auto">{{ error }}</div>
          <div v-if="notice" class="mx-4 mt-3 text-xs text-emerald-700 dark:text-emerald-400 rounded-md bg-emerald-50 dark:bg-emerald-950/40 px-2.5 py-1.5" data-testid="broadcast-panel-notice">{{ notice }}</div>

          <div v-if="newer" class="mx-4 mt-3 text-xs text-amber-700 dark:text-amber-400 rounded-md bg-amber-50 dark:bg-amber-950/40 px-2.5 py-1.5" data-testid="broadcast-panel-newer">
            {{ $t('broadcasts.panel.newer') }}
            <button class="underline font-medium" data-testid="broadcast-panel-load-newer" @click="loadOne(bc.id)">{{ $t('broadcasts.panel.loadNewer') }}</button>
          </div>

          <!-- Summary -->
          <div class="px-4 py-3 text-xs space-y-1" data-testid="broadcast-summary">
            <div class="flex items-start gap-2">
              <div class="min-w-0 flex-1 text-gray-800 dark:text-gray-200">
                <span class="font-medium">{{ $t('broadcasts.panel.summaryTo', { n: fmtNum(run?.to_send ?? 0) }, run?.to_send ?? 0) }}</span>
                <span v-if="whoLine" class="text-ink-muted"> · <bdi>{{ whoLine }}</bdi></span>
                <span class="text-ink-muted"> · {{ channelsLine }}</span>
              </div>
              <button
                class="flex-shrink-0 text-xs text-blue-600 dark:text-blue-400 hover:underline inline-flex items-center gap-0.5"
                :aria-expanded="setupOpen"
                data-testid="broadcast-edit-setup"
                @click="setupOpen = !setupOpen"
              >{{ setupOpen ? $t('broadcasts.panel.hideSetup') : (canEdit ? $t('broadcasts.panel.editSetup') : $t('broadcasts.panel.viewSetup')) }}<Icon :name="setupOpen ? 'heroicons-chevron-up' : 'heroicons-chevron-down'" class="w-3.5 h-3.5" /></button>
            </div>
            <div class="text-ink-muted flex flex-wrap items-center gap-x-1.5">
              <span v-if="bc.model" data-testid="broadcast-summary-model">{{ $t('broadcasts.panel.writtenBy', { model: bc.model.name }) }}</span>
              <span v-else>{{ $t('broadcasts.panel.fromTemplate') }}</span>
              <span v-if="run?.data_at">· {{ $t('broadcasts.panel.dataAt', { time: fmtTime(run.data_at) }) }}</span>
              <span v-if="run?.stale && run?.is_open" class="text-amber-600">· {{ $t('broadcasts.panel.stale') }}</span>
              <span v-if="bc.run_as_recipient" class="inline-flex items-center gap-0.5 text-emerald-700 dark:text-emerald-400" data-testid="broadcast-run-as-recipient">
                · <Icon name="heroicons-shield-check" class="w-3.5 h-3.5" />{{ $t('broadcasts.panel.runAsRecipient') }}
              </span>
            </div>
          </div>

          <!-- Setup (folded) -->
          <div v-if="setupOpen" class="border-t border-gray-100 dark:border-gray-800" data-testid="broadcast-setup">
            <!-- Who -->
            <section class="px-4 py-3 space-y-1.5 text-xs">
              <div class="text-2xs font-medium uppercase tracking-wide text-ink-muted">{{ $t('broadcasts.panel.who') }}</div>
              <div v-if="bc.recipients_step_id" class="flex gap-2">
                <span class="text-ink-muted w-24 flex-shrink-0">{{ $t('broadcasts.panel.recipients') }}</span>
                <span class="min-w-0"><bdi>{{ stepTitle(bc.recipients_step_id) }}</bdi> · <code class="text-[11px]">{{ bc.key_column }}</code><template v-if="bc.match_attribute"> → <code class="text-[11px]">{{ bc.match_attribute }}</code></template></span>
              </div>
              <div v-if="(bc.audience_groups || []).length || (bc.audience_users || []).length" class="flex gap-2">
                <span class="text-ink-muted w-24 flex-shrink-0">{{ $t('broadcasts.panel.audience') }}</span>
                <span class="min-w-0 flex flex-wrap gap-1" data-testid="broadcast-audience">
                  <span v-for="g in bc.audience_groups" :key="g.id" class="px-1.5 rounded bg-gray-100 dark:bg-gray-800 inline-flex items-center gap-0.5"><Icon name="heroicons-user-group" class="w-3 h-3" /><bdi>{{ g.name }}</bdi></span>
                  <span v-for="u in bc.audience_users" :key="u.id" class="px-1.5 rounded bg-gray-100 dark:bg-gray-800"><bdi>{{ u.name || u.email }}</bdi><bdi v-if="u.name && u.email" class="text-ink-muted"> · {{ u.email }}</bdi></span>
                </span>
              </div>
              <div v-if="(bc.shared_step_ids || []).length" class="flex gap-2">
                <span class="text-ink-muted w-24 flex-shrink-0">{{ $t('broadcasts.panel.shared') }}</span>
                <span class="min-w-0">{{ bc.shared_step_ids.map(stepTitle).join(', ') }}</span>
              </div>
              <div v-for="d in bc.details || []" :key="d.step_id" class="flex gap-2">
                <span class="text-ink-muted w-24 flex-shrink-0">{{ d.mode === 'inline' ? $t('broadcasts.panel.detailInline') : $t('broadcasts.panel.detailFile') }}</span>
                <span class="min-w-0"><bdi>{{ stepTitle(d.step_id) }}</bdi> · <code class="text-[11px]">{{ d.key_column }}</code></span>
              </div>
            </section>

            <!-- Message -->
            <section class="px-4 py-3 space-y-2 text-xs border-t border-gray-100 dark:border-gray-800">
              <div class="text-2xs font-medium uppercase tracking-wide text-ink-muted">{{ $t('broadcasts.panel.message') }}</div>
              <label class="block">
                <span class="text-ink-muted">{{ $t('broadcasts.panel.subject') }}</span>
                <input v-model="draft.subject" :disabled="!canEdit" class="mt-0.5 w-full rounded-md border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-2 py-1" dir="auto" data-testid="broadcast-subject" />
              </label>
              <label class="block">
                <span class="text-ink-muted">{{ $t('broadcasts.panel.aiPrompt') }}</span>
                <textarea v-model="draft.ai_prompt" :disabled="!canEdit" rows="3" class="mt-0.5 w-full rounded-md border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-2 py-1 resize-y" dir="auto" data-testid="broadcast-ai-prompt"></textarea>
              </label>
              <label class="block">
                <span class="text-ink-muted">{{ $t('broadcasts.panel.template') }}</span>
                <textarea v-model="draft.template" :disabled="!canEdit" rows="3" class="mt-0.5 w-full rounded-md border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-2 py-1 font-mono text-[11px] resize-y" dir="auto" data-testid="broadcast-template"></textarea>
                <span class="text-ink-muted">{{ $t('broadcasts.panel.templateHint') }}</span>
              </label>
              <div class="flex items-center gap-2">
                <div v-if="draft.ai_prompt" class="flex items-center gap-1.5 min-w-0" data-testid="broadcast-model">
                  <span class="text-ink-muted">{{ $t('broadcasts.panel.model') }}</span>
                  <ModelSelector
                    v-if="canEdit"
                    :model-value="bc.llm_model_id || null"
                    :default-label="fallbackModelLabel"
                    :default-hint="$t('broadcasts.panel.modelDefaultHint')"
                    :show-effort="false"
                    @update:model-value="setModel"
                  />
                  <span v-else class="text-gray-700 dark:text-gray-300">{{ bc.model?.name || fallbackModelLabel }}</span>
                  <Spinner v-if="busyAction === 'model'" class="w-3 h-3" />
                </div>
                <span class="flex-1"></span>
                <button v-if="canEdit" class="px-2.5 py-1 rounded-md border border-gray-200 dark:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800 disabled:opacity-50 inline-flex items-center gap-1" :disabled="busy" data-testid="broadcast-remake" @click="remake">
                  <Spinner v-if="busyAction === 'remake'" class="w-3 h-3" />{{ messageChanged ? $t('broadcasts.panel.saveRemake') : $t('broadcasts.panel.remake') }}
                </button>
              </div>
            </section>

            <!-- Where & when -->
            <section class="px-4 py-3 space-y-2 text-xs border-t border-gray-100 dark:border-gray-800" data-testid="broadcast-schedule">
              <div class="text-2xs font-medium uppercase tracking-wide text-ink-muted">{{ $t('broadcasts.panel.whereWhen') }}</div>
              <div class="flex gap-2">
                <span class="text-ink-muted w-24 flex-shrink-0">{{ $t('broadcasts.panel.channels') }}</span>
                <span class="flex flex-wrap gap-3">
                  <label v-for="c in allChannels" :key="c" class="inline-flex items-center gap-1" :class="!canEdit || !channelAllowed(c) ? 'opacity-50' : ''">
                    <input type="checkbox" class="rounded" :checked="bc.channels.includes(c)" :disabled="!canEdit || !channelAllowed(c) || busy" :data-testid="`broadcast-channel-${c}`" @change="toggleChannel(c)" />
                    {{ $t(`broadcasts.channels.${c}`) }}
                  </label>
                </span>
              </div>
              <div v-if="bc.channels.includes('email') && perms?.email_configured === false" class="flex gap-2" data-testid="broadcast-email-no-smtp">
                <span class="w-24 flex-shrink-0" />
                <span class="text-amber-700 dark:text-amber-400" dir="auto">{{ $t('broadcasts.panel.emailNoSmtp') }}</span>
              </div>
              <div class="flex gap-2 items-start" data-testid="broadcast-schedule-row">
                <span class="text-ink-muted w-24 flex-shrink-0 pt-1">{{ $t('broadcasts.panel.schedule') }}</span>
                <div class="min-w-0 flex-1 space-y-2">
                  <!-- What is saved, in words, with the next send in the zone it fires in. -->
                  <div class="flex flex-wrap items-center gap-x-2 gap-y-1 pt-1">
                    <span v-if="savedCron" class="text-ink-2" data-testid="broadcast-schedule-label">{{ getCronLabel(savedCron) }}</span>
                    <span v-else class="text-ink-muted" data-testid="broadcast-schedule-label">{{ $t('broadcasts.panel.noSchedule') }}</span>
                    <span v-if="savedCron && bc.schedule?.next_run_at" class="text-ink-muted" data-testid="broadcast-next-send">
                      · {{ $t('broadcasts.panel.nextSend', { date: fmtInZone(bc.schedule.next_run_at, scheduleZone) }) }}
                    </span>
                    <button v-if="canEdit && !scheduleOpen" type="button" class="text-blue-600 dark:text-blue-400 hover:underline" data-testid="broadcast-schedule-edit" @click="openSchedule">
                      {{ savedCron ? $t('scheduledPrompt.changeTime') : $t('broadcasts.panel.addSchedule') }}
                    </button>
                  </div>

                  <div v-if="canEdit && scheduleOpen" class="space-y-2 rounded-md border border-gray-200 dark:border-gray-700 p-2" data-testid="broadcast-schedule-builder">
                    <div class="flex flex-wrap items-center gap-1.5">
                      <span>{{ $t('scheduledPrompt.every') }}</span>
                      <select v-model="sched.interval" class="rounded border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-1.5 py-1" data-testid="broadcast-schedule-interval">
                        <option value="day">{{ $t('scheduledPrompt.intervalDay') }}</option>
                        <option value="week">{{ $t('scheduledPrompt.intervalWeek') }}</option>
                        <option value="month">{{ $t('scheduledPrompt.intervalMonth') }}</option>
                      </select>
                      <template v-if="sched.interval === 'week'">
                        <span>{{ $t('scheduledPrompt.on') }}</span>
                        <span class="inline-flex items-center gap-1">
                          <button v-for="d in weekdays" :key="d.value" type="button" :title="d.label" :aria-pressed="sched.days.includes(d.value)"
                            class="flex items-center justify-center w-6 h-6 rounded-full text-2xs font-medium border transition-colors"
                            :class="sched.days.includes(d.value) ? 'bg-blue-600 text-white border-blue-500' : 'bg-white dark:bg-gray-900 text-gray-500 dark:text-gray-400 border-gray-200 dark:border-gray-700 hover:border-gray-300'"
                            :data-testid="`broadcast-schedule-day-${d.value}`" @click="toggleDay(d.value)">{{ d.short }}</button>
                        </span>
                      </template>
                      <template v-if="sched.interval === 'month'">
                        <div class="basis-full order-last flex items-start gap-2">
                        <span class="pt-1">{{ $t('broadcasts.panel.onDates') }}</span>
                        <span class="grid grid-cols-[repeat(7,1.75rem)] gap-1" data-testid="broadcast-schedule-dom">
                          <button v-for="d in 28" :key="d" type="button" :aria-pressed="sched.daysOfMonth.includes(d)"
                            class="flex items-center justify-center w-7 h-6 rounded text-2xs font-medium border transition-colors"
                            :class="sched.daysOfMonth.includes(d) ? 'bg-blue-600 text-white border-blue-500' : 'bg-white dark:bg-gray-900 text-gray-500 dark:text-gray-400 border-gray-200 dark:border-gray-700 hover:border-gray-300'"
                            :data-testid="`broadcast-schedule-dom-${d}`" @click="toggleDate(d)">{{ d }}</button>
                        </span>
                        </div>
                      </template>
                      <span>{{ $t('scheduledPrompt.at') }}</span>
                      <select v-model.number="sched.hour" class="rounded border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-1.5 py-1" data-testid="broadcast-schedule-hour">
                        <option v-for="h in 24" :key="h - 1" :value="h - 1">{{ String(h - 1).padStart(2, '0') }}:{{ String(sched.minute).padStart(2, '0') }}</option>
                      </select>
                      <span class="text-ink-muted" data-testid="broadcast-schedule-zone">({{ scheduleZone }})</span>
                    </div>
                    <div v-if="unsupportedCron" class="text-amber-700 dark:text-amber-400" dir="auto" data-testid="broadcast-schedule-replaces">
                      {{ $t('broadcasts.panel.scheduleReplaces', { cron: savedCron }) }}
                    </div>

                    <fieldset class="space-y-1">
                      <legend class="text-ink-muted mb-1">{{ $t('broadcasts.panel.eachRun') }}</legend>
                      <label class="flex items-start gap-1.5">
                        <input v-model="scheduleMode" type="radio" value="saved" class="mt-0.5" data-testid="broadcast-schedule-mode-saved" />
                        <span><span class="text-ink-2">{{ $t('broadcasts.panel.modeSaved') }}</span> <span class="text-ink-muted">— {{ $t('broadcasts.panel.modeSavedHint') }}</span></span>
                      </label>
                      <label class="flex items-start gap-1.5">
                        <input v-model="scheduleMode" type="radio" value="agent" class="mt-0.5" data-testid="broadcast-schedule-mode-agent" />
                        <span><span class="text-ink-2">{{ $t('broadcasts.panel.modeAgent') }}</span> <span class="text-ink-muted">— {{ $t('broadcasts.panel.modeAgentHint') }}</span></span>
                      </label>
                    </fieldset>

                    <div class="text-ink-muted">{{ autoSendOn && scheduleMode === 'saved' ? $t('broadcasts.panel.autoSendHint') : $t('broadcasts.panel.scheduleHint') }}</div>
                    <div class="flex flex-wrap items-center gap-2">
                      <button class="px-2 py-1 rounded-md bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50" :disabled="busy" data-testid="broadcast-save-schedule" @click="saveSchedule">
                        {{ $t('broadcasts.panel.saveScheduleAs', { schedule: getCronLabel(draftCron) }) }}
                      </button>
                      <button class="px-2 py-1 rounded-md border border-gray-200 dark:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800" :disabled="busy" @click="scheduleOpen = false">{{ $t('common.cancel') }}</button>
                      <button v-if="savedCron" class="ms-auto px-2 py-1 text-red-600 dark:text-red-400 hover:underline disabled:opacity-50" :disabled="busy" data-testid="broadcast-remove-schedule" @click="removeSchedule">
                        {{ $t('broadcasts.panel.removeSchedule') }}
                      </button>
                    </div>
                  </div>
                </div>
              </div>
              <div class="flex gap-2 items-start" data-testid="broadcast-approver-email-row">
                <span class="text-ink-muted w-24 flex-shrink-0">{{ $t('broadcasts.panel.approvals') }}</span>
                <span class="space-y-0.5">
                  <span v-if="perms?.auto_send_allowed" class="block space-y-0.5 pb-1" data-testid="broadcast-auto-send-row">
                    <label class="inline-flex items-center gap-1" :class="!canToggleAutoSend ? 'opacity-50' : ''">
                      <input type="checkbox" class="rounded" :checked="!!bc.auto_send" :disabled="!canToggleAutoSend || busy"
                        data-testid="broadcast-auto-send" @change="toggleAutoSend" />
                      {{ $t('broadcasts.panel.autoSend') }}
                    </label>
                    <span class="block text-ink-muted" dir="auto" data-testid="broadcast-auto-send-hint">{{ autoSendHint }}</span>
                  </span>
                  <label class="inline-flex items-center gap-1" :class="!canEdit ? 'opacity-50' : ''">
                    <input type="checkbox" class="rounded" :checked="bc.email_approvers !== false" :disabled="!canEdit || busy"
                      data-testid="broadcast-email-approvers" @change="toggleApproverEmail" />
                    {{ $t('broadcasts.panel.emailApprovers') }}
                  </label>
                  <span class="block text-ink-muted" dir="auto">{{ perms?.email_configured === false ? $t('broadcasts.panel.emailApproversNoSmtp') : $t('broadcasts.panel.emailApproversHint') }}</span>
                </span>
              </div>
            </section>

            <!-- Sharing -->
            <section class="px-4 py-3 space-y-1.5 text-xs border-t border-gray-100 dark:border-gray-800" data-testid="broadcast-collaborators">
              <div class="text-2xs font-medium uppercase tracking-wide text-ink-muted">{{ $t('broadcasts.panel.sharing') }}</div>
              <ul class="space-y-1">
                <li v-if="bc.owner" class="flex items-center gap-2"><bdi class="truncate">{{ bc.owner.name || bc.owner.email }}</bdi><span class="text-ink-muted">{{ $t('broadcasts.roles.owner') }}</span></li>
                <li v-for="s in bc.shares || []" :key="s.id" class="flex items-center gap-2">
                  <bdi class="truncate">{{ s.user ? (s.user.name || s.user.email) : s.group?.name }}</bdi>
                  <span class="text-ink-muted">{{ $t(`broadcasts.roles.${s.role}`) }}</span>
                  <span class="flex-1"></span>
                  <button v-if="isOwnerOrManager && s.user && s.role === 'edit'" class="text-ink-muted hover:text-ink-2" :data-testid="`broadcast-transfer-${s.user.email}`" @click="transferTo(s.user)">{{ $t('broadcasts.panel.makeOwner') }}</button>
                  <button v-if="isOwnerOrManager" class="text-ink-muted hover:text-red-500" @click="unshare(s.id)"><Icon name="heroicons-x-mark" class="w-3.5 h-3.5" /></button>
                </li>
              </ul>
              <div v-if="isOwnerOrManager" class="flex items-center gap-1.5">
                <select v-model="shareUserId" class="flex-1 min-w-0 rounded border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-1.5 py-1" data-testid="broadcast-share-user">
                  <option value="">{{ $t('broadcasts.panel.addPerson') }}</option>
                  <option v-for="m in shareCandidates" :key="m.id" :value="m.id">{{ m.name ? `${m.name} (${m.email})` : m.email }}</option>
                </select>
                <select v-model="shareRole" class="rounded border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-1.5 py-1">
                  <option value="edit">{{ $t('broadcasts.roles.edit') }}</option>
                  <option value="view">{{ $t('broadcasts.roles.view') }}</option>
                </select>
                <button class="px-2 py-1 rounded-md border border-gray-200 dark:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800 disabled:opacity-50" :disabled="!shareUserId || busy" data-testid="broadcast-share-add" @click="addShare">{{ $t('broadcasts.panel.add') }}</button>
              </div>
            </section>
          </div>

          <!-- Run -->
          <div v-if="run && !blockedReason" class="px-4 py-2.5 text-xs border-t border-gray-100 dark:border-gray-800 space-y-1.5" data-testid="broadcast-run">
            <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
              <span class="px-1.5 py-0.5 rounded-full" :class="runBadge" data-testid="broadcast-run-status">{{ $t(`broadcasts.runStatus.${run.status}`) }}</span>
              <span v-if="run.send_at && run.status === 'approved'" class="text-gray-600 dark:text-gray-300">{{ $t('broadcasts.panel.sendsAt', { at: fmtDate(run.send_at) }) }}</span>
              <span v-if="run.expires_at && run.is_open && run.status !== 'approved'" class="text-ink-muted">{{ $t('broadcasts.panel.expires', { at: fmtDate(run.expires_at) }) }}</span>
              <span class="flex-1"></span>
              <button v-if="!run.is_open && canEdit" class="px-2.5 py-1 rounded-md border border-gray-200 dark:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800 disabled:opacity-50 inline-flex items-center gap-1" :disabled="busy" data-testid="broadcast-new-run" @click="remake">
                <Spinner v-if="busyAction === 'remake'" class="w-3 h-3" />{{ $t('broadcasts.panel.newRun') }}
              </button>
            </div>
            <div v-if="inProgress || run.status === 'sent' || run.status === 'partially_sent'" data-testid="broadcast-panel-progress">
              <BroadcastChannelProgress :run="run" class="text-gray-600 dark:text-gray-300 mb-1" />
              <div class="h-1.5 rounded-full bg-gray-100 dark:bg-gray-800 overflow-hidden"><div class="h-full bg-blue-500 transition-all duration-500" :style="{ width: pct + '%' }"></div></div>
            </div>
            <div v-if="(run.approvals || []).length && run.status === 'waiting_approval'" class="text-ink-muted">{{ $t('broadcasts.panel.firstApproval') }}</div>
            <div v-if="run.error" class="text-red-500" dir="auto">{{ run.error }}</div>
            <!-- What looks different from the last send (a scheduled run waits on these). -->
            <div v-if="warnings.length && run.is_open" class="rounded-lg bg-amber-50 dark:bg-amber-950/30 text-amber-800 dark:text-amber-300 px-3 py-2 space-y-0.5" data-testid="broadcast-warnings">
              <div class="font-medium">{{ $t('broadcasts.warnings.title') }}</div>
              <div v-for="w in warnings" :key="w.code + (w.params?.title || '')" dir="auto">{{ warningText(w) }}</div>
            </div>
          </div>
          <div v-else-if="canEdit" class="px-4 py-3 border-t border-gray-100 dark:border-gray-800 flex justify-end">
            <button class="text-xs px-2.5 py-1 rounded-md border border-gray-200 dark:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800 disabled:opacity-50 inline-flex items-center gap-1" :disabled="busy" data-testid="broadcast-new-run" @click="remake">
              <Spinner v-if="busyAction === 'remake'" class="w-3 h-3" />{{ $t('broadcasts.panel.newRun') }}
            </button>
          </div>

          <!-- Every recipient's message -->
          <div v-if="run && run.total && !blockedReason" class="border-t border-gray-100 dark:border-gray-800 pt-3">
            <div class="px-4 pb-2 text-2xs font-medium uppercase tracking-wide text-ink-muted">{{ $t('broadcasts.review.messages') }}</div>
            <BroadcastRecipientList
              ref="listRef"
              :key="run.id"
              :run-id="run.id"
              :broadcast-id="bc.id"
              :can-write="canEdit && !!run.is_open && ['sampled', 'waiting_approval'].includes(run.status)"
              :has-slack="hasSlack"
              :ai="!!(bc.message || {}).ai_prompt"
              @counts="(c: any) => listCounts = c"
              @changed="refreshRun"
            />
          </div>
        </div>

        <!-- Approval, always in reach -->
        <div v-if="run && ['sampled', 'waiting_approval'].includes(run.status)" class="border-t border-gray-100 dark:border-gray-800 px-4 py-2.5 text-xs space-y-1.5 bg-white dark:bg-gray-900" data-testid="broadcast-approve-box">
          <template v-if="bc.can_approve">
            <div v-if="blockedReason" class="text-red-600 dark:text-red-400" data-testid="broadcast-no-recipients">
              {{ blockedReason }}
            </div>
            <div v-else-if="blockedCount" class="text-red-600 dark:text-red-400" data-testid="broadcast-approve-blocked">
              {{ $t('broadcasts.failed.blocked', { n: blockedCount }, blockedCount) }}
            </div>
            <div class="flex flex-wrap items-center gap-x-3 gap-y-1.5">
              <label v-if="!blockedReason" class="inline-flex items-center gap-1.5 text-ink-muted">
                <input v-model="later" type="checkbox" class="rounded" data-testid="broadcast-later" />{{ $t('broadcasts.panel.later') }}
                <input v-if="later" v-model="sendAt" type="datetime-local" class="ms-1 rounded border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-1 py-0.5" data-testid="broadcast-send-at" />
              </label>
              <span class="flex-1"></span>
              <button v-if="canEdit" class="px-2.5 py-1 text-ink-muted hover:text-ink-2 disabled:opacity-50" :disabled="busy" data-testid="broadcast-cancel-run" @click="cancelRun">{{ $t('broadcasts.panel.discard') }}</button>
              <button class="px-3 py-1.5 font-medium rounded-md bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50 inline-flex items-center gap-1" :disabled="busy || (later && !sendAt) || blockedCount > 0 || !!blockedReason" data-testid="broadcast-panel-approve" @click="approve">
                <Spinner v-if="busyAction === 'approve'" class="w-3 h-3" />
                {{ later ? $t('broadcasts.panel.approveLater') : $t('tools.createBroadcast.approve', { n: fmtNum(approveCount) }, approveCount) }}
              </button>
            </div>
          </template>
          <div v-else class="text-amber-700 dark:text-amber-400">{{ $t('tools.createBroadcast.noSendPermission') }}</div>
        </div>
        <div v-else-if="run && run.status === 'approved' && canEdit" class="border-t border-gray-100 dark:border-gray-800 px-4 py-2.5 flex justify-end">
          <button class="text-xs px-2.5 py-1 text-ink-muted hover:text-ink-2" data-testid="broadcast-cancel-scheduled" @click="cancelRun">{{ $t('broadcasts.panel.cancelScheduled') }}</button>
        </div>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch, onMounted, onBeforeUnmount } from 'vue'
import Spinner from '~/components/Spinner.vue'
import ModelSelector from '~/components/prompt/ModelSelector.vue'
import BroadcastRecipientList from '~/components/broadcast/BroadcastRecipientList.vue'
import BroadcastChannelProgress from '~/components/broadcast/BroadcastChannelProgress.vue'
import { sampleUsable } from '~/composables/useBroadcasts'
import { buildRecurringCron, parseRecurringCron } from '~/composables/useScheduleBuilder'
import { useBroadcasts, announceBroadcastApproved, announceBroadcastSampled, BROADCAST_RUN_PROGRESS } from '~/composables/useBroadcasts'

const props = defineProps<{ reportId: string, broadcastId?: string | null }>()
const emit = defineEmits<{ (e: 'close'): void }>()
const { t, locale } = useI18n()
const api = useBroadcasts()

const items = ref<any[]>([])
const currentId = ref<string | null>(props.broadcastId || null)
const bc = ref<any>(null)
const run = ref<any>(null)
const samples = ref<any[]>([])
const notSent = ref<any[]>([])
const perms = ref<any>({ channels: {} })
const members = ref<any[]>([])
const loading = ref(false)
const busyAction = ref<string | null>(null)
const busy = computed(() => !!busyAction.value)
const error = ref('')
const notice = ref('')
const review = ref<any>({})
const later = ref(false)
const sendAt = ref('')
const draft = ref({ subject: '', template: '', ai_prompt: '' })
// Schedule: a builder (every day / week / month, at an hour) in
// place of raw cron. A saved cron the builder can't express is shown in words
// and only replaced when someone saves a new one.
const scheduleOpen = ref(false)
const scheduleMode = ref('saved')
// No "weekdays" option: it saves Mon-Fri, which is not the work week
// everywhere (Sun-Thu in Israel). "Week" with the days picked covers it.
const sched = ref<{ interval: 'day' | 'week' | 'month', hour: number, minute: number, days: number[], dayOfMonth: number, daysOfMonth: number[] }>(
  { interval: 'month', hour: 8, minute: 0, days: [0], dayOfMonth: 1, daysOfMonth: [1] })
const shareUserId = ref('')
const shareRole = ref('edit')
const setupOpen = ref(false)
const listRef = ref<any>(null)
const listCounts = ref<Record<string, number>>({})

const allChannels = ['in_app', 'email', 'slack', 'whatsapp']
const canEdit = computed(() => ['owner', 'manage', 'edit'].includes(bc.value?.role))
const isOwnerOrManager = computed(() => ['owner', 'manage'].includes(bc.value?.role))
const hasSlack = computed(() => (bc.value?.channels || []).includes('slack'))
const inProgress = computed(() => run.value && BROADCAST_RUN_PROGRESS.includes(run.value.status))
// A finished run has done its sending, even while WhatsApp copies wait for
// the person to write (the WhatsApp line says so).
const pct = computed(() => ['sent', 'partially_sent', 'failed'].includes(run.value?.status) ? 100
  : run.value?.to_send ? Math.min(100, Math.round(((run.value.sent || 0) + (run.value.failed || 0)) / run.value.to_send * 100)) : 0)
const approveCount = computed(() => run.value?.to_send || 0)
const warnings = computed<any[]>(() => run.value?.warnings || [])
// Nobody to send to (an empty table, an empty audience, no one reachable).
const blockedReason = computed(() => {
  if (!run.value || !run.value.is_open || (run.value.to_send || 0) > 0) return ''
  const code = review.value?.blocked_code || (run.value.total ? 'unreachable' : 'no_rows')
  return t('broadcasts.blocked.title') + ' ' + t(`broadcasts.blocked.${code}`)
})
function warningText(w: any) {
  const k = `broadcasts.warnings.${w.code}`
  const p = { ...(w.params || {}) }
  for (const key of ['before', 'now']) if (typeof p[key] === 'number' && w.code === 'recipients_changed') p[key] = fmtNum(p[key])
  const v = t(k, p)
  return v === k ? (w.text || w.code) : v
}
const messageChanged = computed(() => {
  const m = bc.value?.message || {}
  return (draft.value.subject || '') !== (m.subject || '') || (draft.value.template || '') !== (m.template || '') || (draft.value.ai_prompt || '') !== (m.ai_prompt || '')
})
function usable(s: any) { return sampleUsable(s) }
const failedSamples = computed(() => samples.value.filter(s => !usable(s)))
// Approval waits until nothing written for review has failed.
const blockedCount = computed(() => Math.max(failedSamples.value.length, listCounts.value.failed || 0))
const statusBadge = computed(() => {
  const s = bc.value?.status
  if (s === 'active') return 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-400'
  if (s === 'paused') return 'bg-amber-50 text-amber-700 dark:bg-amber-950/40 dark:text-amber-300'
  return 'bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-300'
})
const whoLine = computed(() => {
  const b = bc.value
  if (!b) return ''
  if (b.recipients_step_id) return stepTitle(b.recipients_step_id)
  return [...(b.audience_groups || []).map((g: any) => g.name), ...(b.audience_users || []).map((u: any) => u.name || u.email)]
    .filter(Boolean).slice(0, 3).join(', ')
})
const channelsLine = computed(() => (bc.value?.channels || []).map((c: string) => t(`broadcasts.channels.${c}`)).join(', '))
function fmtNum(n: number) { return new Intl.NumberFormat(locale.value).format(n || 0) }
function fmtTime(iso: string) {
  try { return new Intl.DateTimeFormat(locale.value, { hour: '2-digit', minute: '2-digit' }).format(new Date(iso.endsWith('Z') || iso.includes('+') ? iso : iso + 'Z')) } catch { return iso }
}
// What "Default" means here: the model the server falls back to (the org's
// broadcast model, else the small default).
const fallbackModelLabel = computed(() => {
  const m = bc.value?.model
  if (m && !m.pinned) return t('broadcasts.panel.modelDefaultNamed', { name: m.name })
  return t('prompts.modelDefault')
})
const runBadge = computed(() => {
  const s = run.value?.status
  if (['sent'].includes(s)) return 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-400'
  if (['failed', 'expired', 'cancelled', 'partially_sent'].includes(s)) return 'bg-red-50 text-red-600 dark:bg-red-950/40 dark:text-red-400'
  if (['writing', 'sending', 'approved'].includes(s)) return 'bg-blue-50 text-blue-700 dark:bg-blue-950/40 dark:text-blue-300'
  return 'bg-amber-50 text-amber-700 dark:bg-amber-950/40 dark:text-amber-300'
})
const shareCandidates = computed(() => {
  const taken = new Set([bc.value?.owner?.id, ...(bc.value?.shares || []).map((s: any) => s.user?.id)])
  return members.value.filter((m: any) => !taken.has(m.id))
})
const menuItems = computed(() => [[
  bc.value?.status === 'paused'
    ? { label: t('broadcasts.panel.resume'), icon: 'i-heroicons-play', click: () => act('resume', () => api.resume(bc.value.id)) }
    : { label: t('broadcasts.panel.pause'), icon: 'i-heroicons-pause', click: () => act('pause', () => api.pause(bc.value.id)) },
  ...(isOwnerOrManager.value ? [{ label: t('broadcasts.panel.delete'), icon: 'i-heroicons-trash', click: removeBroadcast }] : []),
]])

function stepTitle(id: string) { return bc.value?.step_titles?.[id] || t('broadcasts.panel.data') }
function channelAllowed(c: string) { return c === 'in_app' || perms.value?.channels?.[c] !== false }
const _df = useFormatDate()
function fmtDate(iso: string) {
  return _df.formatDateTime(iso)
}
// The next send, in the zone the schedule fires in (the org's), with the weekday.
function fmtInZone(iso: string, zone: string) {
  try {
    return _df.format(iso, { weekday: 'long', day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit', timeZone: zone })
  } catch { return fmtDate(iso) }
}

const { getCronLabel } = useCronLabel()
const savedCron = computed<string>(() => bc.value?.schedule?.cron || '')
const scheduleZone = computed<string>(() => bc.value?.schedule?.timezone || (_df.timeZone.value as string) || 'UTC')
const draftCron = computed<string>(() => buildRecurringCron({ ...sched.value, everyN: 1 }))
// The saved cron is something the builder can't show (a range, a date
// after the 28th, …): saving will replace it, so say so.
const unsupportedCron = computed<boolean>(() => !!savedCron.value && !cronFitsBuilder(savedCron.value))
const weekdays = computed(() => [0, 1, 2, 3, 4, 5, 6].map((v) => {
  const k = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'][v]
  return { value: v, label: t(`scheduledPrompt.dow${k}`), short: t(`scheduledPrompt.dow${k}Short`) }
}))
function cronFitsBuilder(cron: string): boolean {
  const p = parseRecurringCron(cron)
  if (!p || p.interval === 'minutes' || p.interval === 'hours') return false
  // A saved Mon-Fri ("1-5") opens as "week" with those five days.
  if (p.interval === 'weekdays') return true
  if (p.interval === 'month' && (p.daysOfMonth ?? [1]).some((d) => d > 28)) return false
  const norm = (c: string) => c.trim().split(/\s+/).join(' ')
  return buildRecurringCron({ interval: p.interval, everyN: 1, hour: p.hour ?? 0, minute: p.minute ?? 0,
    days: p.days ?? [1], dayOfMonth: p.dayOfMonth ?? 1, daysOfMonth: p.daysOfMonth }) === norm(cron)
}
function hydrateSchedule() {
  const sc = bc.value?.schedule
  scheduleMode.value = sc?.mode || 'saved'
  const p = sc?.cron && cronFitsBuilder(sc.cron) ? parseRecurringCron(sc.cron) : null
  if (p?.interval === 'weekdays') Object.assign(p, { interval: 'week', days: [1, 2, 3, 4, 5] })
  sched.value = p
    ? { interval: p.interval as any, hour: p.hour ?? 8, minute: p.minute ?? 0, days: p.days ?? [0], dayOfMonth: p.dayOfMonth ?? 1, daysOfMonth: p.daysOfMonth ?? [1] }
    : { interval: 'month', hour: 8, minute: 0, days: [0], dayOfMonth: 1, daysOfMonth: [1] }
}
function openSchedule() { hydrateSchedule(); scheduleOpen.value = true }
function toggleDay(v: number) {
  const days = sched.value.days
  if (!days.includes(v)) sched.value.days = [...days, v].sort((a, b) => a - b)
  else if (days.length > 1) sched.value.days = days.filter((d) => d !== v)
}

// Dates in the month (1..28, so every month has them); at least one stays on.
function toggleDate(d: number) {
  const dates = sched.value.daysOfMonth
  if (!dates.includes(d)) sched.value.daysOfMonth = [...dates, d].sort((a, b) => a - b)
  else if (dates.length > 1) sched.value.daysOfMonth = dates.filter((x) => x !== d)
}

function apply(data: any) {
  if (!data) return
  if (data.broadcast) {
    bc.value = { ...(bc.value || {}), ...data.broadcast }
    newer.value = false
    const m = bc.value.message || {}
    draft.value = { subject: m.subject || '', template: m.template || '', ai_prompt: m.ai_prompt || '' }
    if (!scheduleOpen.value) hydrateSchedule()
  }
  if ('run' in data) run.value = data.run
  if (data.samples) samples.value = data.samples
  if ('review' in data) review.value = data.review || {}
  if (data.not_sent) notSent.value = data.not_sent
}

async function load() {
  if (!props.reportId) return
  loading.value = true
  try {
    const [list, p] = await Promise.all([api.list(props.reportId), api.permissions()])
    items.value = list.data?.items || []
    perms.value = p.data || perms.value
    if (!currentId.value || !items.value.some(b => b.id === currentId.value)) currentId.value = items.value[0]?.id || null
    if (currentId.value) await loadOne(currentId.value)
    else bc.value = null
  } finally { loading.value = false }
}
async function loadOne(id: string) {
  const { data, error: e } = await api.get(id)
  if (e) { error.value = e; return }
  show(data)
}
function show(data: any) {
  run.value = null; samples.value = []; notSent.value = []
  apply(data)
}

// The broadcast can change while the panel is open: the agent revises it, a
// card approves it, someone else edits it. Show that, unless it would drop
// what the user is typing here; then say so and let them choose.
const newer = ref(false)
const unsaved = computed<boolean>(() => messageChanged.value || !!listRef.value?.editing)
const stamp = (b: any, r: any) => JSON.stringify([b?.version, b?.status, b?.schedule?.cron, b?.schedule?.mode, r?.id, r?.status])
async function checkChanged() {
  const id = currentId.value
  if (!id || !bc.value || busy.value) return
  const { data } = await api.get(id)
  if (!data?.broadcast || busy.value || id !== currentId.value) return
  if (stamp(data.broadcast, data.run) === stamp(bc.value, run.value)) return
  if (unsaved.value) { newer.value = true; return }
  show(data)
  items.value = items.value.map((b: any) => b.id === id ? { ...b, title: data.broadcast.title } : b)
  listRef.value?.refresh?.()
}
async function onChanged(e: any) {
  const id = e?.detail?.id
  if (!bc.value) return load()
  if (id && !items.value.some((b: any) => b.id === id)) {
    // A new broadcast: offer it in the picker, keep the one being looked at.
    items.value = (await api.list(props.reportId)).data?.items || items.value
  }
  await checkChanged()
}
async function refreshRun() {
  if (!run.value?.id) return
  const { data } = await api.run(run.value.id)
  if (data) apply(data)
}
function select(id: string) { currentId.value = id; error.value = ''; notice.value = ''; loadOne(id) }

async function act(name: string, fn: () => Promise<any>, ok?: string) {
  if (busyAction.value) return null
  busyAction.value = name; error.value = ''; notice.value = ''
  try {
    const { data, error: e } = await fn()
    if (e) { error.value = e; return null }
    apply(data)
    if (ok) notice.value = ok
    return data
  } finally { busyAction.value = null }
}

async function remake() {
  const body: any = {}
  if (messageChanged.value) Object.assign(body, draft.value)
  const data = await act('remake', () => api.sample(bc.value.id, body))
  if (data) announceBroadcastSampled(bc.value.id, data)
}
// A new model only shows in new samples: save it, then write them.
async function setModel(id: string | null) {
  if ((id || null) === (bc.value.llm_model_id || null)) return
  const saved = await act('model', () => api.update(bc.value.id, { llm_model_id: id }))
  if (!saved) return
  const data = await act('remake', () => api.sample(bc.value.id, {}))
  if (data) announceBroadcastSampled(bc.value.id, data)
  await loadOne(bc.value.id)
}
async function toggleChannel(c: string) {
  const next = bc.value.channels.includes(c) ? bc.value.channels.filter((x: string) => x !== c) : [...bc.value.channels, c]
  if (!next.length) return
  await act('channels', () => api.update(bc.value.id, { channels: next }))
  await loadOne(bc.value.id)
}
// Turning it on takes the right to approve; any editor may turn it off.
const autoSendOn = computed<boolean>(() => !!perms.value?.auto_send_allowed && !!bc.value?.auto_send)
const canToggleAutoSend = computed<boolean>(() => !!canEdit.value && (!!bc.value?.auto_send || !!bc.value?.can_approve))
const autoSendHint = computed<string>(() => {
  if (!canToggleAutoSend.value && canEdit.value) return t('broadcasts.panel.autoSendNoPermission')
  // The agent redoing the analysis always ends in a run that waits.
  if (bc.value?.schedule?.mode === 'agent') return t('broadcasts.panel.autoSendAgentMode')
  return t('broadcasts.panel.autoSendHint')
})
// Settings, not content: changing them keeps the approval.
async function toggleAutoSend(e: Event) {
  await act('autoSend', () => api.update(bc.value.id, { auto_send: !bc.value.auto_send }))
  await loadOne(bc.value.id)
  // A refused change leaves the value as it was, so nothing re-renders the box.
  const box = e.target as HTMLInputElement | null
  if (box) box.checked = !!bc.value?.auto_send
}
async function toggleApproverEmail() {
  await act('approverEmail', () => api.update(bc.value.id, { email_approvers: bc.value.email_approvers === false }))
  await loadOne(bc.value.id)
}
async function approve() {
  const body: any = {}
  if (later.value && sendAt.value) body.send_at = new Date(sendAt.value).toISOString()
  const runId = run.value.id
  const data = await act('approve', () => api.approve(runId, body))
  if (data?.run) {
    announceBroadcastApproved(bc.value.id, data.run.id)
    if (data.run.status === 'waiting_approval') notice.value = t('broadcasts.panel.needsSecond')
    await loadOne(bc.value.id)
  }
}
async function cancelRun() {
  await act('cancel', () => api.cancel(run.value.id))
  await loadOne(bc.value.id)
}
async function saveSchedule() {
  const ok = await act('schedule', () => api.schedule(bc.value.id, draftCron.value, scheduleMode.value), t('broadcasts.panel.scheduleSaved'))
  if (ok) { scheduleOpen.value = false; hydrateSchedule() }
}
async function removeSchedule() {
  const ok = await act('schedule', () => api.schedule(bc.value.id, null, scheduleMode.value), t('broadcasts.panel.scheduleRemoved'))
  if (ok) { scheduleOpen.value = false; hydrateSchedule() }
}
async function addShare() {
  await act('share', () => api.share(bc.value.id, { user_id: shareUserId.value, role: shareRole.value }))
  shareUserId.value = ''
}
async function unshare(id: string) { await act('unshare', () => api.unshare(bc.value.id, id)) }
async function transferTo(u: any) {
  if (!window.confirm(t('broadcasts.panel.confirmTransfer', { name: u.name || u.email }))) return
  await act('transfer', () => api.transfer(bc.value.id, u.id))
  await loadOne(bc.value.id)
}
async function removeBroadcast() {
  if (!window.confirm(t('broadcasts.panel.confirmDelete'))) return
  const r = await act('delete', () => api.remove(bc.value.id))
  if (r) { currentId.value = null; await load(); if (!bc.value) emit('close') }
}

async function loadMembers() {
  try {
    const { data } = await useMyFetch('/organization/members')
    members.value = (data.value as any[] || []).map((u: any) => ({ id: u.id, name: u.name, email: u.email }))
  } catch {}
}

useVisiblePoll(async () => {
  if (run.value && (inProgress.value || run.value.status === 'approved')) {
    await refreshRun()
    listRef.value?.refresh?.()
  }
}, 2500)

useVisiblePoll(checkChanged, 15000)

watch(() => props.broadcastId, (id) => { if (id && id !== currentId.value) { currentId.value = id; load() } })
onMounted(() => { load(); loadMembers(); window.addEventListener('broadcast:changed', onChanged) })
onBeforeUnmount(() => window.removeEventListener('broadcast:changed', onChanged))
defineExpose({ reload: load })
</script>
