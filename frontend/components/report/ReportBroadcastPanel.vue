<template>
  <div class="h-full min-h-0 flex flex-col" data-testid="broadcast-panel">
    <!-- Picker when the report has several broadcasts -->
    <div v-if="items.length > 1" class="px-3 pt-2 flex items-center gap-1 overflow-x-auto">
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

    <div v-else class="flex-1 min-h-0 overflow-y-auto p-3 space-y-3">
      <!-- Header -->
      <div class="flex items-start gap-2">
        <Icon name="heroicons-megaphone" class="w-4 h-4 text-blue-500 mt-0.5 flex-shrink-0" />
        <div class="min-w-0 flex-1">
          <div class="text-sm font-medium text-gray-900 dark:text-gray-100 truncate" dir="auto" data-testid="broadcast-panel-title">{{ bc.title }}</div>
          <div class="text-xs text-ink-muted flex flex-wrap gap-x-2">
            <span>{{ $t(`broadcasts.status.${bc.status}`) }}</span>
            <span v-if="bc.owner">· {{ $t('broadcasts.panel.owner', { name: bc.owner.name || bc.owner.email }) }}</span>
            <span>· {{ $t(`broadcasts.roles.${bc.role}`) }}</span>
            <span>· v{{ bc.version }}</span>
          </div>
        </div>
        <UDropdown v-if="canEdit" :items="menuItems" :popper="{ placement: 'bottom-end' }">
          <button class="p-1 rounded hover:bg-gray-100 dark:hover:bg-gray-800 text-ink-muted" data-testid="broadcast-panel-menu"><Icon name="heroicons-ellipsis-horizontal" class="w-4 h-4" /></button>
        </UDropdown>
      </div>
      <div v-if="error" class="text-xs text-red-500 rounded-md bg-red-50 dark:bg-red-950/40 px-2 py-1.5" data-testid="broadcast-panel-error" dir="auto">{{ error }}</div>
      <div v-if="notice" class="text-xs text-emerald-700 dark:text-emerald-400 rounded-md bg-emerald-50 dark:bg-emerald-950/40 px-2 py-1.5" data-testid="broadcast-panel-notice">{{ notice }}</div>

      <!-- Inputs -->
      <section class="rounded-lg border border-gray-200 dark:border-gray-800 p-2.5 space-y-1.5 text-xs">
        <div class="font-medium text-gray-700 dark:text-gray-300">{{ $t('broadcasts.panel.inputs') }}</div>
        <div v-if="bc.recipients_step_id" class="flex gap-1.5">
          <span class="text-ink-muted w-24 flex-shrink-0">{{ $t('broadcasts.panel.recipients') }}</span>
          <span class="min-w-0"><bdi>{{ stepTitle(bc.recipients_step_id) }}</bdi> · <code class="text-[11px]">{{ bc.key_column }}</code><template v-if="bc.match_attribute"> → <code class="text-[11px]">{{ bc.match_attribute }}</code></template></span>
        </div>
        <div v-if="(bc.audience_groups || []).length || (bc.audience_users || []).length" class="flex gap-1.5">
          <span class="text-ink-muted w-24 flex-shrink-0">{{ $t('broadcasts.panel.audience') }}</span>
          <span class="min-w-0 flex flex-wrap gap-1">
            <span v-for="g in bc.audience_groups" :key="g.id" class="px-1.5 rounded bg-gray-100 dark:bg-gray-800"><Icon name="heroicons-user-group" class="w-3 h-3 me-0.5" /><bdi>{{ g.name }}</bdi></span>
            <span v-for="u in bc.audience_users" :key="u.id" class="px-1.5 rounded bg-gray-100 dark:bg-gray-800"><bdi>{{ u.name || u.email }}</bdi></span>
          </span>
        </div>
        <div v-if="(bc.shared_step_ids || []).length" class="flex gap-1.5">
          <span class="text-ink-muted w-24 flex-shrink-0">{{ $t('broadcasts.panel.shared') }}</span>
          <span class="min-w-0">{{ bc.shared_step_ids.map(stepTitle).join(', ') }}</span>
        </div>
        <div v-for="d in bc.details || []" :key="d.step_id" class="flex gap-1.5">
          <span class="text-ink-muted w-24 flex-shrink-0">{{ d.mode === 'inline' ? $t('broadcasts.panel.detailInline') : $t('broadcasts.panel.detailFile') }}</span>
          <span class="min-w-0"><bdi>{{ stepTitle(d.step_id) }}</bdi> · <code class="text-[11px]">{{ d.key_column }}</code></span>
        </div>
        <div class="flex gap-1.5">
          <span class="text-ink-muted w-24 flex-shrink-0">{{ $t('broadcasts.panel.channels') }}</span>
          <span class="flex flex-wrap gap-2">
            <label v-for="c in allChannels" :key="c" class="inline-flex items-center gap-1" :class="!canEdit || !channelAllowed(c) ? 'opacity-50' : ''">
              <input type="checkbox" class="rounded" :checked="bc.channels.includes(c)" :disabled="!canEdit || !channelAllowed(c) || busy" :data-testid="`broadcast-channel-${c}`" @change="toggleChannel(c)" />
              {{ $t(`broadcasts.channels.${c}`) }}
            </label>
          </span>
        </div>
        <div v-if="bc.run_as_recipient" class="text-ink-muted flex items-center gap-1" data-testid="broadcast-run-as-recipient">
          <Icon name="heroicons-shield-check" class="w-3.5 h-3.5 text-emerald-600" />{{ $t('broadcasts.panel.runAsRecipient') }}
        </div>
      </section>

      <!-- Message -->
      <section class="rounded-lg border border-gray-200 dark:border-gray-800 p-2.5 space-y-2 text-xs">
        <div class="font-medium text-gray-700 dark:text-gray-300">{{ $t('broadcasts.panel.message') }}</div>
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
        <div v-if="draft.ai_prompt" class="flex items-center gap-1.5" data-testid="broadcast-model">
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
        <div v-if="canEdit" class="flex justify-end">
          <button class="px-2.5 py-1 rounded-md border border-gray-200 dark:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800 disabled:opacity-50 inline-flex items-center gap-1" :disabled="busy" data-testid="broadcast-remake" @click="remake">
            <Spinner v-if="busyAction === 'remake'" class="w-3 h-3" />{{ messageChanged ? $t('broadcasts.panel.saveRemake') : $t('broadcasts.panel.remake') }}
          </button>
        </div>
      </section>

      <!-- Run -->
      <section v-if="run" class="rounded-lg border border-gray-200 dark:border-gray-800 p-2.5 space-y-2 text-xs" data-testid="broadcast-run">
        <div class="flex items-center gap-2">
          <span class="font-medium text-gray-700 dark:text-gray-300">{{ $t('broadcasts.panel.run') }}</span>
          <span class="px-1.5 py-0.5 rounded-full" :class="runBadge" data-testid="broadcast-run-status">{{ $t(`broadcasts.runStatus.${run.status}`) }}</span>
          <span class="flex-1"></span>
          <span v-if="run.stale && run.is_open" class="text-amber-600">{{ $t('broadcasts.panel.stale') }}</span>
        </div>
        <div class="flex flex-wrap gap-x-3 gap-y-0.5 text-gray-600 dark:text-gray-300">
          <span>{{ $t('broadcasts.panel.toSend', { n: run.to_send }, run.to_send) }}</span>
          <span v-if="run.flagged" class="text-amber-600">{{ $t('tools.createBroadcast.flagged', { n: run.flagged }, run.flagged) }}</span>
          <button v-if="notSent.length" class="underline decoration-dotted text-ink-muted" data-testid="broadcast-panel-not-sent-toggle" @click="showNotSent = !showNotSent">{{ $t('tools.createBroadcast.notSent', { n: notSent.length }, notSent.length) }}</button>
          <span v-if="run.send_at && run.status === 'approved'">{{ $t('broadcasts.panel.sendsAt', { at: fmtDate(run.send_at) }) }}</span>
          <span v-if="run.expires_at && run.is_open && run.status !== 'approved'" class="text-ink-muted">{{ $t('broadcasts.panel.expires', { at: fmtDate(run.expires_at) }) }}</span>
        </div>
        <ul v-if="showNotSent" class="space-y-0.5 max-h-40 overflow-y-auto text-ink-muted" data-testid="broadcast-panel-not-sent">
          <li v-for="n in notSent" :key="n.id" class="truncate"><bdi class="text-gray-700 dark:text-gray-300">{{ n.display_name || n.recipient_key }}</bdi> — {{ n.skip_reason || n.status }}</li>
        </ul>
        <div v-if="inProgress || run.status === 'sent' || run.status === 'partially_sent'" data-testid="broadcast-panel-progress">
          <div class="flex justify-between text-gray-600 dark:text-gray-300 mb-1">
            <span>{{ $t('tools.createBroadcast.progress', { sent: run.sent || 0, total: run.to_send || 0 }) }}</span>
            <span v-if="run.failed" class="text-red-500">{{ $t('tools.createBroadcast.failedCount', { n: run.failed }, run.failed) }}</span>
          </div>
          <div class="h-1.5 rounded-full bg-gray-100 dark:bg-gray-800 overflow-hidden"><div class="h-full bg-blue-500 transition-all duration-500" :style="{ width: pct + '%' }"></div></div>
        </div>
        <div v-if="(run.approvals || []).length && run.status === 'waiting_approval'" class="text-ink-muted">
          {{ $t('broadcasts.panel.firstApproval') }}
        </div>
        <div v-if="run.error" class="text-red-500" dir="auto">{{ run.error }}</div>
      </section>

      <!-- Samples -->
      <section v-if="samples.length" class="space-y-2">
        <div class="flex items-center gap-1 overflow-x-auto">
          <span class="text-xs text-ink-muted me-1">{{ $t('tools.createBroadcast.samples') }}</span>
          <button
            v-for="(s, i) in samples" :key="s.id"
            class="text-xs px-2 py-0.5 rounded-md flex-shrink-0 inline-flex items-center gap-1"
            :class="i === active ? 'bg-gray-100 dark:bg-gray-800 text-gray-900 dark:text-gray-100' : 'text-ink-muted hover:bg-gray-50 dark:hover:bg-gray-800'"
            data-testid="broadcast-panel-sample-tab"
            @click="active = i; editing = false"
          >
            <Icon v-if="!usable(s)" name="heroicons-x-circle" class="w-3 h-3 text-red-500" />
            <Icon v-else-if="(s.checks || []).some((c: any) => c.ok === false)" name="heroicons-exclamation-triangle" class="w-3 h-3 text-amber-500" />
            <Icon v-if="s.edited" name="heroicons-pencil" class="w-3 h-3 text-ink-muted" />
            <bdi class="truncate max-w-[9rem]">{{ s.display_name || s.recipient_key }}</bdi>
          </button>
          <span class="flex-1"></span>
          <button v-if="hasSlack" class="text-xs text-ink-muted hover:text-ink-2" @click="variant = variant === 'slack' ? 'email' : 'slack'">{{ variant === 'slack' ? $t('broadcasts.channels.email') : $t('broadcasts.channels.slack') }}</button>
        </div>
        <template v-if="sample">
          <div v-if="editing" class="space-y-1.5 text-xs">
            <input v-model="editDraft.subject" class="w-full rounded-md border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-2 py-1" dir="auto" data-testid="broadcast-edit-subject" />
            <textarea v-model="editDraft.body" rows="8" class="w-full rounded-md border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-2 py-1 resize-y" dir="auto" data-testid="broadcast-edit-body"></textarea>
            <div class="flex justify-end gap-2">
              <button class="px-2 py-1 text-ink-muted" @click="editing = false">{{ $t('tools.createBroadcast.cancel') }}</button>
              <button class="px-2.5 py-1 rounded-md bg-gray-900 dark:bg-gray-100 text-white dark:text-gray-900 disabled:opacity-50" :disabled="busy" data-testid="broadcast-edit-save" @click="saveEdit">{{ $t('broadcasts.panel.saveEdit') }}</button>
            </div>
          </div>
          <div v-else-if="!usable(sample)" class="rounded-lg border border-red-200 dark:border-red-900 bg-red-50/60 dark:bg-red-950/30 p-2.5 text-xs space-y-1.5" data-testid="broadcast-sample-failed">
            <div class="flex items-start gap-1.5 text-red-700 dark:text-red-400">
              <Icon name="heroicons-x-circle" class="w-4 h-4 flex-shrink-0" />
              <span dir="auto">{{ $t('broadcasts.failed.sample', { reason: failReason(sample) }) }}</span>
            </div>
            <div class="text-ink-muted">{{ $t('broadcasts.failed.hint') }}</div>
          </div>
          <BroadcastMessagePreview v-else :subject="sample.subject" :body="sample.body" :to="sample.email" :checks="sample.checks" :attachments="sample.attachments" :variant="variant" />
          <div v-if="canEdit && run?.is_open && !editing" class="flex gap-3 text-xs">
            <button class="text-ink-muted hover:text-ink-2 inline-flex items-center gap-1" data-testid="broadcast-sample-edit" @click="startEdit"><Icon name="heroicons-pencil-square" class="w-3.5 h-3.5" />{{ $t('broadcasts.panel.edit') }}</button>
            <button class="text-ink-muted hover:text-ink-2 inline-flex items-center gap-1 disabled:opacity-50" :disabled="busy" data-testid="broadcast-sample-regenerate" @click="regenerate"><Spinner v-if="busyAction === 'regen'" class="w-3 h-3" /><Icon v-else name="heroicons-arrow-path" class="w-3.5 h-3.5" />{{ usable(sample) ? $t('broadcasts.panel.regenerate') : $t('broadcasts.failed.retry') }}</button>
            <button class="text-ink-muted hover:text-ink-2 inline-flex items-center gap-1 disabled:opacity-50" :disabled="busy" data-testid="broadcast-sample-test" @click="sendTest"><Icon name="heroicons-paper-airplane" class="w-3.5 h-3.5" />{{ $t('broadcasts.panel.test') }}</button>
          </div>
        </template>
      </section>

      <!-- Approve -->
      <section v-if="run && ['sampled', 'waiting_approval'].includes(run.status)" class="rounded-lg border border-blue-200 dark:border-blue-900 bg-blue-50/40 dark:bg-blue-950/20 p-2.5 space-y-2 text-xs" data-testid="broadcast-approve-box">
        <template v-if="bc.can_approve">
          <label v-if="run.flagged" class="flex items-center gap-1.5 text-ink-muted">
            <input v-model="includeFlagged" type="checkbox" class="rounded" />{{ $t('tools.createBroadcast.includeFlagged', { n: run.flagged }, run.flagged) }}
          </label>
          <label class="flex items-center gap-1.5 text-ink-muted">
            <input v-model="later" type="checkbox" class="rounded" data-testid="broadcast-later" />{{ $t('broadcasts.panel.later') }}
            <input v-if="later" v-model="sendAt" type="datetime-local" class="ms-1 rounded border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-1 py-0.5" data-testid="broadcast-send-at" />
          </label>
          <div v-if="failedSamples.length" class="text-red-600 dark:text-red-400" data-testid="broadcast-approve-blocked">
            {{ $t('broadcasts.failed.blocked', { n: failedSamples.length }, failedSamples.length) }}
          </div>
          <div class="flex items-center gap-2">
            <span class="flex-1"></span>
            <button v-if="canEdit" class="px-2.5 py-1 text-ink-muted hover:text-ink-2 disabled:opacity-50" :disabled="busy" data-testid="broadcast-cancel-run" @click="cancelRun">{{ $t('broadcasts.panel.discard') }}</button>
            <button class="px-3 py-1 font-medium rounded-md bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50 inline-flex items-center gap-1" :disabled="busy || (later && !sendAt) || failedSamples.length > 0" data-testid="broadcast-panel-approve" @click="approve">
              <Spinner v-if="busyAction === 'approve'" class="w-3 h-3" />
              {{ later ? $t('broadcasts.panel.approveLater') : $t('tools.createBroadcast.approve', { n: approveCount }, approveCount) }}
            </button>
          </div>
        </template>
        <div v-else class="text-amber-700 dark:text-amber-400">{{ $t('tools.createBroadcast.noSendPermission') }}</div>
      </section>
      <div v-if="run && run.status === 'approved' && canEdit" class="flex justify-end">
        <button class="text-xs px-2.5 py-1 text-ink-muted hover:text-ink-2" data-testid="broadcast-cancel-scheduled" @click="cancelRun">{{ $t('broadcasts.panel.cancelScheduled') }}</button>
      </div>
      <div v-if="!run || !run.is_open" class="flex justify-end">
        <button v-if="canEdit" class="text-xs px-2.5 py-1 rounded-md border border-gray-200 dark:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800 disabled:opacity-50 inline-flex items-center gap-1" :disabled="busy" data-testid="broadcast-new-run" @click="remake">
          <Spinner v-if="busyAction === 'remake'" class="w-3 h-3" />{{ $t('broadcasts.panel.newRun') }}
        </button>
      </div>

      <!-- Schedule -->
      <section v-if="canEdit" class="rounded-lg border border-gray-200 dark:border-gray-800 p-2.5 space-y-1.5 text-xs" data-testid="broadcast-schedule">
        <div class="font-medium text-gray-700 dark:text-gray-300">{{ $t('broadcasts.panel.schedule') }}</div>
        <div class="flex items-center gap-2">
          <select v-model="cronPreset" class="rounded border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-1.5 py-1" data-testid="broadcast-cron-preset">
            <option value="">{{ $t('broadcasts.panel.noSchedule') }}</option>
            <option value="0 8 * * 1">{{ $t('broadcasts.panel.weeklyMonday') }}</option>
            <option value="0 8 1 * *">{{ $t('broadcasts.panel.monthly') }}</option>
            <option value="0 8 * * *">{{ $t('broadcasts.panel.daily') }}</option>
            <option value="custom">{{ $t('broadcasts.panel.custom') }}</option>
          </select>
          <input v-if="cronPreset === 'custom'" v-model="cronCustom" placeholder="0 8 * * 1" class="w-28 rounded border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-1.5 py-1 font-mono" />
          <select v-if="cronPreset" v-model="scheduleMode" class="rounded border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-1.5 py-1">
            <option value="saved">{{ $t('broadcasts.panel.modeSaved') }}</option>
            <option value="agent">{{ $t('broadcasts.panel.modeAgent') }}</option>
          </select>
          <span class="flex-1"></span>
          <button class="px-2 py-1 rounded-md border border-gray-200 dark:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-800 disabled:opacity-50" :disabled="busy" data-testid="broadcast-save-schedule" @click="saveSchedule">{{ $t('broadcasts.panel.saveSchedule') }}</button>
        </div>
        <div class="text-ink-muted">{{ $t('broadcasts.panel.scheduleHint') }}</div>
      </section>

      <!-- Collaborators -->
      <section class="rounded-lg border border-gray-200 dark:border-gray-800 p-2.5 space-y-1.5 text-xs" data-testid="broadcast-collaborators">
        <div class="font-medium text-gray-700 dark:text-gray-300">{{ $t('broadcasts.panel.collaborators') }}</div>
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
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch, onMounted, onBeforeUnmount } from 'vue'
import Spinner from '~/components/Spinner.vue'
import BroadcastMessagePreview from '~/components/broadcast/BroadcastMessagePreview.vue'
import ModelSelector from '~/components/prompt/ModelSelector.vue'
import { sampleUsable, sampleFailReason } from '~/composables/useBroadcasts'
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
const active = ref(0)
const editing = ref(false)
const editDraft = ref({ subject: '', body: '' })
const showNotSent = ref(false)
const includeFlagged = ref(false)
const later = ref(false)
const sendAt = ref('')
const variant = ref<'email' | 'slack'>('email')
const draft = ref({ subject: '', template: '', ai_prompt: '' })
const cronPreset = ref('')
const cronCustom = ref('')
const scheduleMode = ref('saved')
const shareUserId = ref('')
const shareRole = ref('edit')

const allChannels = ['in_app', 'email', 'slack']
const canEdit = computed(() => ['owner', 'manage', 'edit'].includes(bc.value?.role))
const isOwnerOrManager = computed(() => ['owner', 'manage'].includes(bc.value?.role))
const sample = computed(() => samples.value[Math.min(active.value, samples.value.length - 1)] || null)
const hasSlack = computed(() => (bc.value?.channels || []).includes('slack'))
const inProgress = computed(() => run.value && BROADCAST_RUN_PROGRESS.includes(run.value.status))
const pct = computed(() => run.value?.to_send ? Math.min(100, Math.round(((run.value.sent || 0) + (run.value.failed || 0)) / run.value.to_send * 100)) : 0)
const approveCount = computed(() => Math.max(0, (run.value?.to_send || 0) - (includeFlagged.value ? 0 : (run.value?.flagged || 0))))
const messageChanged = computed(() => {
  const m = bc.value?.message || {}
  return (draft.value.subject || '') !== (m.subject || '') || (draft.value.template || '') !== (m.template || '') || (draft.value.ai_prompt || '') !== (m.ai_prompt || '')
})
function usable(s: any) { return sampleUsable(s) }
function failReason(s: any) { return sampleFailReason(s, t) }
const failedSamples = computed(() => samples.value.filter(s => !usable(s)))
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
function fmtDate(iso: string) {
  try { return new Intl.DateTimeFormat(locale.value, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(iso.endsWith('Z') || iso.includes('+') ? iso : iso + 'Z')) } catch { return iso }
}

function apply(data: any) {
  if (!data) return
  if (data.broadcast) {
    bc.value = { ...(bc.value || {}), ...data.broadcast }
    const m = bc.value.message || {}
    draft.value = { subject: m.subject || '', template: m.template || '', ai_prompt: m.ai_prompt || '' }
    const sc = bc.value.schedule
    if (sc?.cron) {
      cronPreset.value = ['0 8 * * 1', '0 8 1 * *', '0 8 * * *'].includes(sc.cron) ? sc.cron : 'custom'
      cronCustom.value = sc.cron
      scheduleMode.value = sc.mode || 'saved'
    } else { cronPreset.value = '' }
  }
  if ('run' in data) run.value = data.run
  if (data.samples) samples.value = data.samples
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
  run.value = null; samples.value = []; notSent.value = []
  apply(data)
}
async function refreshRun() {
  if (!run.value?.id) return
  const { data } = await api.run(run.value.id)
  if (data) apply(data)
}
function select(id: string) { currentId.value = id; error.value = ''; notice.value = ''; active.value = 0; loadOne(id) }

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
  if (data) { active.value = 0; editing.value = false; announceBroadcastSampled(bc.value.id, data) }
}
// A new model only shows in new samples: save it, then write them.
async function setModel(id: string | null) {
  if ((id || null) === (bc.value.llm_model_id || null)) return
  const saved = await act('model', () => api.update(bc.value.id, { llm_model_id: id }))
  if (!saved) return
  const data = await act('remake', () => api.sample(bc.value.id, {}))
  if (data) { active.value = 0; editing.value = false; announceBroadcastSampled(bc.value.id, data) }
  await loadOne(bc.value.id)
}
async function toggleChannel(c: string) {
  const next = bc.value.channels.includes(c) ? bc.value.channels.filter((x: string) => x !== c) : [...bc.value.channels, c]
  if (!next.length) return
  await act('channels', () => api.update(bc.value.id, { channels: next }))
  await loadOne(bc.value.id)
}
function startEdit() { editDraft.value = { subject: sample.value.subject || '', body: sample.value.body || '' }; editing.value = true }
async function saveEdit() {
  const id = sample.value.id
  const { data, error: e } = await (async () => { busyAction.value = 'edit'; try { return await api.editDelivery(id, editDraft.value) } finally { busyAction.value = null } })()
  if (e) { error.value = e; return }
  samples.value = samples.value.map(s => s.id === id ? { ...s, ...data } : s)
  editing.value = false
  await refreshRun()
}
async function regenerate() {
  const id = sample.value.id
  busyAction.value = 'regen'; error.value = ''
  try {
    const { data, error: e } = await api.regenerate(id)
    if (e) { error.value = e; return }
    samples.value = samples.value.map(s => s.id === id ? { ...s, ...data } : s)
  } finally { busyAction.value = null }
}
async function sendTest() {
  busyAction.value = 'test'; error.value = ''; notice.value = ''
  try {
    const { error: e } = await api.test(bc.value.id, sample.value?.id)
    if (e) error.value = e
    else notice.value = t('broadcasts.panel.testSent')
  } finally { busyAction.value = null }
}
async function approve() {
  const body: any = { include_flagged: includeFlagged.value }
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
  const cron = cronPreset.value === 'custom' ? cronCustom.value.trim() : cronPreset.value
  await act('schedule', () => api.schedule(bc.value.id, cron || null, scheduleMode.value), t('broadcasts.panel.scheduleSaved'))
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
  if (run.value && (inProgress.value || run.value.status === 'approved')) await refreshRun()
}, 2500)

watch(() => props.broadcastId, (id) => { if (id && id !== currentId.value) { currentId.value = id; load() } })
function onMutated() { load() }
onMounted(() => { load(); loadMembers(); window.addEventListener('broadcast:changed', onMutated) })
onBeforeUnmount(() => window.removeEventListener('broadcast:changed', onMutated))
defineExpose({ reload: load })
</script>
