// A reader's per-chart runs on a dashboard (backend: app/services/dashboard_run_jobs.py,
// routes app/routes/run_jobs.py). One instance per page.
//
//   start('open' | 'refresh' | 'run_rest')  queue the charts; returns at once
//   stop()                                   the reader's Stop
//   attach()                                 pick up runs already going (a reload mid-run)
//
// The page follows the jobs over server-sent events (GET {base}/runs/stream);
// when the stream cannot be opened or drops, it falls back to polling the
// snapshot (GET {base}/runs) with a backoff of 1 s doubling to 10 s, and
// tries the stream again. The snapshot is the truth: it is read on every
// (re)connect, so a missed event costs nothing. While anything is open, the
// stream (or the poll) also tells the server this tab still waits; a tab
// that goes quiet for 30 s has its jobs cancelled.
//
// `onChartsEnded` is called (debounced) with the jobs that just ended, so
// the page reloads their rows and pushes them into the frame.
//
// `base` is the API path without the /api prefix: `/d/{id}` or `/reports/{id}`.

export interface RunJob {
  id: string
  step_id: string
  query_id: string | null
  user_id: string
  params_fingerprint?: string
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled' | 'superseded'
  result_status: 'success' | 'error' | 'needs_input' | null
  error_code: string | null
  error: string | null
  cancel_reason: string | null
  executed_as: string | null
  rows: number | null
  trigger: string
  queued_at: string | null
  started_at: string | null
  finished_at: string | null
  updated_at: string | null
}

export type RunTrigger = 'open' | 'refresh' | 'run_rest'

const OPEN = new Set(['queued', 'running'])
const POLL_MIN_MS = 1000
const POLL_MAX_MS = 10000
const SETTLE_DEBOUNCE_MS = 250
// At most one heartbeat per 8 s (the stream sends `:hb` every 10 s).
const HEARTBEAT_MIN_MS = 8000

function newTabId(): string {
  try {
    return `tab-${crypto.randomUUID()}`
  } catch {
    return `tab-${Math.random().toString(36).slice(2)}${Date.now().toString(36)}`
  }
}

export function useDashboardRunJobs(base: () => string | null, opts: {
  onChartsEnded?: (ended: RunJob[]) => void | Promise<void>
  // Sent with every Run / Run the rest (the /reports host names its dashboard: artifact_id).
  body?: () => Record<string, any>
} = {}) {
  const tabId = newTabId()
  const jobs = ref<Record<string, RunJob>>({})  // by step id: the newest job of each chart
  // The charts of the last Run / Refresh / open: "Updating 3 of 12".
  const batch = ref<string[]>([])  // job ids
  const skipped = ref<Array<{ step_id: string; reason: string; retry_after?: number }>>([])
  const unrunnable = ref<any[]>([])
  const lastError = ref<string | null>(null)
  const retryAfter = ref<number | null>(null)
  const streaming = ref(false)
  const stopping = ref(false)

  let generation = 0
  let controller: AbortController | null = null
  let following = false
  let pollTimer: ReturnType<typeof setTimeout> | null = null
  let settleTimer: ReturnType<typeof setTimeout> | null = null
  let pendingEnded: RunJob[] = []
  let disposed = false
  // When this tab last told the server it is open. The server cannot see a
  // closed tab through the stream, so the tab says so itself: on the
  // stream's frames (`:hb` every 10 s; network callbacks, not timers, so a
  // hidden tab is not throttled out of it) and with every snapshot it reads.
  // Quiet for the grace (30 s), its jobs are cancelled as unwatched.
  let lastBeat = 0

  const batchJobs = computed(() => {
    const byId = new Map(Object.values(jobs.value).map((j) => [j.id, j]))
    return batch.value.map((id) => byId.get(id)).filter(Boolean) as RunJob[]
  })
  const openJobs = computed(() => Object.values(jobs.value).filter((j) => OPEN.has(j.status)))
  const running = computed(() => openJobs.value.length > 0)
  const total = computed(() => batch.value.length)
  const done = computed(() => batchJobs.value.filter((j) => !OPEN.has(j.status)).length)
  const succeeded = computed(() => batchJobs.value.filter((j) => j.status === 'succeeded' && j.result_status === 'success').length)
  const failed = computed(() => batchJobs.value.filter((j) => j.status === 'failed'
    || (j.status === 'succeeded' && j.result_status === 'error')))
  const cancelled = computed(() => batchJobs.value.filter((j) => j.status === 'cancelled'))
  // Stopped part-way: "Updated 2 of 12 charts · Run the rest".
  const stoppedPartWay = computed(() => !running.value && cancelled.value.length > 0)

  function jobForStep(stepId: string | null | undefined): RunJob | undefined {
    return stepId ? jobs.value[String(stepId)] : undefined
  }
  function jobForQuery(queryId: string | null | undefined): RunJob | undefined {
    if (!queryId) return undefined
    let best: RunJob | undefined
    for (const j of Object.values(jobs.value)) {
      if (String(j.query_id) !== String(queryId)) continue
      if (!best || String(j.updated_at || '') > String(best.updated_at || '')) best = j
    }
    return best
  }

  function apply(list: RunJob[]) {
    if (!list.length) return
    const next = { ...jobs.value }
    for (const job of list) {
      const prev = next[job.step_id]
      // A newer job for the chart wins; an older job's late event is ignored.
      if (prev && prev.id !== job.id && String(prev.queued_at || '') > String(job.queued_at || '')) continue
      if (prev && prev.id === job.id && String(prev.updated_at || '') > String(job.updated_at || '')) continue
      const same = prev && prev.id === job.id ? prev : undefined
      // Ended now: seen open before, or first seen already ended as part of this batch.
      const endedNow = !OPEN.has(job.status)
        && (same ? OPEN.has(same.status) : batch.value.includes(job.id))
      next[job.step_id] = job
      if (endedNow) pendingEnded.push(job)
    }
    jobs.value = next
    if (pendingEnded.length && !settleTimer) {
      settleTimer = setTimeout(flushEnded, SETTLE_DEBOUNCE_MS)
    }
    if (!running.value) stopFollowingSoon()
  }

  async function flushEnded() {
    settleTimer = null
    const ended = pendingEnded
    pendingEnded = []
    if (ended.length && opts.onChartsEnded && !disposed) {
      try { await opts.onChartsEnded(ended) } catch (e) { console.error('run jobs: reload failed', e) }
    }
  }

  async function snapshot(): Promise<boolean> {
    const b = base()
    if (!b) return false
    const { data, error } = await useMyFetch(`${b}/runs`, { method: 'GET', query: { tab_id: tabId } } as any)
    if (error.value || !data.value) return false
    lastBeat = Date.now()  // the snapshot is a heartbeat
    apply(((data.value as any).jobs || []) as RunJob[])
    return true
  }

  function beat() {
    const b = base()
    if (!b || Date.now() - lastBeat < HEARTBEAT_MIN_MS) return
    lastBeat = Date.now()
    useMyFetch(`${b}/runs/heartbeat`, { method: 'POST', body: { tab_id: tabId } } as any).catch(() => {})
  }

  // ── following ──────────────────────────────────────────────────────────
  function follow() {
    if (following || disposed || typeof window === 'undefined') return
    following = true
    const gen = ++generation
    controller = new AbortController()
    const signal = controller.signal
    ;(async () => {
      let backoff = POLL_MIN_MS
      while (gen === generation && !signal.aborted && running.value) {
        const b = base()
        if (!b) break
        let opened = false
        try {
          const raw: any = await useMyFetch(`${b}/runs/stream?tab_id=${encodeURIComponent(tabId)}`, {
            method: 'GET', signal, stream: true,
          } as any)
          const res: Response = (raw?.data?.value ?? raw?.data) as Response
          if (!res?.ok || !res.body) throw new Error(`run jobs stream HTTP ${res?.status}`)
          opened = true
          streaming.value = true
          backoff = POLL_MIN_MS
          await snapshot()  // (re)connected: the snapshot is the truth
          const reader = res.body.getReader()
          const decoder = new TextDecoder()
          let buf = ''
          while (gen === generation && running.value) {
            const { done: eof, value } = await reader.read()
            if (eof) break
            beat()
            buf += decoder.decode(value, { stream: true })
            let idx
            while ((idx = buf.indexOf('\n\n')) !== -1) {
              const frame = buf.slice(0, idx)
              buf = buf.slice(idx + 2)
              if (!frame.includes('event: job')) continue
              const line = frame.split('\n').find((l) => l.startsWith('data: '))
              if (!line) continue
              try { apply([JSON.parse(line.slice(6)) as RunJob]) } catch { /* a bad frame */ }
            }
          }
          try { reader.cancel() } catch { /* closed */ }
        } catch { /* aborted, refused or dropped: poll below */ }
        streaming.value = false
        if (gen !== generation || signal.aborted || !running.value) break
        // Fallback: poll the snapshot (it also keeps the jobs watched),
        // backing off, then try the stream again.
        await new Promise((r) => { pollTimer = setTimeout(r, backoff) })
        pollTimer = null
        if (gen !== generation || signal.aborted) break
        await snapshot()
        if (!opened) backoff = Math.min(backoff * 2, POLL_MAX_MS)
      }
      if (gen === generation) following = false
    })()
  }

  function stopFollowingSoon() {
    // Nothing open: close the stream (the server needs no heartbeat now).
    generation++
    following = false
    streaming.value = false
    controller?.abort()
    controller = null
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null }
  }

  // ── actions ────────────────────────────────────────────────────────────
  async function start(trigger: RunTrigger = 'open', extra: { query_ids?: string[]; artifact_id?: string; params?: Record<string, any> } = {}) {
    const b = base()
    if (!b) return null
    lastError.value = null
    retryAfter.value = null
    const { data, error } = await useMyFetch(`${b}/runs`, {
      method: 'POST', body: { tab_id: tabId, trigger, ...(opts.body?.() || {}), ...extra },
    } as any)
    if (error.value) {
      const err: any = error.value
      const body = err?.data || {}
      if (err?.statusCode === 429 || err?.status === 429) retryAfter.value = Number(body.retry_after) || 10
      lastError.value = body.detail || err?.message || 'Could not update the charts'
      return { error: err }
    }
    const out = (data.value || {}) as any
    const list = (out.jobs || []) as RunJob[]
    skipped.value = out.skipped || []
    unrunnable.value = out.unrunnable || []
    if (list.length) {
      // A Refresh replaces the batch; another open keeps counting the charts of this load.
      const ids = list.map((j) => j.id)
      batch.value = trigger === 'refresh' || !running.value ? ids : Array.from(new Set([...batch.value, ...ids]))
    }
    apply(list)
    if (running.value) follow()
    return out
  }

  async function stop() {
    const b = base()
    if (!b || stopping.value) return
    stopping.value = true
    try {
      await useMyFetch(`${b}/runs/stop`, { method: 'POST' } as any)
      await snapshot()
    } finally {
      stopping.value = false
    }
  }

  // The charts this load stopped short of: run them (only those not fresh).
  async function runRest() {
    return start('run_rest')
  }

  async function attach() {
    if (await snapshot()) {
      if (running.value) {
        batch.value = openJobs.value.map((j) => j.id)
        follow()
      }
    }
  }

  function dispose() {
    disposed = true
    stopFollowingSoon()
    if (settleTimer) { clearTimeout(settleTimer); settleTimer = null }
  }

  if (getCurrentInstance()) onBeforeUnmount(dispose)

  return {
    tabId, jobs, batch, batchJobs, openJobs, running, total, done, succeeded, failed, cancelled, stoppedPartWay,
    skipped, unrunnable, lastError, retryAfter, streaming, stopping,
    jobForStep, jobForQuery, start, stop, runRest, attach, snapshot, dispose,
  }
}

// The state a chart shows while its job runs, from the job and whether the
// chart already has rows on screen. `as_of`: when the rows on screen ran.
export type VizRunState = 'queued' | 'running' | 'stale' | 'error' | 'cancelled' | 'ready'

export function vizRunState(job: RunJob | undefined): VizRunState {
  if (!job) return 'ready'
  if (job.status === 'queued') return 'queued'
  if (job.status === 'running') return 'running'
  if (job.status === 'cancelled') return 'cancelled'
  if (job.status === 'failed' || (job.status === 'succeeded' && job.result_status === 'error')) return 'error'
  return 'ready'
}
