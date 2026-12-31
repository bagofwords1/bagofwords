<template>
  <div v-if="isActive" class="mt-3">
    <!-- Status header -->
    <div
      class="flex items-center text-xs text-gray-500 dark:text-gray-400 cursor-pointer hover:text-gray-700 dark:hover:text-gray-300"
      @click="toggleExpanded"
    >
      <span v-if="isLoading" class="flex items-center flex-wrap gap-1">
        <Spinner class="w-3 h-3 me-1 text-ink-muted shrink-0" />
        <span class="knowledge-shimmer">Reviewing Knowledge</span>
        <template v-if="currentActivity">
          <span class="text-gray-300 dark:text-gray-600">·</span>
          <Transition name="knowledge-fade" mode="out-in">
            <span :key="currentActivity" class="knowledge-shimmer">{{ currentActivity }}</span>
          </Transition>
        </template>
      </span>
      <span v-else class="text-gray-600 dark:text-gray-400 flex items-center flex-wrap gap-1">
        <Icon
          :name="isExpanded ? 'heroicons-chevron-down' : 'heroicons-chevron-right'"
          class="w-3 h-3 me-1 text-ink-muted rtl-flip"
        />
        <span>Knowledge</span>
        <span class="text-gray-300 dark:text-gray-600">·</span>
        <span>{{ changes.length }} {{ changes.length === 1 ? 'change' : 'changes' }}</span>
        <span v-if="stepCount > 0" class="text-ink-muted">in {{ stepCount }} {{ stepCount === 1 ? 'step' : 'steps' }}</span>
        <span v-if="totalAdded > 0" class="text-2xs font-mono text-green-600">+{{ totalAdded }}</span>
        <span v-if="totalRemoved > 0" class="text-2xs font-mono text-red-500">−{{ totalRemoved }}</span>
        <span v-if="isBuildPublished" class="text-2xs text-green-600 flex items-center">
          <Icon name="heroicons:check-circle-solid" class="w-3 h-3 me-0.5" />Published
        </span>
      </span>
    </div>

    <!-- Expanded body -->
    <Transition name="slide">
      <div v-if="isExpanded && !isLoading" class="mt-2 ms-5 space-y-1.5">
        <div v-if="steps.length > 0" class="space-y-0.5 mb-2">
          <div
            v-for="s in steps"
            :key="s.id"
            class="flex items-center gap-1 text-2xs text-gray-500 dark:text-gray-400"
          >
            <span class="w-1 h-1 rounded-full bg-gray-300 dark:bg-gray-600 shrink-0 mx-1"></span>
            <span class="truncate">{{ s.label }}</span>
          </div>
        </div>

        <div v-if="changes.length === 0" class="text-2xs text-ink-muted italic">
          No changes captured from this session.
        </div>

        <!-- The second dim state means "not selected for publish". Nothing is
             publishable from a transcript, so readonly changes never dim. -->
        <div
          v-for="ch in changes"
          :key="ch.id"
          :class="[
            '-mx-1.5 rounded border border-gray-150 dark:border-gray-800 bg-gray-50 dark:bg-gray-900',
            resolutionFor(ch) === 'rejected' ? 'opacity-50' : '',
            !readonly && !isBuildPublished && !resolutionFor(ch) && !selectedIds.has(ch.id) ? 'opacity-50' : ''
          ]"
        >
          <div
            class="flex items-start gap-2 py-1.5 px-2 cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-800/70 rounded"
            @click="toggleChangeExpanded(ch.id)"
          >
            <UCheckbox
              v-if="!isBuildPublished && !resolutionFor(ch) && canManageChange(ch)"
              :model-value="selectedIds.has(ch.id)"
              color="blue"
              @update:model-value="toggleSelection(ch.id, $event)"
              @click.stop
              class="mt-0.5"
            />
            <Icon
              :name="expandedChangeIds.has(ch.id) ? 'heroicons-chevron-down' : 'heroicons-chevron-right'"
              class="w-3 h-3 mt-1 text-ink-muted shrink-0 rtl-flip"
            />
            <div class="flex-1 min-w-0">
              <div class="flex items-center gap-1.5">
                <span
                  :class="[
                    'text-2xs font-mono font-semibold uppercase tracking-wide',
                    ch.type === 'create' ? 'text-green-600' : 'text-blue-600'
                  ]"
                >
                  {{ ch.type === 'create' ? 'new' : 'edit' }}
                </span>
                <span v-text-dir class="text-xs text-gray-700 dark:text-gray-300 truncate hover:text-gray-900 dark:hover:text-white">
                  {{ ch.title }}
                </span>
                <span v-if="ch.added > 0" class="text-2xs font-mono text-green-600 shrink-0">+{{ ch.added }}</span>
                <span v-if="ch.removed > 0" class="text-2xs font-mono text-red-500 shrink-0">−{{ ch.removed }}</span>
                <span v-if="resolutionFor(ch) === 'accepted'" class="inline-flex items-center gap-0.5 text-2xs text-green-600 shrink-0">
                  <Icon name="heroicons:check-circle" class="w-3 h-3" />Accepted
                </span>
                <span v-else-if="resolutionFor(ch) === 'rejected'" class="inline-flex items-center gap-0.5 text-2xs text-ink-muted shrink-0">
                  <Icon name="heroicons:x-circle" class="w-3 h-3" />Rejected
                </span>
              </div>
              <div v-text-dir v-if="!expandedChangeIds.has(ch.id)" class="text-2xs text-ink-muted line-clamp-1 mt-0.5">
                {{ ch.preview }}
              </div>
            </div>
          </div>

          <Transition name="slide">
            <div v-if="expandedChangeIds.has(ch.id)" class="px-2 pb-2">
              <div class="border border-gray-150 dark:border-gray-800 rounded-md overflow-hidden bg-white dark:bg-gray-900">
                <div class="px-3 py-1.5 bg-gray-50 dark:bg-gray-900 border-b border-gray-150 dark:border-gray-800 flex items-center justify-between">
                  <span class="text-2xs text-gray-600 dark:text-gray-400 font-medium">
                    {{ ch.type === 'create' ? 'New instruction' : 'Text changes' }}
                  </span>
                  <!-- Hidden once rejected: rejecting a create DELETES the
                       instruction (see CreateInstructionTool.handleReject), so
                       Open would fetch a 404 and land on an empty form. -->
                  <button
                    v-if="!readonly && ch.instructionId && resolutionFor(ch) !== 'rejected'"
                    class="text-2xs text-gray-500 dark:text-gray-400 hover:text-gray-800 dark:hover:text-gray-200 flex items-center gap-1"
                    @click.stop="handleEdit(ch)"
                  >
                    <Icon name="heroicons-pencil-square" class="w-3 h-3" />
                    Open
                  </button>
                </div>
                <!-- Pending EDIT: inline per-hunk accept/reject, collapsed to changed regions.
                     Creates are excluded: a brand-new instruction has no main text to diff
                     against, so review-hunks yields zero hunks ("No pending changes"). They
                     fall through to the static full-insertion diff below, which shows the
                     whole new instruction body. -->
                <div
                  v-if="ch.type === 'edit' && ch.instructionId && canManageChange(ch) && resolutionFor(ch) === null"
                  class="px-3 py-2 bg-white dark:bg-gray-900"
                >
                  <InstructionTrackedChanges
                    :instruction-id="ch.instructionId"
                    :can-approve="canManageChange(ch)"
                    compact
                    collapse-context
                    @changed="refreshChangeResolution(ch)"
                    @empty="refreshChangeResolution(ch)"
                  />
                </div>
                <!-- Create, or resolved / read-only: static diff (full insertion for a create) -->
                <div
                  v-else
                  class="px-3 py-2 bg-white dark:bg-gray-900"
                  :class="readonly || resolutionFor(ch) === 'rejected' ? '' : 'cursor-pointer hover:bg-gray-50 dark:hover:bg-gray-800/50'"
                  @click="!readonly ? handleEdit(ch) : null"
                >
                  <TrackedChangesView :diff-ops="diffOpsForChange(ch)" />
                </div>
              </div>
            </div>
          </Transition>
        </div>

        <!-- Publish button -->
        <div v-if="!readonly && hasUnresolvedChanges && !isBuildPublished && selectedIds.size > 0" class="pt-1">
          <button
            class="flex items-center px-2 py-1 text-2xs font-medium text-gray-700 dark:text-gray-300 bg-gray-50 dark:bg-gray-900 hover:bg-gray-100 dark:hover:bg-gray-800/70 rounded transition-colors disabled:opacity-50"
            :disabled="isPublishingBuild || selectedIds.size === 0"
            @click="handlePublishBuild"
          >
            <Spinner v-if="isPublishingBuild" class="w-3 h-3 text-green-600 me-1" />
            <Icon v-else name="heroicons:check" class="w-3 h-3 text-green-600 me-1" />
            <span>{{ publishButtonText }}</span>
          </button>
        </div>
      </div>
    </Transition>

    <!-- Instruction Modal -->
    <InstructionModalComponent
      v-if="!readonly"
      v-model="showInstructionModal"
      :instruction="editingInstruction"
      :initial-type="'global'"
      :is-suggestion="true"
      :target-build-id="buildId"
      @instruction-saved="handleInstructionSaved"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch, onMounted, onBeforeUnmount } from 'vue'
import DiffMatchPatch from 'diff-match-patch'
import InstructionModalComponent from '~/components/InstructionModalComponent.vue'
import Spinner from '~/components/Spinner.vue'
import TrackedChangesView from '~/components/instructions/TrackedChangesView.vue'
import InstructionTrackedChanges from '~/components/instructions/InstructionTrackedChanges.vue'
import {
  dispatchInstructionResolved,
  INSTRUCTION_RESOLVED_EVENT,
  type DiffOp,
  type DiffOpType,
} from '~/composables/useTrackedChanges'

interface ToolExecution {
  id: string
  tool_name: string
  status: string
  arguments_json?: any
  result_json?: any
}

interface HarnessBlock {
  id: string
  phase?: string | null
  status: string
  tool_execution?: ToolExecution
}

interface KnowledgeHarnessBuild {
  id: string
  build_number?: number
  status: 'draft' | 'pending_approval' | 'approved' | 'rejected'
  is_main: boolean
}

interface Props {
  blocks: HarnessBlock[]
  harnessRunning?: boolean
  knowledgeHarnessBuild?: KnowledgeHarnessBuild | null
  /** Transcript-only rendering (the public share page). The card is a record
      of what the harness did, which it derives entirely from the blocks'
      arguments_json/result_json — steps, changes, titles and diffs all survive.
      What goes is everything that acts on the workspace or asks it a question:
      the per-instruction permission fetch, the resolution probe, the review
      checkboxes, Open, and Publish. Their endpoints are authenticated, and a
      reader of a shared link has no build to publish. */
  readonly?: boolean
}

const props = defineProps<Props>()
const emit = defineEmits<{
  (e: 'open-instruction', id: string): void
  (e: 'published'): void
}>()

// null until the reader clicks the header; from then on their choice wins.
const userExpanded = ref<boolean | null>(null)
const showInstructionModal = ref(false)
const editingInstruction = ref<any>(null)
const isPublishingBuild = ref(false)
const selectedIds = ref<Set<string>>(new Set())

const toast = useToast()
const instructionDetails = ref<Record<string, any | null>>({})

const stepCount = computed(() => props.blocks.filter(b => !!b.tool_execution).length)

const isHarnessRunning = computed(() => !!props.harnessRunning)

const TOOL_LABELS: Record<string, string> = {
  search_instructions: 'Searching instructions',
  describe_tables: 'Reading tables',
  inspect_data: 'Inspecting data',
  create_instruction: 'Creating instruction',
  edit_instruction: 'Editing instruction',
}

interface Step {
  id: string
  label: string
}

const steps = computed<Step[]>(() => {
  const out: Step[] = []
  for (const b of props.blocks || []) {
    const te = b.tool_execution
    if (!te?.tool_name) continue
    const args = te.arguments_json || {}
    const rj = te.result_json || {}
    let label = ''
    switch (te.tool_name) {
      case 'search_instructions': {
        const q = args.search || args.query || ''
        label = q ? `Searched "${q}"` : 'Searched instructions'
        break
      }
      case 'describe_tables': {
        const q = args.query
        const names = Array.isArray(q) ? q.join(', ') : (q || '')
        label = names ? `Read ${names}` : 'Read tables'
        break
      }
      case 'inspect_data':
        label = 'Inspected data'
        break
      case 'create_instruction': {
        const title = rj.title || args.title || String(args.text || '').split('\n')[0].replace(/^#+\s*/, '').trim()
        label = `Created ${title || 'instruction'}`
        break
      }
      case 'edit_instruction': {
        const title = rj.title || args.title || String(rj.new_text || args.text || '').split('\n')[0].replace(/^#+\s*/, '').trim()
        label = `Edited ${title || 'instruction'}`
        break
      }
      default:
        label = te.tool_name
    }
    out.push({ id: b.id, label })
  }
  return out
})

const currentActivity = computed<string>(() => {
  const blocks = props.blocks || []
  // Prefer a currently-running tool
  for (let i = blocks.length - 1; i >= 0; i--) {
    const te = blocks[i]?.tool_execution
    if (te && (te.status === 'running' || te.status === 'in_progress')) {
      return TOOL_LABELS[te.tool_name] || te.tool_name
    }
  }
  // Otherwise the most recent tool in the stream
  for (let i = blocks.length - 1; i >= 0; i--) {
    const te = blocks[i]?.tool_execution
    if (te?.tool_name) return TOOL_LABELS[te.tool_name] || te.tool_name
  }
  return ''
})

interface Change {
  id: string
  type: 'create' | 'edit'
  title: string
  preview: string
  added: number
  removed: number
  instructionId: string | null
  text: string
  previousText: string
  nextText: string
  buildId: string | null
}

const changes = computed<Change[]>(() => {
  const out: Change[] = []
  for (const b of props.blocks) {
    const te = b.tool_execution
    if (!te) continue
    const rj = te.result_json || {}
    const args = te.arguments_json || {}
    if (te.tool_name === 'create_instruction' && rj.success === true) {
      const text = String(args.text || '')
      const firstLine = text.split('\n')[0].replace(/^#+\s*/, '').trim()
      const resolvedTitle = String(rj.title || args.title || firstLine || 'New instruction').trim()
      out.push({
        id: b.id,
        type: 'create',
        title: resolvedTitle.length > 80 ? resolvedTitle.slice(0, 77) + '…' : resolvedTitle,
        preview: text,
        added: text.length,
        removed: 0,
        instructionId: rj.instruction_id || null,
        text,
        previousText: '',
        nextText: text,
        buildId: rj.build_id || null,
      })
    } else if (te.tool_name === 'edit_instruction' && rj.success === true) {
      const prev = String(rj.previous_text || '')
      const next = String(rj.new_text ?? args.text ?? '')
      const added = Math.max(next.length - prev.length, 0)
      const removed = Math.max(prev.length - next.length, 0)
      const firstLine = next.split('\n')[0].replace(/^#+\s*/, '').trim()
      const resolvedTitle = String(rj.title || args.title || firstLine || 'Edit instruction').trim()
      out.push({
        id: b.id,
        type: 'edit',
        title: resolvedTitle.length > 80 ? resolvedTitle.slice(0, 77) + '…' : resolvedTitle,
        preview: next || prev,
        added,
        removed,
        instructionId: rj.instruction_id || null,
        text: next,
        previousText: prev,
        nextText: next,
        buildId: rj.build_id || null,
      })
    }
  }
  return out
})

const isLoading = computed(() => {
  if (props.blocks.some(b =>
    b.status === 'in_progress' ||
    b.tool_execution?.status === 'running' ||
    b.tool_execution?.status === 'in_progress'
  )) return true
  // Parent completion is still streaming and harness hasn't produced a change yet:
  // treat as loading so we don't flash "0 changes · No changes captured" mid-stream.
  if (isHarnessRunning.value && changes.value.length === 0) return true
  return false
})

const totalAdded = computed(() => changes.value.reduce((s, c) => s + c.added, 0))
const totalRemoved = computed(() => changes.value.reduce((s, c) => s + c.removed, 0))

const isActive = computed(() => isHarnessRunning.value || props.blocks.length > 0)

// Derive build_id from the first change (all harness instructions share one draft build)
const buildId = computed(() => {
  for (const c of changes.value) {
    if (c.buildId) return c.buildId
  }
  return null
})

const isBuildPublished = computed(() => {
  const b = props.knowledgeHarnessBuild
  if (!b) return false
  return b.is_main === true || b.status === 'approved'
})

// Per-instruction resolution, keyed by instructionId. Lets the card reflect a
// *partial* publish (e.g. accepting a single change from the promptbox pill),
// which never flips the build-level status to approved/main.
const resolutionByInstr = ref<Record<string, 'accepted' | 'rejected'>>({})

function resolutionFor(ch: Change): 'accepted' | 'rejected' | null {
  if (!ch.instructionId) return null
  return resolutionByInstr.value[ch.instructionId] || null
}

function canManageChange(ch: Change): boolean {
  if (props.readonly) return false
  if (!ch.instructionId) return false
  return useCanManageInstruction(instructionDetails.value[ch.instructionId])
}

async function loadInstructionDetail(instructionId: string) {
  if (Object.prototype.hasOwnProperty.call(instructionDetails.value, instructionId)) return
  const { data, error } = await useMyFetch(`/instructions/${instructionId}`)
  instructionDetails.value = {
    ...instructionDetails.value,
    [instructionId]: !error.value && data.value ? data.value : null,
  }
}

watch(changes, (items) => {
  if (props.readonly) return
  for (const ch of items) {
    if (ch.instructionId) loadInstructionDetail(ch.instructionId)
  }
}, { immediate: true })

const hasUnresolvedChanges = computed(() =>
  changes.value.some(c => !resolutionFor(c))
)

function setResolution(instructionId: string, value: 'accepted' | 'rejected') {
  resolutionByInstr.value = { ...resolutionByInstr.value, [instructionId]: value }
  // A resolved change is no longer publishable from this card.
  const ch = changes.value.find(c => c.instructionId === instructionId)
  if (ch && selectedIds.value.has(ch.id)) toggleSelection(ch.id, false)
}

// Determine accepted vs rejected for a change whose build is no longer pending.
// Mirrors the tool-card logic: a create that still exists = accepted (deleted =
// rejected); an edit = accepted only if the live text matches what we proposed.
async function refreshChangeResolution(ch: Change) {
  if (props.readonly) return
  const id = ch.instructionId
  if (!id || !ch.buildId) return
  const { data: pendingData } = await useMyFetch(`/instructions/${id}/pending-builds`)
  const builds = Array.isArray(pendingData.value) ? pendingData.value : []
  if (builds.some((b: any) => b.build_id === ch.buildId)) return // still pending
  const { data: instData, error } = await useMyFetch(`/instructions/${id}`)
  if (error.value || !instData.value) {
    setResolution(id, 'rejected')
    return
  }
  instructionDetails.value = { ...instructionDetails.value, [id]: instData.value }
  if (ch.type === 'create') {
    setResolution(id, 'accepted')
    return
  }
  const liveText = ((instData.value as any).text || '').trim()
  const proposed = (ch.nextText || '').trim()
  setResolution(id, proposed && liveText === proposed ? 'accepted' : 'rejected')
}

// Derive initial state once per instruction so a refresh (or arriving mid-way)
// doesn't show already-accepted changes as still-pending.
const derivedInstrIds = new Set<string>()
function deriveInitialResolutions() {
  for (const ch of changes.value) {
    if (!ch.instructionId || !ch.buildId) continue
    if (derivedInstrIds.has(ch.instructionId)) continue
    derivedInstrIds.add(ch.instructionId)
    refreshChangeResolution(ch)
  }
}

watch(changes, () => {
  if (!isLoading.value) deriveInitialResolutions()
}, { immediate: true })

// React when a resolution happens elsewhere (promptbox pill, modal, tool card).
function onExternalResolution(e: Event) {
  const detail = (e as CustomEvent).detail
  if (!detail?.instructionId) return
  const ch = changes.value.find(c => c.instructionId === detail.instructionId)
  if (ch) refreshChangeResolution(ch)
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

const publishButtonText = computed(() => {
  const n = selectedIds.value.size
  if (n === 0) return 'Publish Changes'
  if (n === 1) return 'Publish 1 Change'
  return `Publish ${n} Changes`
})

// Open by default only when there is something to review: a run that changed
// nothing stays a one-line summary.
const isExpanded = computed(() => userExpanded.value ?? changes.value.length > 0)

const toggleExpanded = () => {
  if (!isLoading.value) userExpanded.value = !isExpanded.value
}

const toggleSelection = (id: string, checked: boolean) => {
  const next = new Set(selectedIds.value)
  if (checked) next.add(id)
  else next.delete(id)
  selectedIds.value = next
}

const expandedChangeIds = ref<Set<string>>(new Set())

const toggleChangeExpanded = (id: string) => {
  const next = new Set(expandedChangeIds.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  expandedChangeIds.value = next
}

function diffOpsForChange(ch: Change): DiffOp[] {
  const base = ch.previousText || ''
  const next = ch.nextText || ''
  if (base === next) return [{ type: 0 as DiffOpType, text: base }]
  const dmp = new DiffMatchPatch()
  const ops = dmp.diff_main(base, next)
  dmp.diff_cleanupSemantic(ops)
  return ops.map(([type, text]) => ({ type: type as DiffOpType, text }))
}

// Select each manageable unresolved change once its instruction scope has
// loaded. Keeping a separate auto-selected set means a manual uncheck stays
// unchecked when another detail response arrives.
const autoSelectedIds = new Set<string>()
watch([changes, instructionDetails], ([newCh]) => {
  const next = new Set(selectedIds.value)
  for (const c of newCh) {
    if (canManageChange(c) && !resolutionFor(c) && !autoSelectedIds.has(c.id)) {
      next.add(c.id)
      autoSelectedIds.add(c.id)
    }
  }
  for (const id of selectedIds.value) {
    const ch = newCh.find(c => c.id === id)
    if (!ch || !canManageChange(ch) || resolutionFor(ch)) next.delete(id)
  }
  selectedIds.value = next
}, { immediate: true })

const handleEdit = (ch: Change) => {
  if (props.readonly || !ch.instructionId) return
  // A rejected create no longer exists to open — the reject deleted it.
  if (resolutionFor(ch) === 'rejected') return
  emit('open-instruction', ch.instructionId)
}

const handlePublishBuild = async () => {
  const targetBuildId = buildId.value
  const selectedInstructionIds = changes.value
    .filter(c => selectedIds.value.has(c.id) && c.instructionId)
    .map(c => c.instructionId as string)

  if (!targetBuildId) {
    // Harness contract says all changes in a session share one draft build;
    // missing means the tool result never carried build_id — a real bug.
    console.error('Publish aborted: no build_id found on any harness change.')
    toast.add({ title: 'Error', description: 'Cannot publish: draft build id missing', color: 'red' })
    return
  }

  // Sanity check: every change in this harness session should share the same build.
  const distinctBuildIds = new Set(changes.value.map(c => c.buildId).filter(Boolean))
  if (distinctBuildIds.size > 1) {
    console.error('Publish aborted: harness changes span multiple builds', Array.from(distinctBuildIds))
    toast.add({ title: 'Error', description: 'Inconsistent build ids in changes', color: 'red' })
    return
  }

  if (selectedInstructionIds.length === 0) return

  isPublishingBuild.value = true
  try {
    const response = await useMyFetch(`/builds/${targetBuildId}/publish`, {
      method: 'POST',
      body: { instruction_ids: selectedInstructionIds },
    })
    if (response.status.value === 'success') {
      // Reflect locally and notify other open views (pill, tool cards, modal)
      // so they update without waiting for a full reload.
      for (const id of selectedInstructionIds) {
        setResolution(id, 'accepted')
        dispatchInstructionResolved({ instructionId: id, buildId: targetBuildId, action: 'accept' })
      }
      toast.add({ title: 'Success', description: 'Changes published', color: 'green' })
      emit('published')
    } else {
      throw new Error('Failed to publish build')
    }
  } catch (e) {
    console.error('Error publishing knowledge changes:', e)
    toast.add({ title: 'Error', description: 'Failed to publish changes', color: 'red' })
  } finally {
    isPublishingBuild.value = false
  }
}

const handleInstructionSaved = () => {
  showInstructionModal.value = false
  toast.add({ title: 'Success', description: 'Instruction saved', color: 'green' })
}
</script>

<style scoped>
.knowledge-shimmer {
  background: linear-gradient(90deg, #888 0%, #999 25%, #ccc 50%, #999 75%, #888 100%);
  background-size: 200% 100%;
  -webkit-background-clip: text;
  background-clip: text;
  color: transparent;
  animation: knowledge-shimmer-anim 2s linear infinite;
}
@keyframes knowledge-shimmer-anim {
  0% { background-position: -100% 0; }
  100% { background-position: 100% 0; }
}
.knowledge-fade-enter-active,
.knowledge-fade-leave-active {
  transition: opacity 0.25s ease;
}
.knowledge-fade-enter-from,
.knowledge-fade-leave-to {
  opacity: 0;
}

.tool-shimmer {
  animation: shimmer 1.6s linear infinite;
  background: linear-gradient(90deg, rgba(0,0,0,0) 0%, rgba(160,160,160,0.15) 50%, rgba(0,0,0,0) 100%);
  background-size: 300% 100%;
  background-clip: text;
}
@keyframes shimmer {
  0% { background-position: 0% 0; }
  100% { background-position: 100% 0; }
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
</style>
