<template>
  <div class="min-w-0">
    <!-- Header line -->
    <ToolCallHeader :tool-execution="toolExecution" icon="heroicons-clipboard-document-check" :running="status === 'running' || isInProgress" :expanded="toolHeaderExpanded" @toggle="toolHeaderExpanded = !toolHeaderExpanded">
      <template #label>
      <template v-if="status === 'running' || isInProgress">{{ t('tools.runEval.running') }}{{ totalLabel }}</template>
      <template v-else-if="notStarted">{{ t('tools.runEval.notStarted') }}</template>
      <template v-else-if="status === 'stopped' || progress.status === 'stopped'">{{ t('tools.runEval.stopped') }}</template>
      <template v-else>{{ t('tools.runEval.finished') }}</template></template>
      <template #actions><button
        v-if="canStop"
        class="ms-auto inline-flex items-center gap-0.5 text-chat-2 text-red-600 hover:text-red-800"
        @click.stop="stopRun"
        :disabled="isStopping"
        :title="t('tools.runEval.stopTitle')"
      ><Icon name="heroicons-stop" class="w-3 h-3" /><span>{{ isStopping ? t('tools.runEval.stopping') : t('tools.runEval.stop') }}</span></button></template>
    </ToolCallHeader>
    <div v-show="toolHeaderExpanded" class="tool-call-details w-full min-w-0 mt-2">
      <div v-if="notStarted && toolExecution.result_json?.message" class="mb-2 ms-2 text-chat-2 text-ink-muted" dir="auto">{{ toolExecution.result_json.message }}</div>
      <div class="mb-2 flex flex-wrap items-center gap-2 text-chat-3 text-ink-muted"><span v-if="progress.total > 0" class="ms-2 text-chat-3 text-gray-500 dark:text-gray-400"><span dir="ltr">{{ progress.finished }} / {{ progress.total }}</span><span v-if="progress.passed > 0" class="ms-1 text-green-700">· {{ t('tools.runEval.pass', { count: progress.passed }) }}</span><span
          v-if="progress.failed > 0" class="ms-1 text-red-700">· {{ t('tools.runEval.fail', { count: progress.failed }) }}</span><span
          v-if="progress.errors" class="ms-1 text-amber-700 dark:text-amber-400">· {{ t('tools.runEval.error', { count: progress.errors }) }}</span><span
          v-if="progress.unchecked" class="ms-1" data-testid="run-eval-unchecked">· {{ t('evals.run.noChecksCount', { n: progress.unchecked }) }}</span><span
          v-if="progress.stopped" class="ms-1">· {{ t('tools.runEval.stoppedCount', { count: progress.stopped }) }}</span></span></div>

    <!-- Progress bar — only while running; once finished the counts + per-case
         rows carry the result, and a solid full-width bar reads as a heavy
         divider. Kept thin and capped in width so it stays subtle. -->
    <div v-if="progress.total > 0 && isInProgress && toolHeaderExpanded" class="mb-2">
      <div class="h-0.5 w-40 max-w-full bg-gray-100 dark:bg-gray-800 rounded overflow-hidden">
        <div
          class="h-full bg-green-400 transition-all duration-300"
          :style="{ width: `${pctFinished}%` }"
        />
      </div>
    </div>

    <!-- Per-case rows (collapsed by default) -->
    <ul v-if="progress.cases.length && toolHeaderExpanded" class="text-chat-2 text-gray-600 dark:text-gray-400 ms-1 space-y-1 leading-snug">
      <li v-for="c in progress.cases" :key="c.case_id" class="flex items-center py-0.5 px-1 rounded">
        <!-- Static glyph in a transcript: a spinner would imply live work. -->
        <Spinner
          v-if="c.status === 'in_progress' && !readonly"
          class="w-3 h-3 me-1 flex-shrink-0 text-blue-400"
        />
        <Icon
          v-else
          :name="caseIcon(c.status)"
          class="w-3 h-3 me-1 flex-shrink-0"
          :class="caseIconColor(c.status)"
        />
        <span class="truncate" :title="c.case_name || c.case_id">{{ c.case_name || c.case_id }}</span>
        <span class="ms-2 text-chat-3 flex-shrink-0" :class="caseStatusColor(c.status)">{{ c.status === 'no_checks' ? t('evals.run.noChecks') : c.status }}</span>
        <span v-if="c.failure_reason" class="ms-2 text-chat-2 text-ink-muted truncate" :title="c.failure_reason">
          — {{ c.failure_reason }}
        </span>
      </li>
    </ul>

    <!-- Cases left out because they cannot start, each with its reason. -->
    <ul v-if="skipped.length" class="text-chat-2 text-ink-muted ms-1 mt-1 space-y-1 leading-snug" data-testid="run-eval-skipped">
      <li v-for="c in skipped" :key="c.case_id" class="flex items-center px-1" dir="auto">
        <Icon name="heroicons-minus-circle" class="w-3 h-3 me-1 flex-shrink-0" />
        <span class="truncate" :title="c.reason">{{ c.name }} — {{ c.reason }}</span>
      </li>
    </ul>

    <!-- Run-id link (part of the expandable detail). The run page is
         authenticated; a shared link's reader cannot open it. -->
    <div v-if="!readonly && progress.run_id && toolHeaderExpanded" class="mt-1 text-chat-2 text-ink-muted ms-1">
      <NuxtLink :to="`/evals/runs/${progress.run_id}`" class="hover:text-blue-600 inline-flex items-center gap-0.5">
        <Icon name="heroicons:arrow-top-right-on-square" class="w-3 h-3" />
        {{ t('tools.runEval.openRun') }}
      </NuxtLink>
    </div>
  
    </div>
  </div>
</template>

<script setup lang="ts">
import ToolCallHeader from '~/components/tools/ToolCallHeader.vue'
import { ref as activityRef } from 'vue'
const toolHeaderExpanded = activityRef(false)

import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useResponseI18n } from '~/composables/useResponseI18n'
import { countEvalResults, evalOutcome } from '~/utils/evalResults'

const { t } = useResponseI18n()

interface ToolExecution {
  id: string
  tool_name: string
  status: string
  result_json?: any
  arguments_json?: any
  // Live, mutated by handleEvalProgress in the parent on tool.progress events.
  eval_progress?: EvalProgress | null
}

interface EvalCaseRow {
  case_id: string
  case_name?: string
  status: string
  failure_reason?: string | null
}

interface EvalProgress {
  run_id: string | null
  total: number
  finished: number
  passed: number
  failed: number
  errors?: number
  stopped?: number
  unchecked?: number
  status: string
  cases: EvalCaseRow[]
}

const props = withDefaults(
  defineProps<{
    toolExecution: ToolExecution
    systemCompletionId?: string | null
    /** Transcript-only rendering (the public share page). The final summary and
        per-case rows come from result_json and survive; what goes is everything
        live — the detached-run polling, the stop button, and the link to the
        authenticated run page. Critically it also settles `isInProgress`, which
        defaults to TRUE when result_json carries no status: a finished run
        would otherwise render "Running eval…" forever on a shared link. */
    readonly?: boolean
  }>(),
  { systemCompletionId: null, readonly: false },
)

const status = computed(() => props.toolExecution?.status || '')
const skipped = computed<any[]>(() => props.toolExecution?.result_json?.skipped || [])
const isStopping = ref(false)

// Collapsed by default: the header carries the live status + counts, and the
// progress bar + per-case rows expand on click. Only offer the toggle when
// there are cases to reveal.

// Snapshot fetched from the run API for detached (background) runs — the
// tool call already ended, so ``tool.progress`` events will never arrive
// and the run's live state only exists server-side.
const polled = ref<EvalProgress | null>(null)

// Reactive view over the live progress object the parent maintains. When
// the tool finishes we fall back to the polled run snapshot (background
// runs), then the final ``result_json`` summary so the bubble keeps
// rendering correct totals after ``tool.progress`` events stop arriving.
const progress = computed<EvalProgress>(() => {
  const live = (props.toolExecution as any)?.eval_progress as EvalProgress | undefined
  if (live && status.value === 'running') return live
  if (polled.value) return polled.value
  if (live) return live
  const rj: any = props.toolExecution?.result_json || {}
  const cases: EvalCaseRow[] = Array.isArray(rj.results)
    ? rj.results.map((r: any) => ({
        case_id: r.case_id,
        case_name: r.case_name,
        status: evalOutcome(r),
        failure_reason: r.failure_reason || null,
      }))
    : []
  return {
    run_id: rj.run_id || null,
    total: typeof rj.total === 'number' ? rj.total : cases.length,
    finished: typeof rj.finished === 'number' ? rj.finished : cases.filter(c => c.status && c.status !== 'init' && c.status !== 'in_progress').length,
    passed: typeof rj.passed === 'number' ? rj.passed : cases.filter(c => c.status === 'pass').length,
    failed: typeof rj.failed === 'number' ? rj.failed : cases.filter(c => c.status === 'fail').length,
    errors: typeof rj.errors === 'number' ? rj.errors : 0,
    stopped: cases.filter(c => c.status === 'stopped').length,
    unchecked: cases.filter(c => c.status === 'no_checks').length,
    status: rj.status || '',
    cases,
  }
})

// The tool ended without a run (rejected): there is nothing to follow or stop.
const notStarted = computed(() => {
  const rj: any = props.toolExecution?.result_json
  return status.value !== 'running' && !rj?.run_id && (rj?.success === false || status.value === 'error')
})

const isInProgress = computed(() => {
  if (notStarted.value) return false
  // Nothing is in flight in a transcript. Note the fallback below treats a
  // MISSING status as in-progress, which is right live (the run just started)
  // and wrong for a record — hence the early return rather than a guard on
  // `status === 'running'` alone.
  if (props.readonly) return false
  // Followed through the run itself (see isDetachedInProgress): its end is the end.
  if (status.value === 'running' && !polled.value) return true
  const s = progress.value.status
  return !s || s === 'in_progress'
})

const canStop = computed(() =>
  !props.readonly
  && ((isInProgress.value && !!props.systemCompletionId) || isDetachedInProgress.value)
)

const pctFinished = computed(() => {
  const total = Math.max(progress.value.total || 0, 0)
  if (total === 0) return 0
  return Math.min(100, Math.round((progress.value.finished / total) * 100))
})

const totalLabel = computed(() => {
  const total = progress.value.total
  if (!total) return ''
  const label = total === 1 ? t('tools.runEval.caseSingular') : t('tools.runEval.casePlural')
  return t('tools.runEval.totalLabel', { count: total, label })
})

function caseIcon(s: string): string {
  if (s === 'pass') return 'heroicons-check-circle'
  if (s === 'fail' || s === 'error') return 'heroicons-x-circle'
  if (s === 'stopped') return 'heroicons-stop-circle'
  if (s === 'no_checks') return 'heroicons-minus-circle'
  if (s === 'in_progress') return 'heroicons-arrow-path'
  return 'heroicons-clock'
}
function caseIconColor(s: string): string {
  if (s === 'pass') return 'text-green-500'
  if (s === 'fail' || s === 'error') return 'text-red-500'
  if (s === 'stopped') return 'text-gray-500'
  if (s === 'in_progress') return 'text-blue-400 animate-spin-slow'
  return 'text-ink-muted'
}
function caseStatusColor(s: string): string {
  if (s === 'pass') return 'text-green-700'
  if (s === 'fail' || s === 'error') return 'text-red-700'
  if (s === 'stopped') return 'text-gray-600 dark:text-gray-400'
  return 'text-gray-500 dark:text-gray-400'
}

// --- Background-run polling -------------------------------------------------
// A detached run keeps executing server-side after the tool call ends. Follow
// it via the run API (same source the run detail page uses) so the card's
// counters keep ticking without any tool events.
const TERMINAL_RUN = new Set(['success', 'fail', 'error', 'stopped'])
let pollTimer: ReturnType<typeof setInterval> | null = null

// Also a run its tool call is still waiting for, once the conversation was
// reloaded: the progress events went to the page that is gone, but the call
// has recorded which run it started.
const isDetachedInProgress = computed(() => {
  if (props.readonly) return false
  const rj: any = props.toolExecution?.result_json || {}
  if (!rj.run_id) return false
  if (status.value === 'running' ? !!(props.toolExecution as any)?.eval_progress : !rj.detached) return false
  const current = polled.value?.status || rj.status || 'in_progress'
  return !TERMINAL_RUN.has(current)
})

async function pollRunOnce() {
  const rj: any = props.toolExecution?.result_json || {}
  const runId = rj.run_id
  if (!runId) return
  try {
    const [runRes, resultsRes]: any[] = await Promise.all([
      useMyFetch(`/api/tests/runs/${runId}`),
      useMyFetch(`/api/tests/runs/${runId}/results`),
    ])
    const run = runRes?.data?.value
    const results = (resultsRes?.data?.value || []) as any[]
    if (!run) return
    const counts = countEvalResults(results)
    const byCase: Record<string, string> = {}
    for (const c of (rj.results || [])) byCase[c.case_id] = c.case_name || ''
    const cases: EvalCaseRow[] = results.map((r: any) => ({
      case_id: r.case_id,
      case_name: byCase[r.case_id] || r.case_id,
      status: evalOutcome(r),
      failure_reason: r.failure_reason || null,
    }))
    polled.value = {
      run_id: String(runId),
      ...counts,
      total: counts.total || (typeof rj.total === 'number' ? rj.total : 0),
      status: run.status || 'in_progress',
      cases,
    }
    if (TERMINAL_RUN.has(run.status)) stopPolling()
  } catch (e) {
    // Transient — keep polling; the run page remains the fallback view.
  }
}

function startPolling() {
  if (pollTimer) return
  pollRunOnce()
  pollTimer = setInterval(pollRunOnce, 4000)
}
function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

onMounted(() => {
  if (isDetachedInProgress.value) startPolling()
})
watch(isDetachedInProgress, (v) => {
  if (v) startPolling()
})
onBeforeUnmount(stopPolling)

async function stopRun() {
  if (props.readonly || isStopping.value) return
  isStopping.value = true
  try {
    const rj: any = props.toolExecution?.result_json || {}
    if (rj.run_id && (rj.detached || !props.systemCompletionId || polled.value)) {
      // Background run: the tool call already ended, so sigkilling the parent
      // completion would do nothing — stop the TestRun directly.
      await useMyFetch(`/api/tests/runs/${rj.run_id}/stop`, { method: 'POST' })
      await pollRunOnce()
    } else if (props.systemCompletionId) {
      // Attached run: sigkill the parent system completion. Inside the agent,
      // run_eval's polling loop detects the parent stop and cascades a
      // TestRun.stop.
      await useMyFetch(`/api/completions/${props.systemCompletionId}/sigkill`, { method: 'POST' })
    }
  } catch (e) {
    console.error('Failed to stop eval run:', e)
  } finally {
    isStopping.value = false
  }
}
</script>

<style scoped>
.animate-spin-slow {
  animation: spin 2s linear infinite;
}
@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}
</style>
