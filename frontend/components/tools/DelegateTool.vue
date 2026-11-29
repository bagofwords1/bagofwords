<template>
  <div class="min-w-0" :data-testid="`delegate-card-${subAgentId || 'refused'}`">
    <!-- Header line -->
    <ToolCallHeader :tool-execution="toolExecution" icon="heroicons-user-group" :expanded="toolHeaderExpanded" :running="displayStatus === 'in_progress' || displayStatus === 'running'" @toggle="toggleExpanded">
      <template #label>{{ title }}</template>
      <template #actions><button
        v-if="isLive && !readonly"
        class="ms-auto inline-flex items-center gap-0.5 text-chat-2 text-red-600 hover:text-red-800 flex-shrink-0"
        :disabled="stopping"
        :title="t('tools.delegate.stop')"
        data-testid="delegate-stop"
        @click.stop="stop"
      ><Icon name="heroicons-stop" class="w-3 h-3" /><span>{{ stopping ? t('tools.delegate.stopping') : t('tools.delegate.stop') }}</span></button></template>
    </ToolCallHeader>
    <div class="tool-call-details w-full min-w-0 mt-1">
      <!-- Always visible: status, steps, elapsed, tokens, goal; a finished
           card also previews its summary while collapsed. -->
      <div class="ms-5 flex flex-wrap items-center gap-2 text-chat-3 text-ink-muted" data-testid="delegate-meta"><span v-if="outcome" class="px-1.5 py-0.5 rounded text-chat-3 font-medium flex-shrink-0" :class="outcomeClass">{{ t(`tools.delegate.outcomes.${outcome}`, outcome) }}<span v-if="confidence !== null"> · {{ Math.round(confidence * 100) }}%</span></span><span v-else-if="refused" class="px-1.5 py-0.5 rounded text-chat-3 font-medium bg-gray-100 dark:bg-gray-800 text-ink-muted flex-shrink-0">{{ t('tools.delegate.refused') }}</span><span v-else class="text-chat-3 text-ink-muted flex-shrink-0">{{ t(`tools.delegate.status.${displayStatus}`, displayStatus) }}</span><span class="text-chat-3 text-ink-muted flex-shrink-0 tabular-nums" dir="ltr">
      <template v-if="stepsLabel">{{ stepsLabel }}</template>
      <template v-if="elapsedLabel"> · {{ elapsedLabel }}</template>
      <template v-if="tokensLabel"> · {{ tokensLabel }}</template></span></div>

    <!-- Refused: say why -->
    <p v-if="refused" dir="auto" class="ms-5 mt-0.5 text-chat-2 text-gray-500 dark:text-gray-400">{{ refused }}</p>
    <p v-else-if="goal" class="ms-5 mt-0.5 text-chat-2 text-ink-muted line-clamp-2" dir="auto" :title="goal" data-testid="delegate-goal">{{ goal }}</p>
    <p v-if="!toolHeaderExpanded && record?.summary" class="ms-5 mt-0.5 text-chat-2 text-ink-2 line-clamp-1" dir="auto" :title="record.summary" data-testid="delegate-summary-preview">{{ record.summary }}</p>

    <!-- Body -->
    <div v-if="toolHeaderExpanded && canExpand" class="ms-5 mt-1.5 space-y-2 text-chat-2 text-gray-600 dark:text-gray-400">

      <!-- Scope: only when the parent narrowed the child -->
      <p v-if="scopeLabel" class="text-chat-3 text-ink-muted" dir="auto" data-testid="delegate-scope"><Icon :name="scopeIsFolders ? 'heroicons-folder' : 'heroicons-circle-stack'" class="w-3 h-3 inline-block align-[-2px] me-1" /><bdi>{{ scopeLabel }}</bdi></p>

      <!-- Live: latest tool calls -->
      <ul v-if="isLive && calls.length" class="space-y-0.5" data-testid="delegate-steps">
        <li v-for="(c, i) in calls.slice(-6)" :key="i" class="flex items-center gap-1 text-chat-2">
          <Spinner v-if="c.status === 'in_progress' || c.status === 'running'" class="w-2.5 h-2.5 text-blue-400 flex-shrink-0" />
          <Icon v-else :name="c.status === 'success' ? 'heroicons-check' : 'heroicons-x-mark'" class="w-3 h-3 flex-shrink-0" :class="c.status === 'success' ? 'text-green-500' : 'text-ink-muted'" />
          <span class="truncate" dir="auto" :title="c.summary || c.title">{{ c.title }}</span>
          <span v-if="c.duration_ms" class="text-chat-3 text-ink-muted flex-shrink-0 tabular-nums">{{ Math.round(c.duration_ms / 1000) }}s</span>
        </li>
      </ul>
      <p v-else-if="isLive" class="text-chat-2 text-ink-muted">{{ t('tools.delegate.noCallsYet') }}</p>

      <!-- Finished: the record -->
      <template v-if="record">
        <p v-if="record.summary" dir="auto" class="text-gray-700 dark:text-gray-300">{{ record.summary }}</p>
        <div v-if="record.findings?.length">
          <div class="text-chat-3 uppercase tracking-wide text-ink-muted mb-0.5">{{ t('tools.delegate.findings') }}</div>
          <ul class="list-disc ms-4 space-y-0.5">
            <li v-for="(f, i) in record.findings" :key="i"><bdi>{{ f.claim }}</bdi><span v-if="f.magnitude" class="text-ink-muted"> ({{ f.magnitude }})</span></li>
          </ul>
        </div>
        <div v-if="record.ruled_out?.length">
          <div class="text-chat-3 uppercase tracking-wide text-ink-muted mb-0.5">{{ t('tools.delegate.ruledOut') }}</div>
          <ul class="list-disc ms-4 space-y-0.5"><li v-for="(r, i) in record.ruled_out" :key="i"><bdi>{{ r }}</bdi></li></ul>
        </div>
        <div v-if="record.caveats?.length">
          <div class="text-chat-3 uppercase tracking-wide text-ink-muted mb-0.5">{{ t('tools.delegate.caveats') }}</div>
          <ul class="list-disc ms-4 space-y-0.5"><li v-for="(c, i) in record.caveats" :key="i"><bdi>{{ c }}</bdi></li></ul>
        </div>
        <p v-if="record.unknown" class="text-amber-700 dark:text-amber-400"><span class="font-medium">{{ t('tools.delegate.unknown') }}:</span> <bdi>{{ record.unknown }}</bdi></p>
        <div v-if="record.evidence?.length" class="flex flex-wrap gap-1">
          <span v-for="(e, i) in record.evidence" :key="i" class="px-1.5 py-0.5 rounded bg-gray-100 dark:bg-gray-800 text-chat-3 text-ink-muted" :title="e.id">{{ e.kind }}<span v-if="e.label">: {{ e.label }}</span></span>
        </div>
        <p v-if="record.synthesized" class="text-chat-2 text-ink-muted italic">{{ t('tools.delegate.synthesized') }}</p>
      </template>

      <div v-if="detail?.messages?.length" class="space-y-2" data-testid="sub-agent-message-history">
        <div class="text-chat-3 uppercase tracking-wide text-ink-muted">{{ t('tools.messageSubAgent.messages') }}</div>
        <div v-for="message in detail.messages" :key="message.message_id" class="rounded-md border border-gray-200 dark:border-gray-700 p-2">
          <div class="flex flex-wrap items-center gap-1 text-chat-3 text-ink-muted">
            <span>{{ message.sender === 'parent' ? t('tools.messageSubAgent.parent') : title }}</span>
            <span aria-hidden="true" class="inline-block rtl:rotate-180">→</span>
            <span>{{ message.recipient === 'parent' ? t('tools.messageSubAgent.parent') : title }}</span>
            <span class="ms-auto">{{ t(`tools.messageSubAgent.states.${message.status}`) }}</span>
          </div>
          <p class="mt-1 whitespace-pre-wrap break-words" dir="auto">{{ message.body }}</p>
        </div>
      </div>

      <!-- Envelope line -->
      <div v-if="envelope" class="text-chat-3 text-ink-muted flex flex-wrap gap-x-2">
        <span v-if="envelope.exit_reason">{{ t('tools.delegate.exit') }}: {{ envelope.exit_reason }}</span>
        <span v-if="envelope.model">{{ envelope.model }}</span>
        <span v-if="noteId" class="cursor-pointer hover:text-blue-600" @click.stop="emit('openNote', noteId)">{{ t('tools.delegate.openNote') }}</span>
      </div>
    </div>
  
    </div>
  </div>
</template>

<script setup lang="ts">
import ToolCallHeader from '~/components/tools/ToolCallHeader.vue'
import { computed, inject, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useResponseI18n } from '~/composables/useResponseI18n'
import Spinner from '~/components/Spinner.vue'

const { t } = useResponseI18n()

interface ToolExecution {
  id: string
  tool_name: string
  status: string
  arguments_json?: any
  result_json?: any
  started_at?: string
}

const props = defineProps<{
  toolExecution: ToolExecution
  readonly?: boolean
  reportId?: string
  canExpand?: boolean
}>()
const emit = defineEmits<{ (e: 'openNote', noteId: string): void }>()

// The report page polls GET /reports/{id}/sub-agents while any wave is live and
// provides the rows by id; the card reads them so N cards cost one poll.
const subAgents = inject<any>('subAgents', null)

// Open/closed state of the card. A live card opens by default (its call feed
// is the point); a finished one collapses to its status line and a one-line
// summary, unless the reader opened or closed it themselves.
const toolHeaderExpanded = ref(false)
const userToggled = ref(false)
function toggleExpanded() {
  userToggled.value = true
  toolHeaderExpanded.value = !toolHeaderExpanded.value
}
const stopping = ref(false)
const detail = ref<any>(null)
const now = ref(Date.now())
let tick: ReturnType<typeof setInterval> | null = null
let detailTimer: ReturnType<typeof setInterval> | null = null

const rj = computed<any>(() => props.toolExecution?.result_json || {})
const args = computed<any>(() => props.toolExecution?.arguments_json || {})
const subAgentId = computed<string | null>(() => rj.value?.sub_agent_id || null)
const refused = computed<string | null>(() => (rj.value?.status === 'refused' ? (rj.value?.refused || t('tools.delegate.refused')) : null))
const live = computed<any>(() => (subAgentId.value && subAgents?.byId?.value?.[subAgentId.value]) || null)
const title = computed(() => live.value?.title || rj.value?.title || args.value?.title || t('tools.delegate.label'))
const goal = computed(() => live.value?.goal || detail.value?.goal || args.value?.goal || '')
// What the child may reach, when the parent narrowed it: its folders first
// (they carry the folder knowledge too), else the agents it was given.
const scopeFolders = computed<string[]>(() => (rj.value?.folders || []).map((f: any) => f?.path || f?.id).filter(Boolean))
const scopeIsFolders = computed(() => scopeFolders.value.length > 0)
const scopeLabel = computed<string>(() => {
  const folders = scopeFolders.value
  if (folders.length) return t('tools.delegate.scopeFolders', { list: folders.join(', ') })
  if (!(args.value?.agent_ids || []).length) return ''
  const agents = (rj.value?.agents || []).map((a: any) => a?.name || a?.id).filter(Boolean)
  return agents.length ? t('tools.delegate.scopeAgents', { list: agents.join(', ') }) : ''
})
const status = computed<string>(() => {
  if (refused.value) return 'refused'
  return detail.value?.status || live.value?.status || rj.value?.status || (props.toolExecution?.status === 'in_progress' ? 'running' : 'running')
})
const displayStatus = computed(() => status.value === 'waiting' && (live.value?.wait_reason || detail.value?.wait_reason) === 'slot' ? 'pending' : status.value)
const isLive = computed(() => !refused.value && (status.value === 'running' || status.value === 'pending' || status.value === 'waiting'))
const record = computed<any>(() => detail.value?.record || live.value?.record || rj.value?.record || null)
const outcome = computed<string | null>(() => record.value?.outcome || live.value?.outcome || null)
const confidence = computed<number | null>(() => {
  const c = record.value?.confidence ?? live.value?.confidence
  return typeof c === 'number' ? c : null
})
const envelope = computed<any>(() => detail.value?.envelope || rj.value?.envelope || null)
const noteId = computed<string | null>(() => record.value?.report_note_id || rj.value?.report_note_id || live.value?.report_note_id || null)
const calls = computed<any[]>(() => detail.value?.calls || [])
const canExpand = computed(() => !refused.value)

const stepsUsed = computed<number | null>(() => {
  const v = detail.value?.steps_used ?? live.value?.steps_used ?? rj.value?.steps_used ?? envelope.value?.steps_used
  return typeof v === 'number' ? v : null
})
const maxSteps = computed<number | null>(() => live.value?.max_steps ?? detail.value?.max_steps ?? rj.value?.max_steps ?? envelope.value?.max_steps ?? null)
const stepsLabel = computed(() => {
  if (stepsUsed.value === null) return ''
  return isLive.value && maxSteps.value ? `${stepsUsed.value}/${maxSteps.value} ${t('tools.delegate.steps')}` : `${stepsUsed.value} ${t('tools.delegate.steps')}`
})
const tokensLabel = computed(() => {
  const tk = live.value?.tokens || envelope.value?.tokens || rj.value?.envelope?.tokens
  const total = tk?.total_tokens ?? ((tk?.prompt_tokens || 0) + (tk?.completion_tokens || 0))
  if (!total) return ''
  return total >= 1000 ? `${(total / 1000).toFixed(total >= 10000 ? 0 : 1)}k tok` : `${total} tok`
})

function parseServerTimestamp(v: any): number | null {
  if (!v) return null
  const s = String(v)
  const ts = Date.parse(/Z|[+-]\d{2}:?\d{2}$/.test(s) ? s : s + 'Z')
  return Number.isNaN(ts) ? null : ts
}
const elapsedLabel = computed(() => {
  const start = parseServerTimestamp(live.value?.started_at || detail.value?.started_at)
  if (!start) return ''
  const end = isLive.value ? now.value : (parseServerTimestamp(live.value?.finished_at || detail.value?.finished_at) || now.value)
  const s = Math.max(0, Math.floor((end - start) / 1000))
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${String(s % 60).padStart(2, '0')}s`
})

const stateIcon = computed(() => {
  if (refused.value) return 'heroicons-no-symbol'
  switch (status.value) {
    case 'finished': return outcome.value === 'refuted' ? 'heroicons-x-circle' : 'heroicons-check-circle'
    case 'failed': return 'heroicons-exclamation-circle'
    case 'timed_out': return 'heroicons-clock'
    case 'interrupted': return 'heroicons-stop-circle'
    default: return 'heroicons-arrow-path'
  }
})
const stateIconClass = computed(() => {
  switch (status.value) {
    case 'finished': return outcome.value === 'refuted' ? 'text-ink-muted' : 'text-green-500'
    case 'failed': return 'text-red-400'
    case 'timed_out': return 'text-amber-500'
    default: return 'text-ink-muted'
  }
})
const outcomeClass = computed(() => {
  switch (outcome.value) {
    case 'supported':
    case 'done': return 'bg-green-50 text-green-700 dark:bg-green-900/30 dark:text-green-300'
    case 'refuted': return 'bg-gray-100 text-gray-600 dark:bg-gray-800 dark:text-gray-300'
    case 'inconclusive':
    case 'partial': return 'bg-amber-50 text-amber-700 dark:bg-amber-900/30 dark:text-amber-300'
    case 'blocked': return 'bg-red-50 text-red-700 dark:bg-red-900/30 dark:text-red-300'
    default: return 'bg-gray-100 text-gray-600'
  }
})

async function fetchDetail() {
  if (!props.reportId || !subAgentId.value || props.readonly) return
  try {
    const { data } = await useMyFetch(`/reports/${props.reportId}/sub-agents/${subAgentId.value}`)
    if (data.value) detail.value = data.value
  } catch { /* keep the last snapshot */ }
}
async function stop() {
  if (!props.reportId || !subAgentId.value) return
  stopping.value = true
  try {
    await useMyFetch(`/reports/${props.reportId}/sub-agents/${subAgentId.value}/stop`, { method: 'POST' })
    await fetchDetail()
    subAgents?.refresh?.()
  } catch (e) {
    console.error('Failed to stop sub-agent', e)
  } finally {
    stopping.value = false
  }
}

function syncDetailPolling() {
  if (detailTimer) { clearInterval(detailTimer); detailTimer = null }
  if (toolHeaderExpanded.value && !props.readonly) {
    // A finished card already has its result in the wave snapshot, but its
    // durable message history is only returned by the detail endpoint.
    fetchDetail()
    // Poll only while the child is actually running: queued/waiting cards have
    // no calls yet, so at most `sub_agent_concurrency` cards poll at once even
    // though every live card is open.
    if (status.value === 'running') detailTimer = setInterval(fetchDetail, 3000)
  }
}
// Default open while live, collapsed once finished, until the reader toggles.
watch(isLive, (v) => { if (!userToggled.value) toolHeaderExpanded.value = v }, { immediate: true })
watch([toolHeaderExpanded, status], syncDetailPolling, { immediate: true })
// When the run ends, pull the final record once (envelope + calls).
watch(isLive, (v, prev) => { if (prev && !v) fetchDetail() })

onMounted(() => {
  tick = setInterval(() => { now.value = Date.now() }, 1000)
  if (!isLive.value && subAgentId.value && !record.value && !props.readonly) fetchDetail()
})
onBeforeUnmount(() => {
  if (tick) clearInterval(tick)
  if (detailTimer) clearInterval(detailTimer)
})
</script>
