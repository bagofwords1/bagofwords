<template>
  <div class="min-w-0" data-testid="create-broadcast-tool">
    <ToolCallHeader :tool-execution="toolExecution" icon="heroicons-megaphone" :expanded="toolHeaderExpanded" @toggle="toolHeaderExpanded = !toolHeaderExpanded">
      <template #label>
        <template v-if="phase === 'preparing'">{{ t('tools.createBroadcast.preparing', { title: args.title || '' }) }}</template>
        <template v-else-if="phase === 'review'">{{ readonly ? t('tools.createBroadcast.waitingReview') : t('tools.createBroadcast.review') }}</template>
        <template v-else-if="phase === 'sending'">{{ sendingLabel }}</template>
        <template v-else-if="phase === 'sent'">{{ t('tools.createBroadcast.sent', { n: liveRun?.sent ?? output.to_send ?? 0 }, liveRun?.sent ?? output.to_send ?? 0) }}</template>
        <template v-else-if="phase === 'scheduled'">{{ t('tools.createBroadcast.scheduled') }}</template>
        <template v-else-if="phase === 'waiting'">{{ t('tools.createBroadcast.waitingSecond') }}</template>
        <template v-else-if="phase === 'rejected'">{{ outputStatus === 'timed_out' ? t('tools.createBroadcast.timedOut') : t('tools.createBroadcast.rejected') }}</template>
        <template v-else-if="phase === 'draft'">{{ t('tools.createBroadcast.draft') }}</template>
        <template v-else>{{ t('tools.createBroadcast.failed') }}</template>
      </template>
    </ToolCallHeader>

    <div v-show="toolHeaderExpanded || phase === 'review'" class="tool-call-details w-full min-w-0 mt-2">
      <div v-if="['failed', 'draft'].includes(phase) && message" class="text-chat-2 text-gray-500 dark:text-gray-400 ms-1 mb-2 max-w-chat" dir="auto">{{ message }}</div>
      <div v-if="phase === 'rejected' && feedback" class="text-chat-2 text-gray-500 dark:text-gray-400 ms-1 mb-2 italic" dir="auto">“{{ feedback }}”</div>

      <div
        v-if="card"
        class="rounded-lg border border-gray-200 dark:border-gray-800 bg-white dark:bg-gray-900 max-w-chat"
        data-testid="broadcast-card"
      >
        <!-- Header -->
        <div class="px-3 pt-2.5 pb-2">
          <div class="flex items-center gap-2">
            <Icon name="heroicons-megaphone" class="w-4 h-4 text-blue-500 flex-shrink-0" />
            <button
              v-if="!readonly && card.broadcast_id"
              type="button"
              class="text-sm font-medium text-gray-800 dark:text-gray-200 truncate hover:underline text-start"
              dir="auto"
              data-testid="broadcast-card-title"
              @click="openBroadcastPanel(card.broadcast_id)"
            >{{ card.title || args.title }}</button>
            <span v-else class="text-sm font-medium text-gray-800 dark:text-gray-200 truncate" dir="auto">{{ card.title || args.title }}</span>
            <span class="text-chat-3 px-1.5 py-0.5 rounded-full bg-gray-100 dark:bg-gray-800 text-ink-muted flex-shrink-0">
              {{ card.mode === 'same' ? t('tools.createBroadcast.modeSame') : t('tools.createBroadcast.modePersonal') }}
            </span>
            <span class="flex-1"></span>
            <button
              v-if="!readonly && card.broadcast_id"
              class="text-chat-3 text-blue-600 dark:text-blue-400 hover:underline inline-flex items-center gap-1 flex-shrink-0"
              data-testid="broadcast-open-panel"
              @click="openBroadcastPanel(card.broadcast_id)"
            >
              <Icon name="heroicons-arrow-top-right-on-square" class="w-3 h-3" />{{ t('tools.createBroadcast.openPanel') }}
            </button>
          </div>
          <!-- Everything needed to approve, without opening the panel -->
          <dl class="mt-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-chat-2" data-testid="broadcast-facts">
            <dt class="text-ink-muted">{{ t('tools.createBroadcast.factTo') }}</dt>
            <dd class="text-gray-700 dark:text-gray-300 min-w-0" data-testid="broadcast-counts">
              <span class="font-medium text-gray-900 dark:text-gray-100">{{ card.to_send }}</span> {{ t('tools.createBroadcast.recipients', { n: card.to_send }, card.to_send) }}<template v-if="recipientNames"><span class="text-ink-muted"> · </span><bdi data-testid="broadcast-recipient-names">{{ recipientNames }}</bdi></template><span v-if="moreRecipients > 0" class="text-ink-muted"> {{ t('tools.createBroadcast.more', { n: moreRecipients }) }}</span>
              <span v-if="card.flagged" class="text-amber-600 dark:text-amber-400"> · {{ t('tools.createBroadcast.flagged', { n: card.flagged }, card.flagged) }}</span>
              <template v-if="notSent.length"><span class="text-ink-muted"> · </span><button
                class="text-ink-muted hover:text-ink-2 underline decoration-dotted"
                data-testid="broadcast-not-sent-toggle"
                @click="showNotSent = !showNotSent"
              >{{ t('tools.createBroadcast.notSent', { n: notSentCount }, notSentCount) }}</button></template>
              <ul v-if="showNotSent" class="mt-1 text-ink-muted space-y-0.5 max-h-32 overflow-y-auto" data-testid="broadcast-not-sent">
                <li v-for="(n, i) in notSent" :key="i" class="truncate">
                  <bdi class="text-gray-700 dark:text-gray-300">{{ n.recipient }}</bdi> — {{ n.reason || n.status }}
                </li>
              </ul>
            </dd>
            <template v-if="sourceTitle || audienceLine">
              <dt class="text-ink-muted">{{ t('tools.createBroadcast.factData') }}</dt>
              <dd class="text-gray-700 dark:text-gray-300 min-w-0" data-testid="broadcast-fact-data">
                <bdi v-if="sourceTitle">{{ sourceTitle }}</bdi><bdi v-else>{{ audienceLine }}</bdi>
                <span v-if="info?.key_column" class="text-ink-muted"> · {{ t('tools.createBroadcast.matchedOn') }} <code class="text-2xs">{{ info.key_column }}</code></span>
                <span v-if="dataAsOf" class="text-ink-muted whitespace-nowrap"> · {{ t('tools.createBroadcast.asOf', { time: dataAsOf }) }}</span>
                <span v-if="review.run_as_recipient" class="ms-1 inline-flex items-center gap-0.5 rounded px-1 py-px text-2xs bg-green-50 dark:bg-green-950/40 text-green-700 dark:text-green-400" data-testid="broadcast-fact-as-recipient">
                  <Icon name="heroicons-lock-closed" class="w-2.5 h-2.5" />{{ t('tools.createBroadcast.asEachPerson') }}
                </span>
              </dd>
            </template>
            <template v-if="fileLines.length">
              <dt class="text-ink-muted">{{ t('tools.createBroadcast.factFiles') }}</dt>
              <dd class="text-gray-700 dark:text-gray-300 min-w-0" data-testid="broadcast-fact-files">
                <span v-for="(f, i) in fileLines" :key="i"><template v-if="i"> · </template><bdi>{{ f.title }}</bdi> <span class="text-ink-muted">({{ f.mode === 'inline' ? t('tools.createBroadcast.inMessage') : t('tools.createBroadcast.filePerPerson') }})</span></span>
              </dd>
            </template>
            <dt class="text-ink-muted">{{ t('tools.createBroadcast.factVia') }}</dt>
            <dd class="text-gray-700 dark:text-gray-300" data-testid="broadcast-fact-channels">{{ channels.map(channelLabel).join(', ') }}</dd>
            <dt class="text-ink-muted">{{ t('tools.createBroadcast.factWhen') }}</dt>
            <dd class="text-gray-700 dark:text-gray-300" data-testid="broadcast-fact-when">{{ whenLabel }}</dd>
            <template v-if="review.model">
              <dt class="text-ink-muted">{{ t('tools.createBroadcast.factModel') }}</dt>
              <dd class="text-gray-700 dark:text-gray-300 min-w-0 truncate" data-testid="broadcast-fact-model">{{ review.model.name }}</dd>
            </template>
            <template v-if="checkedSamples.length">
              <dt class="text-ink-muted">{{ t('tools.createBroadcast.factChecks') }}</dt>
              <dd v-if="failedSamples.length" class="text-red-600 dark:text-red-400 min-w-0" data-testid="broadcast-fact-checks">
                <Icon name="heroicons-x-circle" class="w-3 h-3 inline -mt-0.5" />
                {{ t('tools.createBroadcast.checksFailed', { n: failedSamples.length, total: checkedSamples.length }, failedSamples.length) }}
              </dd>
              <dd v-else :class="passedCount === checkedSamples.length ? 'text-green-700 dark:text-green-400' : 'text-amber-600 dark:text-amber-400'" data-testid="broadcast-fact-checks">
                <Icon :name="passedCount === checkedSamples.length ? 'heroicons-check-circle' : 'heroicons-exclamation-triangle'" class="w-3 h-3 inline -mt-0.5" />
                {{ passedCount === checkedSamples.length
                  ? t('tools.createBroadcast.checksAll', { n: checkedSamples.length }, checkedSamples.length)
                  : t('tools.createBroadcast.checksSome', { passed: passedCount, total: checkedSamples.length }) }}
              </dd>
            </template>
            <template v-if="(review.approvals_required || 1) > 1">
              <dt class="text-ink-muted">{{ t('tools.createBroadcast.factApproval') }}</dt>
              <dd class="text-amber-600 dark:text-amber-400" data-testid="broadcast-fact-approval">{{ t('tools.createBroadcast.secondApprover', { n: review.approvals || 0 }) }}</dd>
            </template>
          </dl>
        </div>

        <!-- Samples -->
        <div v-if="samples.length" class="border-t border-gray-100 dark:border-gray-800 px-3 py-2">
          <div class="flex items-center gap-1 mb-2 overflow-x-auto" role="tablist">
            <span class="text-chat-3 text-ink-muted me-1 flex-shrink-0">{{ t('tools.createBroadcast.samples') }}</span>
            <button
              v-for="(s, i) in samples" :key="s.delivery_id"
              role="tab"
              :aria-selected="i === activeSample"
              class="text-chat-2 px-2 py-0.5 rounded-md flex-shrink-0 inline-flex items-center gap-1"
              :class="i === activeSample ? 'bg-gray-100 dark:bg-gray-800 text-gray-900 dark:text-gray-100' : 'text-ink-muted hover:bg-gray-50 dark:hover:bg-gray-800'"
              data-testid="broadcast-sample-tab"
              @click="activeSample = i"
            >
              <Icon v-if="!sampleUsable(s)" name="heroicons-x-circle" class="w-3 h-3 text-red-500" />
              <Icon v-else-if="hasFailed(s)" name="heroicons-exclamation-triangle" class="w-3 h-3 text-amber-500" />
              <bdi class="truncate max-w-[9rem]">{{ s.recipient }}</bdi>
            </button>
          </div>
          <div v-if="currentSample && !sampleUsable(currentSample)" class="rounded-lg border border-red-200 dark:border-red-900 bg-red-50/60 dark:bg-red-950/30 px-2.5 py-2 text-chat-2" data-testid="broadcast-sample-failed">
            <div class="flex items-start gap-1.5 text-red-700 dark:text-red-400">
              <Icon name="heroicons-x-circle" class="w-4 h-4 flex-shrink-0" />
              <span class="min-w-0" dir="auto">{{ t('broadcasts.failed.sample', { reason: sampleFailReason(currentSample, t) }) }}</span>
            </div>
            <div v-if="!readonly" class="mt-1.5 flex items-center gap-3">
              <button
                class="text-blue-600 dark:text-blue-400 hover:underline inline-flex items-center gap-1 disabled:opacity-50"
                :disabled="!!retrying"
                data-testid="broadcast-sample-retry"
                @click="retrySample(currentSample)"
              >
                <Spinner v-if="retrying === currentSample.delivery_id" class="w-3 h-3" /><Icon v-else name="heroicons-arrow-path" class="w-3 h-3" />{{ t('broadcasts.failed.retry') }}
              </button>
              <button
                v-if="card.broadcast_id"
                class="text-ink-muted hover:text-ink-2 hover:underline"
                data-testid="broadcast-sample-change-model"
                @click="openBroadcastPanel(card.broadcast_id)"
              >{{ t('broadcasts.failed.changeModel') }}</button>
            </div>
            <div v-if="retryError" class="mt-1 text-red-500">{{ retryError }}</div>
          </div>
          <BroadcastMessagePreview
            v-else-if="currentSample"
            :subject="currentSample.subject"
            :body="currentSample.body"
            :to="currentSample.email"
            :checks="currentSample.checks"
            :attachments="currentSample.attachments"
            use-response-locale
          />
        </div>

        <!-- Progress after approval -->
        <div v-if="liveRun && (phase === 'sending' || phase === 'sent')" class="border-t border-gray-100 dark:border-gray-800 px-3 py-2" data-testid="broadcast-progress">
          <div class="flex items-center justify-between text-chat-2 text-gray-600 dark:text-gray-300 mb-1">
            <span>{{ t('tools.createBroadcast.progress', { sent: liveRun.sent || 0, total: liveRun.to_send || 0 }) }}</span>
            <span v-if="liveRun.failed" class="text-red-500">{{ t('tools.createBroadcast.failedCount', { n: liveRun.failed }, liveRun.failed) }}</span>
          </div>
          <div class="h-1.5 rounded-full bg-gray-100 dark:bg-gray-800 overflow-hidden">
            <div class="h-full bg-blue-500 transition-all duration-500" :style="{ width: progressPct + '%' }"></div>
          </div>
        </div>

        <!-- Review actions -->
        <div v-if="interactive" class="border-t border-gray-100 dark:border-gray-800 px-3 py-2" data-testid="broadcast-review">
          <div v-if="showFeedback" class="mb-2">
            <textarea
              v-model="feedbackDraft"
              rows="2"
              :placeholder="t('tools.createBroadcast.feedbackPlaceholder')"
              class="w-full text-xs rounded-md border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 px-2 py-1.5 focus:outline-none focus:ring-1 focus:ring-blue-400 resize-none"
              data-testid="broadcast-feedback"
              dir="auto"
            ></textarea>
          </div>
          <label v-if="!showFeedback && card.flagged && canApprove" class="flex items-center gap-1.5 text-chat-2 text-ink-muted mb-1.5">
            <input v-model="includeFlagged" type="checkbox" class="rounded" data-testid="broadcast-include-flagged" />
            {{ t('tools.createBroadcast.includeFlagged', { n: card.flagged }, card.flagged) }}
          </label>
          <div v-if="!showFeedback && canApprove && failedSamples.length" class="text-chat-2 text-red-600 dark:text-red-400 mb-1.5" data-testid="broadcast-approve-blocked">
            {{ t('broadcasts.failed.blocked', { n: failedSamples.length }, failedSamples.length) }}
          </div>
          <div class="flex items-center gap-2">
            <span v-if="!canApprove" class="text-chat-2 text-amber-600 dark:text-amber-400 truncate">{{ t('tools.createBroadcast.noSendPermission') }}</span>
            <span class="flex-1"></span>
            <template v-if="!showFeedback">
              <button
                class="px-2.5 py-1 text-chat-2 rounded-md text-ink-muted hover:text-ink-2 hover:bg-gray-50 dark:hover:bg-gray-800 disabled:opacity-50"
                :disabled="responding"
                data-testid="broadcast-request-changes"
                @click="showFeedback = true"
              >{{ t('tools.createBroadcast.requestChanges') }}</button>
              <button
                v-if="canApprove"
                class="px-2.5 py-1 text-chat-2 font-medium rounded-md bg-blue-600 text-white hover:bg-blue-700 disabled:opacity-50 inline-flex items-center gap-1"
                :disabled="responding || failedSamples.length > 0"
                data-testid="broadcast-approve"
                @click="respond(true)"
              >
                <Spinner v-if="responding && pendingChoice === true" class="w-3 h-3" />
                {{ t('tools.createBroadcast.approve', { n: approveCount }, approveCount) }}
              </button>
            </template>
            <template v-else>
              <button
                class="px-2.5 py-1 text-chat-2 rounded-md text-ink-muted hover:text-ink-2 hover:bg-gray-50 dark:hover:bg-gray-800"
                :disabled="responding"
                @click="showFeedback = false"
              >{{ t('tools.createBroadcast.cancel') }}</button>
              <button
                class="px-2.5 py-1 text-chat-2 font-medium rounded-md bg-gray-900 dark:bg-gray-100 text-white dark:text-gray-900 hover:opacity-90 disabled:opacity-50 inline-flex items-center gap-1"
                :disabled="responding"
                data-testid="broadcast-send-feedback"
                @click="respond(false)"
              >
                <Spinner v-if="responding && pendingChoice === false" class="w-3 h-3" />
                {{ t('tools.createBroadcast.sendFeedback') }}
              </button>
            </template>
          </div>
          <div v-if="respondError" class="mt-1 text-chat-2 text-red-500">{{ respondError }}</div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch, onMounted, onBeforeUnmount } from 'vue'
import ToolCallHeader from '~/components/tools/ToolCallHeader.vue'
import Spinner from '~/components/Spinner.vue'
import BroadcastMessagePreview from '~/components/broadcast/BroadcastMessagePreview.vue'
import { useBroadcasts, openBroadcastPanel, sampleUsable, sampleFailReason, BROADCAST_RUN_DONE } from '~/composables/useBroadcasts'

const { t } = useResponseI18n()
const toolHeaderExpanded = ref(true)

const props = defineProps<{
  toolExecution: {
    status: string
    arguments_json?: any
    result_json?: any
    confirmation?: any
    progress_stage?: string
    review_state?: string
  }
  systemCompletionId?: string
  readonly?: boolean
}>()

const api = useBroadcasts()
const args = computed<any>(() => props.toolExecution?.arguments_json || {})
const status = computed<string>(() => props.toolExecution?.status || '')
const isRunning = computed(() => ['running', 'in_progress'].includes(status.value))
const reviewState = computed<string>(() => props.toolExecution?.review_state || '')
const readonly = computed(() => !!props.readonly)
const result = computed<any>(() => props.toolExecution?.result_json || {})
const output = computed<any>(() => (result.value?.output && typeof result.value.output === 'object') ? result.value.output : result.value)
const outputStatus = computed<string>(() => output.value?.status || '')
const message = computed<string>(() => output.value?.message || '')
const feedback = computed<string>(() => output.value?.feedback || '')
const confirmation = computed<any>(() => props.toolExecution?.confirmation || null)
const progressStage = computed<string>(() => props.toolExecution?.progress_stage || '')

const responded = ref(false)
const responding = ref(false)
const pendingChoice = ref<boolean | null>(null)
const respondError = ref('')
const showFeedback = ref(false)
const feedbackDraft = ref('')
const includeFlagged = ref(false)
const showNotSent = ref(false)
const activeSample = ref(0)
const liveRun = ref<any>(null)
const approvedRunId = ref<string | null>(null)

// What the card shows: the confirmation payload while live; after a reload,
// the tool's output (samples) plus the broadcast fetched by id.
const loaded = ref<any>(null)
// Samples remade in the panel while this card waits for review.
const resampled = ref<any>(null)
const baseCard = computed<any>(() => {
  const c = confirmation.value
  if (c && (c.samples || c.broadcast_id)) return c
  if (loaded.value) return loaded.value
  return null
})
const card = computed<any>(() => baseCard.value && resampled.value ? { ...baseCard.value, ...resampled.value } : baseCard.value)
function samplesFromRun(rows: any[]) {
  return (rows || []).map((s: any) => ({
    delivery_id: s.id, recipient: s.display_name || s.recipient_key, email: s.email, subject: s.subject,
    body: s.body, status: s.status, checks: s.checks || [], attachments: s.attachments || [], error: s.error,
  }))
}
function onPanelSampled(e: any) {
  const d = e?.detail || {}
  const p = d.payload || {}
  if (!baseCard.value || d.id !== baseCard.value.broadcast_id || phase.value !== 'review' || !p.run) return
  resampled.value = {
    run_id: p.run.id, to_send: p.run.to_send, skipped: p.run.skipped, unreachable: p.run.unreachable,
    flagged: p.run.flagged, samples: samplesFromRun(p.samples),
    not_sent: (p.not_sent || []).map((n: any) => ({ recipient: n.display_name || n.recipient_key, status: n.status, reason: n.skip_reason })),
    review: p.review || {},
  }
  rewritten.value = {}
  activeSample.value = 0
}
// Samples rewritten from this card ("Try again") replace the payload's copy.
const rewritten = ref<Record<string, any>>({})
const samples = computed<any[]>(() => (Array.isArray(card.value?.samples) ? card.value.samples : [])
  .map((s: any) => rewritten.value[s.delivery_id] ? { ...s, ...rewritten.value[s.delivery_id] } : s))
const HELD = ['skipped', 'unreachable']
const checkedSamples = computed<any[]>(() => samples.value.filter((s: any) => !HELD.includes(s.status)))
const failedSamples = computed<any[]>(() => checkedSamples.value.filter((s: any) => !sampleUsable(s)))
const passedCount = computed<number>(() => checkedSamples.value.filter((s: any) => sampleUsable(s) && (s.checks || []).length && !hasFailed(s)).length)
const retrying = ref<string | null>(null)
const retryError = ref('')
async function retrySample(s: any) {
  if (!s?.delivery_id || retrying.value) return
  retrying.value = s.delivery_id
  retryError.value = ''
  try {
    const { data, error } = await api.regenerate(s.delivery_id)
    if (error) { retryError.value = error; return }
    if (data) {
      rewritten.value = { ...rewritten.value, [s.delivery_id]: {
        subject: data.subject, body: data.body, status: data.status, checks: data.checks || [],
        error: data.error, attachments: data.attachments || s.attachments || [],
      } }
    }
  } finally { retrying.value = null }
}
const currentSample = computed<any>(() => samples.value[Math.min(activeSample.value, samples.value.length - 1)] || null)
const notSent = computed<any[]>(() => Array.isArray(card.value?.not_sent) ? card.value.not_sent : [])
const notSentCount = computed<number>(() => (card.value?.skipped || 0) + (card.value?.unreachable || 0) || notSent.value.length)
const channels = computed<string[]>(() => Array.isArray(card.value?.channels) ? card.value.channels : [])
const canApprove = computed<boolean>(() => card.value?.can_approve !== false)
const approveCount = computed<number>(() => Math.max(0, (card.value?.to_send || 0) - (includeFlagged.value ? 0 : (card.value?.flagged || 0))))

const phase = computed<string>(() => {
  if (isRunning.value) {
    if (!responded.value && confirmation.value?.confirmation_id &&
        ['awaiting_confirmation', 'awaiting_approval'].includes(progressStage.value)) return 'review'
    if (reviewState.value === 'pending') return 'review'
    if (responded.value || reviewState.value === 'approved') return 'sending'
    return 'preparing'
  }
  const s = outputStatus.value
  if (s === 'sending') {
    if (liveRun.value && BROADCAST_RUN_DONE.includes(liveRun.value.status)) {
      return ['sent', 'partially_sent'].includes(liveRun.value.status) ? 'sent' : 'failed'
    }
    return 'sending'
  }
  if (s === 'scheduled') return 'scheduled'
  if (s === 'waiting_approval') return 'waiting'
  if (['rejected', 'timed_out'].includes(s)) return 'rejected'
  if (s === 'draft') return 'draft'
  return 'failed'
})
const interactive = computed(() => phase.value === 'review' && !readonly.value && !!confirmation.value?.confirmation_id)

const progressPct = computed<number>(() => {
  const r = liveRun.value
  if (!r || !r.to_send) return 0
  return Math.min(100, Math.round(((r.sent || 0) + (r.failed || 0)) / r.to_send * 100))
})
const sendingLabel = computed(() => liveRun.value
  ? t('tools.createBroadcast.sendingProgress', { sent: liveRun.value.sent || 0, total: liveRun.value.to_send || 0 })
  : t('tools.createBroadcast.sending'))

// The saved broadcast (inputs, audience, schedule) and the run's review
// facts: shown on the card so approving needs no trip to the panel.
const info = ref<any>(null)
const review = computed<any>(() => card.value?.review || {})
const recipientNames = computed<string>(() => (review.value.recipients_preview || []).slice(0, 3).map((r: any) => r.name).filter(Boolean).join(', '))
const moreRecipients = computed<number>(() => {
  const shown = Math.min(3, (review.value.recipients_preview || []).length)
  return shown ? Math.max(0, (card.value?.to_send || 0) - shown) : 0
})
const stepTitle = (id?: string | null) => (id && info.value?.step_titles?.[id]) || ''
const sourceTitle = computed<string>(() => stepTitle(info.value?.recipients_step_id))
const audienceLine = computed<string>(() => [
  ...(info.value?.audience_groups || []).map((g: any) => g.name),
  ...(info.value?.audience_users || []).map((u: any) => u.name || u.email),
].filter(Boolean).join(', '))
const fileLines = computed<any[]>(() => (info.value?.details || []).map((d: any) => ({ title: stepTitle(d.step_id) || d.step_id, mode: d.mode })))
const SCHEDULE_LABELS: Record<string, string> = { '0 8 * * 1': 'broadcasts.panel.weeklyMonday', '0 8 1 * *': 'broadcasts.panel.monthly', '0 8 * * *': 'broadcasts.panel.daily' }
const whenLabel = computed<string>(() => {
  const cron = info.value?.schedule?.cron
  if (!cron) return t('tools.createBroadcast.whenNow')
  const key = SCHEDULE_LABELS[cron]
  return t('tools.createBroadcast.whenSchedule', { schedule: key ? t(key) : cron })
})
const dataAsOf = computed<string>(() => {
  const at = review.value.data_at
  if (!at) return ''
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(at) ? at : at + 'Z')
  return isNaN(d.getTime()) ? '' : d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
})
async function loadInfo(id?: string) {
  if (!id || readonly.value || info.value?.id === id) return
  const { data } = await api.get(id)
  if (data?.broadcast) info.value = data.broadcast
}
watch(() => card.value?.broadcast_id, (id) => { if (id) loadInfo(id) }, { immediate: true })

function channelLabel(c: string) {
  const key = `broadcasts.channels.${c}`
  const v = t(key)
  return v === key ? c : v
}
function hasFailed(s: any) { return (s?.checks || []).some((c: any) => c && c.ok === false) }

// Reload: rebuild the card from the output and the saved broadcast.
async function loadFromOutput() {
  const o = output.value
  if (!o?.broadcast_id || confirmation.value?.samples || readonly.value) return
  const { data } = await api.get(o.broadcast_id)
  const bc = data?.broadcast
  if (bc) info.value = bc
  loaded.value = {
    broadcast_id: o.broadcast_id,
    run_id: o.run_id,
    title: bc?.title || args.value.title,
    channels: bc?.channels || args.value.channels || [],
    mode: bc?.mode || (args.value.recipients_step_id ? 'personal' : 'same'),
    can_approve: bc?.can_approve,
    to_send: o.to_send, skipped: o.skipped, unreachable: o.unreachable, flagged: o.flagged,
    samples: (o.samples || []).map((s: any) => ({ ...s, attachments: s.attachments || [] })),
    not_sent: [],
  }
  // The broadcast's latest run is this card's run: use its fuller samples
  // (address, attachments) and the list of who was not sent.
  if (data?.run?.id && data.run.id === o.run_id) {
    loaded.value.samples = samplesFromRun(data.samples)
    loaded.value.not_sent = (data.not_sent || []).map((n: any) => ({ recipient: n.display_name || n.recipient_key, status: n.status, reason: n.skip_reason }))
    loaded.value.review = data.review || {}
  }
}

// Follow the run after approval.
const runId = computed<string | null>(() => approvedRunId.value || output.value?.run_id || card.value?.run_id || null)
const following = computed(() => !readonly.value && !!runId.value &&
  (phase.value === 'sending' || (liveRun.value && !BROADCAST_RUN_DONE.includes(liveRun.value.status) && outputStatus.value === 'sending')))
async function poll() {
  if (!runId.value) return
  const { data } = await api.run(runId.value)
  if (data?.run) liveRun.value = data.run
}
useVisiblePoll(poll, 2500, () => !!following.value && !(liveRun.value && BROADCAST_RUN_DONE.includes(liveRun.value.status)))
watch(() => outputStatus.value, (s) => { if (s === 'sending') poll() })

const { markConfirmationAnswered } = useToolConfirmations()

async function respond(approved: boolean) {
  const cid = confirmation.value?.confirmation_id
  if (!cid || !props.systemCompletionId || responding.value) return
  responding.value = true
  pendingChoice.value = approved
  respondError.value = ''
  try {
    const { error } = await useMyFetch(`/completions/${props.systemCompletionId}/mcp_tool_confirmations/${cid}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        approved,
        remember: false,
        response: approved
          ? { action: 'approve', run_id: card.value?.run_id || null, include_flagged: includeFlagged.value }
          : { action: 'request_changes', feedback: feedbackDraft.value.trim() },
      }),
    })
    if (error?.value) {
      const code = (error.value as any)?.statusCode
      respondError.value = code === 410 ? t('tools.createBroadcast.expired') : t('tools.createBroadcast.respondFailed')
      return
    }
    responded.value = true
    if (approved) approvedRunId.value = card.value?.run_id || null
    markConfirmationAnswered(cid)
  } catch {
    respondError.value = t('tools.createBroadcast.respondFailed')
  } finally {
    responding.value = false
    pendingChoice.value = null
  }
}

// Approved in the Broadcast panel while this card waits: answer the card.
async function onPanelApproved(e: any) {
  const d = e?.detail || {}
  const cid = confirmation.value?.confirmation_id
  if (!cid || !props.systemCompletionId || responded.value || d.id !== card.value?.broadcast_id) return
  approvedRunId.value = d.runId || null
  responded.value = true
  try {
    await useMyFetch(`/completions/${props.systemCompletionId}/mcp_tool_confirmations/${cid}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ approved: true, remember: false, response: { action: 'approved_in_panel', run_id: d.runId || null } }),
    })
    markConfirmationAnswered(cid)
  } catch {}
}

onMounted(() => {
  window.addEventListener('broadcast:approved', onPanelApproved)
  window.addEventListener('broadcast:sampled', onPanelSampled)
  if (!isRunning.value) loadFromOutput().then(() => { if (outputStatus.value === 'sending') poll() })
})
onBeforeUnmount(() => {
  window.removeEventListener('broadcast:approved', onPanelApproved)
  window.removeEventListener('broadcast:sampled', onPanelSampled)
})
</script>
