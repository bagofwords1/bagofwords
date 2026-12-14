// Background tool runs (docs/design/background-tool-execution.md §4.8).
//
// One tool execution's run state for its card: a ticking elapsed clock, the
// "Run in background" / Stop actions, and — while the step runs in the
// background (no SSE reaches the page then) — a 3 s poll of
// GET /reports/{id}/tool_executions/{te}/status. When the poll sees the run
// end it patches the tool execution in place and calls `onFinished`, so the
// page can reload the transcript (the result, and the agent's wake turn).
import { computed, onBeforeUnmount, ref, watch } from 'vue'

export const TOOL_JOB_POLL_MS = 3000
// The button shows once a step has run this long (design §4.8).
export const RUN_IN_BACKGROUND_AFTER_S = 60

export type ToolJobStatus = {
  id: string
  status: string
  backgroundable: boolean
  started_at: string | null
  background_at: string | null
  background_reason: string | null
  completed_at: string | null
  elapsed_ms: number | null
  duration_ms: number | null
  progress: { done?: number; total?: number; unit?: string; message?: string; stage?: string } | null
  result_summary: string | null
  error_message: string | null
  stop_requested: boolean
  background_requested: boolean
}

const TERMINAL = new Set(['success', 'error', 'stopped', 'interrupted', 'failed'])

function parseUtc(value: string | null | undefined): number | null {
  if (!value) return null
  const s = /[zZ]|[+-]\d\d:?\d\d$/.test(value) ? value : `${value}Z`
  const ms = Date.parse(s)
  return Number.isNaN(ms) ? null : ms
}

export function formatJobDuration(totalSeconds: number): string {
  const s = Math.max(0, Math.floor(totalSeconds))
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m${String(s % 60).padStart(2, '0')}s`
  return `${Math.floor(s / 3600)}h${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}m`
}

export function useToolJob(opts: {
  reportId: () => string | null | undefined
  toolExecution: () => any
  onFinished?: (status: ToolJobStatus) => void
}) {
  const now = ref(Date.now())
  const busy = ref<'background' | 'stop' | null>(null)
  const actionError = ref<string | null>(null)
  const requested = ref(false)
  let clock: ReturnType<typeof setInterval> | null = null
  let poll: ReturnType<typeof setTimeout> | null = null
  let disposed = false

  const te = computed(() => opts.toolExecution() || {})
  const status = computed<string>(() => te.value.status || '')
  const isBackground = computed(() => status.value === 'background')
  const isRunning = computed(() => ['running', 'in_progress', 'pending'].includes(status.value))
  const ranInBackground = computed(() => !!te.value.background_at)
  const realId = computed(() => {
    const id = te.value.id
    return typeof id === 'string' && /^[0-9a-f-]{36}$/i.test(id) ? id : null
  })

  // The live stream's card has no started_at; the first sight of the running
  // card stands in for it.
  const firstSeen = Date.now()
  const startedMs = computed(() => parseUtc(te.value.started_at) ?? firstSeen)
  const elapsedS = computed(() => {
    if (TERMINAL.has(status.value)) {
      if (typeof te.value.duration_ms === 'number') return te.value.duration_ms / 1000
      const end = parseUtc(te.value.completed_at)
      if (end) return (end - startedMs.value) / 1000
    }
    return (now.value - startedMs.value) / 1000
  })
  const elapsedLabel = computed(() => formatJobDuration(elapsedS.value))

  const progress = computed(() => {
    const p = te.value.progress_json || null
    if (!p || typeof p !== 'object') return null
    const done = Number(p.done)
    const total = Number(p.total)
    const pct = Number.isFinite(done) && Number.isFinite(total) && total > 0
      ? Math.max(0, Math.min(100, Math.round((done / total) * 100)))
      : null
    return { ...p, pct }
  })

  function applyStatus(s: ToolJobStatus) {
    const row = te.value
    if (!row || !s) return
    row.status = s.status
    row.backgroundable = s.backgroundable
    row.background_at = s.background_at
    row.background_reason = s.background_reason
    row.progress_json = s.progress
    if (s.completed_at) row.completed_at = s.completed_at
    if (s.duration_ms != null) row.duration_ms = s.duration_ms
    if (s.result_summary != null) row.result_summary = s.result_summary
    if (s.error_message != null) row.error_message = s.error_message
  }

  async function fetchStatus(): Promise<ToolJobStatus | null> {
    const rid = opts.reportId()
    if (!rid || !realId.value) return null
    const { data, error } = await useMyFetch(`/reports/${rid}/tool_executions/${realId.value}/status`, { method: 'GET' } as any)
    if (error.value) return null
    return (data.value as any) || null
  }

  function schedulePoll() {
    if (poll || disposed) return
    poll = setTimeout(async () => {
      poll = null
      if (disposed || !isBackground.value) return
      if (typeof document === 'undefined' || !document.hidden) {
        const s = await fetchStatus()
        if (s && !disposed) {
          applyStatus(s)
          if (TERMINAL.has(s.status)) {
            opts.onFinished?.(s)
            return
          }
        }
      }
      schedulePoll()
    }, TOOL_JOB_POLL_MS)
  }

  async function post(action: 'background' | 'stop') {
    const rid = opts.reportId()
    if (!rid || !realId.value || busy.value) return
    busy.value = action
    actionError.value = null
    try {
      const { data, error } = await useMyFetch(`/reports/${rid}/tool_executions/${realId.value}/${action}`, { method: 'POST' } as any)
      if (error.value) {
        actionError.value = (error.value as any)?.data?.detail || 'error'
        return
      }
      if (action === 'background') requested.value = true
      const s = data.value as any
      if (s && action === 'stop') applyStatus(s)
    } finally {
      busy.value = null
    }
  }

  watch(
    () => [isRunning.value || isBackground.value] as const,
    ([live]) => {
      if (live && !clock) clock = setInterval(() => { now.value = Date.now() }, 1000)
      if (!live && clock) { clearInterval(clock); clock = null }
    },
    { immediate: true },
  )
  watch(isBackground, (bg) => { if (bg) schedulePoll() }, { immediate: true })

  onBeforeUnmount(() => {
    disposed = true
    if (clock) clearInterval(clock)
    if (poll) clearTimeout(poll)
  })

  return {
    status, isBackground, isRunning, ranInBackground, realId,
    elapsedS, elapsedLabel, progress, busy, actionError, requested,
    runInBackground: () => post('background'),
    stop: () => post('stop'),
    refresh: async () => { const s = await fetchStatus(); if (s) applyStatus(s); return s },
  }
}
