<template>
  <div class="min-w-0" data-testid="create-broadcast-tool">
    <ToolCallHeader :tool-execution="toolExecution" icon="heroicons-megaphone" :expanded="toolHeaderExpanded" @toggle="toolHeaderExpanded = !toolHeaderExpanded">
      <template #label>
        <template v-if="phase === 'preparing'">{{ t('tools.createBroadcast.preparing', { title: args.title || '' }) }}</template>
        <template v-else-if="phase === 'review'">{{ interactive && canApprove ? t('tools.createBroadcast.review') : t('tools.createBroadcast.waitingReview') }}</template>
        <template v-else-if="phase === 'prepared'">{{ t('tools.createBroadcast.prepared') }}</template>
        <template v-else-if="phase === 'closed'">{{ t('tools.createBroadcast.closed') }}</template>
        <template v-else-if="phase === 'sending'">{{ sendingLabel }}</template>
        <template v-else-if="phase === 'sent'">{{ t('tools.createBroadcast.sent', { n: liveRun?.sent ?? output.to_send ?? 0 }, liveRun?.sent ?? output.to_send ?? 0) }}</template>
        <template v-else-if="phase === 'scheduled'">{{ t('tools.createBroadcast.scheduled') }}</template>
        <template v-else-if="phase === 'waiting'">{{ t('tools.createBroadcast.waitingSecond') }}</template>
        <template v-else-if="phase === 'rejected'">{{ t('tools.createBroadcast.rejected') }}</template>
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
                <span v-if="phase === 'review' && liveRun?.stale" class="text-amber-600 dark:text-amber-400" data-testid="broadcast-stale"> · {{ t('broadcasts.panel.stale') }}</span>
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
            <template v-if="checkedSamples.length && phase !== 'closed'">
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
          <BroadcastChannelProgress :run="liveRun" :t="t" class="text-chat-2 text-gray-600 dark:text-gray-300 mb-1" />
          <div class="h-1.5 rounded-full bg-gray-100 dark:bg-gray-800 overflow-hidden">
            <div class="h-full bg-blue-500 transition-all duration-500" :style="{ width: progressPct + '%' }"></div>
          </div>
        </div>

        <div v-if="phase === 'closed'" class="border-t border-gray-100 dark:border-gray-800 px-3 py-2 text-chat-2 text-ink-muted" data-testid="broadcast-closed">{{ t('tools.createBroadcast.closedNote') }}</div>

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
          <div v-if="!showFeedback && canApprove && failedSamples.length" class="text-chat-2 text-red-600 dark:text-red-400 mb-1.5" data-testid="broadcast-approve-blocked">
            {{ t('broadcasts.failed.blocked', { n: failedSamples.length }, failedSamples.length) }}
          </div>
          <p v-if="!showFeedback && canApprove" class="text-chat-3 text-ink-muted mb-1.5" data-testid="broadcast-review-note">{{ t('tools.createBroadcast.reviewNote') }}</p>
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
                @click="approve"
              >
                <Spinner v-if="responding" class="w-3 h-3" />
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
                :disabled="!feedbackDraft.trim()"
                data-testid="broadcast-send-feedback"
                @click="requestChanges"
              >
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
import BroadcastChannelProgress from '~/components/broadcast/BroadcastChannelProgress.vue'
import { useBroadcasts, openBroadcastPanel, sampleUsable, sampleFailReason, announceBroadcastApproved, announceBroadcastChanged, BROADCAST_RUN_DONE } from '~/composables/useBroadcasts'
import { broadcastReviewPhase } from '~/utils/broadcastReview'

const { t } = useResponseI18n()
const toolHeaderExpanded = ref(true)

const props = defineProps<{
  toolExecution: {
    status: string
    arguments_json?: any
    result_json?: any
  }
  systemCompletionId?: string
  readonly?: boolean
}>()

const api = useBroadcasts()
const args = computed<any>(() => props.toolExecution?.arguments_json || {})
const status = computed<string>(() => props.toolExecution?.status || '')
const isRunning = computed(() => ['running', 'in_progress'].includes(status.value))
const readonly = computed(() => !!props.readonly)
const result = computed<any>(() => props.toolExecution?.result_json || {})
const output = computed<any>(() => (result.value?.output && typeof result.value.output === 'object') ? result.value.output : result.value)
const outputStatus = computed<string>(() => output.value?.status || '')
// A result still waiting for a person says how the run ended, not the output.
const message = computed<string>(() => (awaiting.value ? liveRun.value?.error : output.value?.message) || '')
const feedback = computed<string>(() => output.value?.feedback || '')

const responding = ref(false)
const respondError = ref('')
const showFeedback = ref(false)
const feedbackDraft = ref('')
const showNotSent = ref(false)
const activeSample = ref(0)
const liveRun = ref<any>(null)
// The broadcast as it is now: its newest run and version.
const latestRunId = ref<string | null>(null)
const version = ref<number | null>(null)
const loadFailed = ref(false)

// What the card shows: the tool's output (samples) plus the broadcast
// fetched by id.
const loaded = ref<any>(null)
// Samples remade in the panel while this card waits for review.
const resampled = ref<any>(null)
const card = computed<any>(() => loaded.value && resampled.value ? { ...loaded.value, ...resampled.value } : loaded.value)
function samplesFromRun(rows: any[]) {
  return (rows || []).map((s: any) => ({
    delivery_id: s.id, recipient: s.display_name || s.recipient_key, email: s.email, subject: s.subject,
    body: s.body, status: s.status, checks: s.checks || [], attachments: s.attachments || [], error: s.error,
  }))
}
function onPanelSampled(e: any) {
  const d = e?.detail || {}
  const p = d.payload || {}
  if (!loaded.value || d.id !== loaded.value.broadcast_id || !p.run) return
  // The newest card follows, also when an edit in the panel had just closed it.
  if (phase.value !== 'review' && !(phase.value === 'closed' && runId.value === latestRunId.value)) return
  resampled.value = {
    run_id: p.run.id, to_send: p.run.to_send, skipped: p.run.skipped, unreachable: p.run.unreachable,
    samples: samplesFromRun(p.samples),
    not_sent: (p.not_sent || []).map((n: any) => ({ recipient: n.display_name || n.recipient_key, status: n.status, reason: n.skip_reason })),
    review: p.review || {},
  }
  changes++
  liveRun.value = p.run
  latestRunId.value = p.run.id
  version.value = p.broadcast?.version ?? p.run.version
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
const approveCount = computed<number>(() => card.value?.to_send || 0)

// Results left waiting for a person. Cards that closed on the old time limit
// ('timed_out') come back to life if their samples can still be approved.
const awaiting = computed(() => ['awaiting_review', 'timed_out'].includes(outputStatus.value))
const phase = computed<string>(() => {
  if (isRunning.value) return 'preparing'
  const s = outputStatus.value
  if (awaiting.value) {
    // No live state (a shared transcript, or a broadcast this viewer can't
    // open): say what this step did, not where the broadcast stands.
    if (readonly.value || loadFailed.value) return 'prepared'
    const p = broadcastReviewPhase(liveRun.value, latestRunId.value, version.value)
    return p === 'loading' ? 'prepared' : p
  }
  if (s === 'sending') {
    if (liveRun.value && BROADCAST_RUN_DONE.includes(liveRun.value.status)) {
      return ['sent', 'partially_sent'].includes(liveRun.value.status) ? 'sent' : 'failed'
    }
    return 'sending'
  }
  if (s === 'scheduled') return 'scheduled'
  if (s === 'waiting_approval') return 'waiting'
  if (s === 'rejected') return 'rejected'
  if (s === 'draft') return 'draft'
  return 'failed'
})
const interactive = computed(() => phase.value === 'review' && !readonly.value && !!card.value)

const progressPct = computed<number>(() => {
  const r = liveRun.value
  if (!r || !r.to_send) return 0
  if (['sent', 'partially_sent', 'failed'].includes(r.status)) return 100  // done; WhatsApp copies may still wait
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
const { getCronLabel } = useCronLabel(t)
const whenLabel = computed<string>(() => {
  const cron = info.value?.schedule?.cron
  if (!cron) return t('tools.createBroadcast.whenNow')
  return t('tools.createBroadcast.whenSchedule', { schedule: getCronLabel(cron) })
})
const dataAsOf = computed<string>(() => {
  const at = review.value.data_at
  if (!at) return ''
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(at) ? at : at + 'Z')
  if (isNaN(d.getTime())) return ''
  const time: any = { hour: '2-digit', minute: '2-digit' }
  // The card can wait for days: a time alone would read as today's.
  return d.toDateString() === new Date().toDateString()
    ? d.toLocaleTimeString([], time)
    : d.toLocaleString([], { day: 'numeric', month: 'short', ...time })
})
function channelLabel(c: string) {
  const key = `broadcasts.channels.${c}`
  const v = t(key)
  return v === key ? c : v
}
function hasFailed(s: any) { return (s?.checks || []).some((c: any) => c && c.ok === false) }

// Build the card from the output and the saved broadcast.
async function loadFromOutput() {
  const o = output.value
  if (!o?.broadcast_id || readonly.value) return
  const { data } = await api.get(o.broadcast_id)
  await applyState(data)
  const bc = data?.broadcast
  loaded.value = {
    broadcast_id: o.broadcast_id,
    run_id: o.run_id,
    title: bc?.title || args.value.title,
    channels: bc?.channels || args.value.channels || [],
    mode: bc?.mode || (args.value.recipients_step_id ? 'personal' : 'same'),
    can_approve: bc?.can_approve,
    to_send: o.to_send, skipped: o.skipped, unreachable: o.unreachable,
    samples: (o.samples || []).map((s: any) => ({ ...s, attachments: s.attachments || [] })),
    not_sent: [],
  }
  // The broadcast's latest run is this card's run: use its fuller samples
  // (address, attachments) and the list of who was not sent.
  if (data?.run?.id && data.run.id === o.run_id) {
    loaded.value.to_send = data.run.to_send
    loaded.value.samples = samplesFromRun(data.samples)
    loaded.value.not_sent = (data.not_sent || []).map((n: any) => ({ recipient: n.display_name || n.recipient_key, status: n.status, reason: n.skip_reason }))
    loaded.value.review = data.review || {}
  }
}

// Where the card's run stands: from the broadcast, or fetched on its own when
// newer samples exist.
const runId = computed<string | null>(() => card.value?.run_id || output.value?.run_id || null)
async function applyState(data: any) {
  loadFailed.value = !data?.broadcast
  if (!data?.broadcast) return
  info.value = data.broadcast
  version.value = data.broadcast.version
  latestRunId.value = data.run?.id || null
  if (data.run && data.run.id === runId.value) liveRun.value = data.run
  else await poll()
}
// Counts what happened on this card, so a check that was already on its way
// can't put back the state from before it.
let changes = 0
async function refreshState() {
  if (!card.value?.broadcast_id) return
  const before = changes
  const { data } = await api.get(card.value.broadcast_id)
  // One failed check keeps what is shown; the next one tries again.
  if (data?.broadcast && before === changes) await applyState(data)
}
async function poll() {
  if (!runId.value) return
  const { data } = await api.run(runId.value)
  if (data?.run) liveRun.value = data.run
}
// Follow the run while it sends. Until then look now and then: it can be
// approved, changed or replaced in the panel, by another person or by the agent.
useVisiblePoll(poll, 2500, () => !readonly.value && phase.value === 'sending')
useVisiblePoll(refreshState, 15000, () => !readonly.value && awaiting.value && ['review', 'waiting', 'scheduled'].includes(phase.value))

async function approve() {
  const id = runId.value
  if (!id || responding.value) return
  responding.value = true
  respondError.value = ''
  try {
    const { data, error } = await api.approve(id)
    if (data?.run) {
      changes++
      liveRun.value = data.run
      announceBroadcastApproved(card.value.broadcast_id, data.run.id)
      announceBroadcastChanged(card.value.broadcast_id)
      return
    }
    respondError.value = error || t('tools.createBroadcast.respondFailed')
    // Refused, often because the samples are no longer the current ones.
    await refreshState()
  } finally {
    responding.value = false
  }
}

// The agent's run is over, so a request for changes is a normal message.
function requestChanges() {
  const text = feedbackDraft.value.trim()
  if (!text) return
  window.dispatchEvent(new CustomEvent('prompt:prefill', {
    detail: { text: t('tools.createBroadcast.changesPrompt', { title: card.value?.title || '', feedback: text }), autoSubmit: true },
  }))
  feedbackDraft.value = ''
  showFeedback.value = false
}

// Approved in the Broadcast panel, or changed by the agent.
function onBroadcastChanged(e: any) {
  if (awaiting.value && e?.detail?.id === card.value?.broadcast_id) refreshState()
}

onMounted(() => {
  window.addEventListener('broadcast:approved', onBroadcastChanged)
  window.addEventListener('broadcast:changed', onBroadcastChanged)
  window.addEventListener('broadcast:sampled', onPanelSampled)
})
// On a reload the output is there at once; live, when the tool finishes.
watch(() => !isRunning.value && output.value?.run_id, (ready) => { if (ready) loadFromOutput() }, { immediate: true })
onBeforeUnmount(() => {
  window.removeEventListener('broadcast:approved', onBroadcastChanged)
  window.removeEventListener('broadcast:changed', onBroadcastChanged)
  window.removeEventListener('broadcast:sampled', onPanelSampled)
})
</script>
