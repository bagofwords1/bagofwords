<template>
  <div class="min-w-0">
    <!-- Status header -->
    <ToolCallHeader :tool-execution="toolExecution" icon="heroicons-book-open" :expanded="toolHeaderExpanded" @toggle="toolHeaderExpanded = !toolHeaderExpanded">
      <template #label>
      <template v-if="status === 'running'">
      <template v-if="instructionText">{{ t('tools.createInstruction.creatingPrefix', { text: truncatedText }) }}</template>
      <template v-else>{{ t('tools.createInstruction.creating') }}</template></template>
      <template v-else-if="isSuccess">{{ truncatedText }}</template>
      <template v-else-if="awaitsAnswer">{{ t('tools.createInstruction.needsReview') }}</template>
      <template v-else-if="isRejected">{{ t('tools.createInstruction.rejected') }}</template>
      <template v-else>{{ t('tools.createInstruction.failed') }}</template></template>
    </ToolCallHeader>
    <div v-show="toolHeaderExpanded" class="tool-call-details w-full min-w-0 mt-2">
      <div class="mb-2 flex flex-wrap items-center gap-2 text-chat-3 text-ink-muted">
      <template v-if="status === 'running'"><span v-if="category" class="ms-1.5 px-1.5 py-0.5 bg-gray-100 dark:bg-gray-800 text-gray-600 dark:text-gray-400 rounded text-chat-3 shrink-0">{{ category }}</span></template>
      <template v-else-if="isSuccess"><span v-if="category" class="ms-1.5 px-1.5 py-0.5 bg-gray-100 dark:bg-gray-800 text-gray-600 dark:text-gray-400 rounded text-chat-3 shrink-0">{{ category }}</span><span v-if="lineCount > 0" class="ms-1.5 text-chat-3 text-green-600 shrink-0">+{{ lineCount }}</span></template>
      <template v-else-if="isRejected"><span v-if="rejectedReason && !awaitsAnswer" class="ms-1.5 text-orange-600 text-chat-3">({{ rejectedReason }})</span></template>
      <template v-else></template></div>

    <!-- Expandable content -->
    <Transition name="slide">
      <div v-if="toolHeaderExpanded && (status !== 'running' || instructionText)" class="mt-2 space-y-2">
        <!-- Instruction card - similar to InstructionSuggestions -->
        <div class="hover:bg-gray-50 dark:hover:bg-gray-800 border border-gray-150 rounded-md p-3 transition-colors">
          <!-- Instruction text - click to edit -->
          <div
            v-if="instructionText"
            class="instruction-content text-chat-2 text-gray-800 dark:text-gray-200 leading-relaxed mb-2"
            :class="readonly ? '' : 'cursor-pointer'"
            @click="!readonly && currentGlobalStatus !== 'approved' ? handleEdit() : null"
          >
            <InstructionText :text="instructionText" :markdown="true" />
          </div>

          <!-- Metadata row -->
          <div class="flex flex-wrap items-center gap-2 text-chat-3 mb-2">
            <!-- Confidence -->
            <div v-if="confidence" class="flex items-center gap-1">
              <span class="text-gray-500 dark:text-gray-400">{{ t('tools.createInstruction.confidence') }}</span>
              <span
                class="font-medium"
                :class="confidence >= 0.9 ? 'text-green-600' : confidence >= 0.7 ? 'text-yellow-600' : 'text-red-600'"
              >
                {{ Math.round(confidence * 100) }}%
              </span>
            </div>

            <!-- Load mode -->
            <div v-if="loadMode" class="flex items-center gap-1">
              <span class="text-gray-500 dark:text-gray-400">{{ t('tools.createInstruction.load') }}</span>
              <span class="px-1.5 py-0.5 rounded text-chat-3 font-medium"
                :class="loadMode === 'always' ? 'bg-blue-100 dark:bg-blue-900/50 text-blue-700 dark:text-blue-300' : 'bg-gray-100 dark:bg-gray-800 text-gray-600 dark:text-gray-400'"
              >
                {{ getLoadModeLabel(loadMode) }}
              </span>
            </div>

            <!-- Tables scoped -->
            <div v-if="tableCount > 0" class="flex items-center gap-1">
              <Icon name="heroicons-table-cells" class="w-3 h-3 text-ink-muted" />
              <span class="text-gray-600 dark:text-gray-400">{{ tableCount === 1 ? t('tools.createInstruction.tableSingular', { n: tableCount }) : t('tools.createInstruction.tablePlural', { n: tableCount }) }}</span>
            </div>
          </div>

          <!-- Evidence (if available) -->
          <div v-if="evidence" dir="auto" class="text-chat-2 text-gray-500 dark:text-gray-400 italic mb-2">
            <span class="font-medium">{{ t('tools.createInstruction.evidence') }}</span> {{ evidence }}
          </div>

          <!-- Status + Accept/Reject actions -->
          <div v-if="!readonly && isSuccess && instructionId" class="flex items-center gap-1.5 pt-2 border-t border-gray-200 dark:border-gray-700">
            <template v-if="overrideState === 'accepted' && overridePending">
              <Icon name="heroicons:clock" class="w-3 h-3 text-ink-muted" />
              <span class="text-chat-3 font-medium text-gray-600 dark:text-gray-400">{{ t('tools.createInstruction.sentForApproval') }}</span>
            </template>
            <template v-else-if="resolution === 'accepted' || overrideState === 'accepted'">
              <Icon name="heroicons:check-circle" class="w-3 h-3 text-green-500" />
              <span class="text-chat-3 font-medium text-gray-600 dark:text-gray-400">{{ t('tools.createInstruction.accepted', 'Accepted') }}</span>
            </template>
            <template v-else-if="resolution === 'rejected'">
              <Icon name="heroicons:x-circle" class="w-3 h-3 text-ink-muted" />
              <span class="text-chat-3 text-ink-muted">{{ t('tools.createInstruction.rejectedLabel', 'Rejected') }}</span>
            </template>
            <template v-else-if="canResolve">
              <button
                class="inline-flex items-center gap-1 px-2 py-0.5 text-chat-2 font-medium text-green-700 dark:text-green-300 bg-green-50 dark:bg-green-950 border border-green-200 rounded hover:bg-green-100 dark:hover:bg-green-900/50 transition-colors disabled:opacity-50"
                :disabled="isAccepting || isRejecting"
                @click.stop="handleAccept"
              >
                <Spinner v-if="isAccepting" class="w-2.5 h-2.5 text-green-600" />
                <Icon v-else name="heroicons:check" class="w-2.5 h-2.5" />
                {{ t('tools.createInstruction.accept', 'Accept') }}
              </button>
              <button
                class="inline-flex items-center gap-1 px-2 py-0.5 text-chat-2 font-medium text-gray-600 dark:text-gray-400 bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-700 rounded hover:bg-gray-50 dark:hover:bg-gray-800 transition-colors disabled:opacity-50"
                :disabled="isAccepting || isRejecting"
                @click.stop="handleReject"
              >
                <Spinner v-if="isRejecting" class="w-2.5 h-2.5 text-ink-muted" />
                <Icon v-else name="heroicons:x-mark" class="w-2.5 h-2.5" />
                {{ t('tools.createInstruction.reject', 'Reject') }}
              </button>
            </template>
            <template v-else>
              <Icon name="heroicons:clock" class="w-3 h-3 text-ink-muted" />
              <span class="text-chat-3 font-medium text-gray-500 dark:text-gray-400">
                {{ t('tools.createInstruction.stagedInBuild', 'Staged in draft build') }}
              </span>
            </template>
            <!-- Resolved evals for this agent, pinned to the draft build -->
            <ResolvedEvalStrip v-if="buildId" :instruction-id="instructionId" :build-id="buildId" :agent-ids="reportAgentIds" :report-id="reportId" class="ms-auto" />
          </div>

          <!-- Rejected by the overfit check: a person may overrule it -->
          <div v-if="!readonly && proposal && !isSuccess" class="pt-2 border-t border-gray-200 dark:border-gray-700" data-testid="overfit-review">
            <div class="flex items-start gap-1.5 mb-2 text-chat-2 text-amber-700 dark:text-amber-400">
              <Icon name="heroicons:exclamation-triangle" class="w-3.5 h-3.5 mt-0.5 shrink-0" />
              <span dir="auto">{{ rejectedDetail || t('tools.createInstruction.overfitHint') }}</span>
            </div>
            <div v-if="overrideState === 'dismissed'" class="flex items-center gap-1.5">
              <Icon name="heroicons:x-circle" class="w-3 h-3 text-ink-muted" />
              <span class="text-chat-3 text-ink-muted">{{ t('tools.createInstruction.dismissed') }}</span>
            </div>
            <div v-else-if="awaitsAnswer" class="flex items-center gap-1.5">
              <button
                class="inline-flex items-center gap-1 px-2 py-0.5 text-chat-2 font-medium text-green-700 dark:text-green-300 bg-green-50 dark:bg-green-950 border border-green-200 rounded hover:bg-green-100 dark:hover:bg-green-900/50 transition-colors disabled:opacity-50"
                :disabled="!!answering"
                @click.stop="answerRejection('accept')"
              >
                <Spinner v-if="answering === 'accept'" class="w-2.5 h-2.5 text-green-600" />
                <Icon v-else name="heroicons:check" class="w-2.5 h-2.5" />
                {{ t('tools.createInstruction.acceptAnyway') }}
              </button>
              <button
                class="inline-flex items-center gap-1 px-2 py-0.5 text-chat-2 font-medium text-gray-600 dark:text-gray-400 bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-700 rounded hover:bg-gray-50 dark:hover:bg-gray-800 transition-colors disabled:opacity-50"
                :disabled="!!answering"
                @click.stop="answerRejection('dismiss')"
              >
                <Spinner v-if="answering === 'dismiss'" class="w-2.5 h-2.5 text-ink-muted" />
                <Icon v-else name="heroicons:x-mark" class="w-2.5 h-2.5" />
                {{ t('tools.createInstruction.dismiss') }}
              </button>
            </div>
          </div>

          <!-- Error message -->
          <div v-if="errorMessage" class="text-chat-2 text-red-500 dark:text-red-300 bg-red-50/50 dark:bg-red-950 rounded px-2 py-1 mt-2">
            {{ errorMessage }}
          </div>
        </div>
      </div>
    </Transition>

    <!-- Instruction Modal -->
    <InstructionModalComponent
      v-if="!readonly"
      v-model="showInstructionModal"
      :instruction="editingInstruction"
      :initial-type="'global'"
      @instruction-saved="handleInstructionSaved"
    />
  
    </div>
  </div>
</template>

<script setup lang="ts">
import ToolCallHeader from '~/components/tools/ToolCallHeader.vue'
import { ref as activityRef } from 'vue'
// Open by default: a new instruction is something to read and accept or
// reject, so its card and actions must not hide behind a click.
const toolHeaderExpanded = activityRef(true)

import { computed, ref, watch, onMounted, onBeforeUnmount } from 'vue'
import { useResponseI18n } from '~/composables/useResponseI18n'
import InstructionModalComponent from '~/components/InstructionModalComponent.vue'
import Spinner from '~/components/Spinner.vue'
import ResolvedEvalStrip from '~/components/instructions/ResolvedEvalStrip.vue'
import InstructionText from '~/components/instructions/InstructionText.vue'
import { dispatchInstructionResolved, INSTRUCTION_RESOLVED_EVENT } from '~/composables/useTrackedChanges'

const { t } = useResponseI18n()
// Render load_mode via the shared label map — the UI calls 'intelligent' mode "Smart".
const { getLoadModeLabel } = useInstructionHelpers()

interface ToolExecution {
  id: string
  tool_name: string
  tool_action?: string
  status: string
  result_summary?: string
  result_json?: any
  arguments_json?: any
  duration_ms?: number
}

interface Props {
  toolExecution: ToolExecution
  // Shared/public view: no click-to-edit, no accept/reject, no authed fetches.
  readonly?: boolean
  /** The conversation's agents. Only used to scope the eval strip when the
      created instruction is global (it then has no agents of its own). */
  dataSources?: any[]
  /** The conversation, so a run started from the eval strip reports its
      result back into this thread when it finishes. */
  reportId?: string | null
}

const props = defineProps<Props>()
const emit = defineEmits<{
  (e: 'instruction-updated'): void
}>()

const reportAgentIds = computed<string[]>(() =>
  (props.dataSources || []).map((d: any) => String(d?.id || '')).filter(Boolean)
)

const toast = useToast()
const showInstructionModal = ref(false)
const editingInstruction = ref<any>(null)
const localGlobalStatus = ref<string | null>(null)
const isAccepting = ref(false)
const isRejecting = ref(false)
const resolution = ref<'accepted' | 'rejected' | null>(null)
const isCheckingResolution = ref(false)
const fetchedInstruction = ref<any>(null)

async function handleAccept() {
  if (!canManageInstruction.value || !buildId.value || !instructionId.value || isAccepting.value) return
  isAccepting.value = true
  try {
    // Promote just this staged instruction as a build-of-one; the shared
    // training draft (which holds the other create_instruction suggestions from
    // the same completion) stays a draft so its siblings remain acceptable.
    // NOT /builds/{id}/publish — that prunes the siblings and finalizes the
    // whole build, so the next accept 400s ("Build is already published").
    const { error } = await useMyFetch(`/instructions/${instructionId.value}/accept-staged`, {
      method: 'POST',
      body: { build_id: buildId.value },
    })
    if (!error.value) {
      resolution.value = 'accepted'
      localGlobalStatus.value = 'approved'
      dispatchInstructionResolved({
        instructionId: instructionId.value,
        buildId: buildId.value,
        action: 'accept',
      })
      toast.add({ title: t('tools.createInstruction.acceptedToast', 'Change accepted'), color: 'green' })
      emit('instruction-updated')
    } else {
      toast.add({ title: t('tools.createInstruction.acceptFailed', 'Failed to accept'), color: 'red' })
    }
  } finally {
    isAccepting.value = false
  }
}

// "Accept anyway" / "Dismiss" on an instruction the overfit check rejected.
// Nothing is stored yet, so the server creates it from the tool's own proposal.
async function answerRejection(action: 'accept' | 'dismiss') {
  if (!awaitsAnswer.value || answering.value) return
  answering.value = action
  try {
    const { data, error } = await useMyFetch<any>(
      `/reports/${props.reportId}/tool_executions/${props.toolExecution.id}/rejected_instruction`,
      { method: 'POST', body: { action } },
    )
    if (error.value || !data.value) {
      const failed = action === 'accept' ? 'acceptFailed' : 'dismissFailed'
      toast.add({ title: t(`tools.createInstruction.${failed}`), color: 'red' })
      return
    }
    localAnswer.value = data.value
    if (action === 'accept') {
      toast.add({
        title: t(`tools.createInstruction.${data.value.pending_review ? 'sentForApproval' : 'acceptedToast'}`),
        color: 'green',
      })
      emit('instruction-updated')
    }
  } finally {
    answering.value = null
  }
}

async function handleReject() {
  if (!canManageInstruction.value || !buildId.value || !instructionId.value || isRejecting.value) return
  isRejecting.value = true
  try {
    // Rejecting a brand-new instruction discards it entirely (it was never in
    // main). Deleting the instruction — rather than only detaching it from the
    // shared draft — keeps the resolved-state derivation honest: a refresh sees
    // "instruction gone → rejected" instead of "no longer pending → accepted".
    const { error } = await useMyFetch(
      `/instructions/${instructionId.value}`,
      { method: 'DELETE' },
    )
    if (!error.value) {
      resolution.value = 'rejected'
      dispatchInstructionResolved({
        instructionId: instructionId.value,
        buildId: buildId.value,
        action: 'reject',
      })
      toast.add({ title: t('tools.createInstruction.rejectedToast', 'Change rejected'), color: 'gray' })
      emit('instruction-updated')
    } else {
      toast.add({ title: t('tools.createInstruction.rejectFailed', 'Failed to reject'), color: 'red' })
    }
  } finally {
    isRejecting.value = false
  }
}

function onExternalResolution(e: Event) {
  const detail = (e as CustomEvent).detail
  if (!detail || !instructionId.value) return
  if (detail.instructionId === instructionId.value && resolution.value === null) {
    refreshResolutionState()
  }
}
onMounted(() => {
  if (typeof window !== 'undefined') {
    window.addEventListener(INSTRUCTION_RESOLVED_EVENT, onExternalResolution)
  }
})
onBeforeUnmount(() => {
  if (typeof window !== 'undefined') {
    window.removeEventListener(INSTRUCTION_RESOLVED_EVENT, onExternalResolution)
  }
})

const status = computed<string>(() => props.toolExecution?.status || '')

// The person's answer to an overfit rejection: this card's own click first,
// then what the server stored.
const localAnswer = ref<{ state: string; instruction_id: string | null; pending_review: boolean } | null>(null)
const answering = ref<'accept' | 'dismiss' | null>(null)
const overrideState = computed<string | null>(() =>
  localAnswer.value?.state || props.toolExecution?.result_json?.override?.state || null
)
const overridePending = computed(() =>
  !!(localAnswer.value?.pending_review ?? props.toolExecution?.result_json?.override?.pending_review)
)
const proposal = computed<any>(() => props.toolExecution?.result_json?.proposal || null)
const rejectedDetail = computed<string>(() => props.toolExecution?.result_json?.rejected_detail || '')

// A folder's authority isn't known here, so the server has the last word on it.
const awaitsAnswer = computed(() =>
  !props.readonly && !!props.reportId && !!isRejected.value && !!proposal.value
  && overrideState.value !== 'accepted' && overrideState.value !== 'dismissed'
  && (!!proposal.value.folder_id || useCanManageInstruction(proposal.value))
)

const isSuccess = computed(() => {
  if (localAnswer.value?.state === 'accepted') return true
  const rj = props.toolExecution?.result_json || {}
  return status.value === 'success' && rj.success === true
})

const isRejected = computed(() => {
  if (localAnswer.value?.state === 'accepted') return false
  const rj = props.toolExecution?.result_json || {}
  return status.value === 'success' && rj.success === false && rj.rejected_reason
})

// The instruction text as STORED (result_json.text), falling back to the input
// for executions recorded before the tool returned it. Prefer the stored form:
// anything normalized or clamped on the way in would otherwise never surface,
// and a later edit_instruction has to anchor on what was stored, not on what
// was asked for.
const instructionText = computed(() => {
  const rj = props.toolExecution?.result_json || {}
  if (typeof rj.text === 'string' && rj.text) return rj.text
  const args = props.toolExecution?.arguments_json || {}
  return args.text || ''
})

const truncatedText = computed(() => {
  const text = instructionText.value
  if (!text) return t('tools.createInstruction.createdFallback')
  // Get first line and truncate if needed
  const firstLine = text.split('\n')[0].replace(/^#+\s*/, '').trim()
  if (firstLine.length > 60) {
    return firstLine.substring(0, 57) + '...'
  }
  return firstLine || t('tools.createInstruction.createdFallback')
})

const category = computed(() => {
  const args = props.toolExecution?.arguments_json || {}
  return args.category || ''
})

const confidence = computed(() => {
  const args = props.toolExecution?.arguments_json || {}
  return args.confidence
})

const loadMode = computed(() => {
  const args = props.toolExecution?.arguments_json || {}
  return args.load_mode || 'intelligent'
})

const evidence = computed(() => {
  const args = props.toolExecution?.arguments_json || {}
  return args.evidence || ''
})

const lineCount = computed(() => {
  const text = instructionText.value
  if (!text) return 0
  return text.split('\n').filter((l: string) => l.trim()).length
})

const tableCount = computed(() => {
  const args = props.toolExecution?.arguments_json || {}
  const tableNames = args.table_names || []
  return Array.isArray(tableNames) ? tableNames.length : 0
})

// Extract from result_json (output)
const instructionId = computed(() => {
  const rj = props.toolExecution?.result_json || {}
  return localAnswer.value?.instruction_id || rj.instruction_id || null
})

const buildId = computed<string | null>(() => {
  const rj = props.toolExecution?.result_json || {}
  return rj.build_id || null
})

const canManageInstruction = computed(() =>
  useCanManageInstruction(fetchedInstruction.value)
)

const canResolve = computed(() =>
  canManageInstruction.value && !!buildId.value
  && resolution.value === null && !isCheckingResolution.value
)

// Derive resolution from server on mount so refresh doesn't show stale Accept/Reject.
// If our build_id isn't in pending-builds for this instruction, it's resolved.
// Distinguish by whether the instruction still exists (reject = deleted).
async function refreshResolutionState() {
  if (props.readonly) return
  if (!instructionId.value || !buildId.value) return
  isCheckingResolution.value = true
  try {
    const { data: instData, error: instErr } = await useMyFetch(`/instructions/${instructionId.value}`)
    if (instErr.value || !instData.value) {
      resolution.value = 'rejected'
      return
    }
    fetchedInstruction.value = instData.value
    const { data: pendingData } = await useMyFetch(`/instructions/${instructionId.value}/pending-builds`)
    const builds = Array.isArray(pendingData.value) ? pendingData.value : []
    const stillPending = builds.some((b: any) => b.build_id === buildId.value)
    if (!stillPending) resolution.value = 'accepted'
  } finally {
    isCheckingResolution.value = false
  }
}

watch(instructionId, (id) => {
  if (id && resolution.value === null) refreshResolutionState()
}, { immediate: true })

const currentGlobalStatus = computed(() => {
  // Use local state if set, otherwise use result_json
  if (localGlobalStatus.value !== null) return localGlobalStatus.value
  const rj = props.toolExecution?.result_json || {}
  return rj.global_status || null
})

const rejectedReason = computed(() => {
  const rj = props.toolExecution?.result_json || {}
  return rj.rejected_reason || ''
})

const errorMessage = computed(() => {
  if (status.value === 'error') {
    const rj = props.toolExecution?.result_json || {}
    return rj.error || rj.message || t('tools.createInstruction.errorOccurred')
  }
  // With a proposal the card shows the critic's reason instead: this message
  // is written for the agent.
  if (isRejected.value && (!proposal.value || props.readonly)) {
    const rj = props.toolExecution?.result_json || {}
    return rj.message || ''
  }
  return ''
})

async function handleEdit() {
  if (!instructionId.value) return

  try {
    const { data, error } = await useMyFetch(`/instructions/${instructionId.value}`)
    if (!error.value && data.value) {
      editingInstruction.value = data.value
      fetchedInstruction.value = data.value
    } else {
      // Fallback to basic data from tool execution
      editingInstruction.value = {
        id: instructionId.value,
        text: instructionText.value,
        category: category.value || 'general',
        load_mode: loadMode.value
      }
    }
  } catch {
    editingInstruction.value = {
      id: instructionId.value,
      text: instructionText.value,
      category: category.value || 'general',
      load_mode: loadMode.value
    }
  }
  showInstructionModal.value = true
}

function handleInstructionSaved(data: any) {
  const updated = data?.data || data
  if (updated?.global_status) {
    localGlobalStatus.value = updated.global_status
  }
  showInstructionModal.value = false
  toast.add({ title: t('tools.createInstruction.toastSuccess'), description: t('tools.createInstruction.toastSaved'), color: 'green' })
  emit('instruction-updated')
}
</script>

<style scoped>
.fade-enter-active, .fade-leave-active {
  transition: opacity 0.2s ease;
}
.fade-enter-from, .fade-leave-to {
  opacity: 0;
}

.slide-enter-active, .slide-leave-active {
  transition: all 0.15s ease;
  overflow: hidden;
}
.slide-enter-from, .slide-leave-to {
  opacity: 0;
  max-height: 0;
}
.slide-enter-to, .slide-leave-from {
  opacity: 1;
  max-height: 500px;
}

/* The instruction body follows the chat text size, one step below the answer
   (text-chat-2). instruction-prose.css styles the rest and keeps 13px for the
   Knowledge pages and the editor, so the size is set here, for the chat. */
.instruction-content :deep(.instruction-prose) {
  font-size: var(--bow-chat-font-size-2);
  line-height: 1.6;
}
.instruction-content :deep(.instruction-prose pre code) {
  font-size: 0.9em;
}
</style>
