// /composables/useStoppableRun.ts
//
// A run the user can stop while it is running: the query editor's Run and
// Save, a widget's parameter re-run, a table preview, a custom table preview.
//
// Each run is named by an id generated here and sent as `X-Query-Run-Id`.
// Stop asks the backend to stop that run (`POST /api/query-runs/{id}/stop`):
// the statement is cancelled at the source, the code sandbox is killed, and a
// stopped save leaves no step (backend/app/services/query_run_service.py).
// The pending request is then aborted, so the UI is free at once rather than
// waiting for the backend's `409 query.run_stopped`.
//
//   const run = useStoppableRun()
//   const handle = run.begin()
//   const { data, error } = await useMyFetch(url, { method: 'POST', body, ...handle.fetchOptions })
//   if (run.end(handle, error.value)) return   // stopped: say "Stopped", not an error
//
//   <UButton v-if="run.active.value" :loading="run.stopping.value" @click="run.stop()">Stop</UButton>
//
// A component that can close mid-run calls `run.stop()` when it closes, so a
// query nobody is waiting for does not keep running at the source.

import { computed, onBeforeUnmount, ref, shallowRef } from 'vue'
import { useMyFetch } from '~/composables/useMyFetch'

export const RUN_ID_HEADER = 'X-Query-Run-Id'
export const RUN_STOPPED_CODE = 'query.run_stopped'

/** A v4 UUID. `crypto.randomUUID` exists only in secure contexts (HTTPS,
 *  localhost); a deployment served over plain HTTP still has
 *  `getRandomValues`. */
export function newRunId(): string {
  const c: Crypto | undefined = (globalThis as any).crypto
  if (c && typeof c.randomUUID === 'function') {
    try { return c.randomUUID() } catch { /* insecure context */ }
  }
  const bytes = new Uint8Array(16)
  if (c && typeof c.getRandomValues === 'function') c.getRandomValues(bytes)
  else for (let i = 0; i < 16; i++) bytes[i] = Math.floor(Math.random() * 256)
  bytes[6] = (bytes[6] & 0x0f) | 0x40
  bytes[8] = (bytes[8] & 0x3f) | 0x80
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
}

/** Whether a fetch error is the backend's answer for a stopped run (a stop
 *  received for it elsewhere: another tab, another worker). */
export function isRunStoppedError(err: any): boolean {
  const code = err?.data?.error_code ?? err?.response?._data?.error_code
  return code === RUN_STOPPED_CODE
}

export interface RunHandle {
  id: string
  /** Spread into the run's `useMyFetch` options. */
  fetchOptions: { headers: Record<string, string>, signal: AbortSignal, retry: 0 }
  stopping: boolean
  controller: AbortController
}

export function useStoppableRun() {
  // shallowRef: a deep ref would hand back a reactive proxy of the handle, so
  // `current.value === handle` in end() would never hold and a run would
  // never end (the button stuck on "Stopping…").
  const current = shallowRef<RunHandle | null>(null)
  /** Stop was pressed and the run has not ended yet. */
  const stopping = ref(false)
  /** The last run ended because it was stopped. */
  const stopped = ref(false)

  /** Start a run. A run still in flight is stopped first. */
  function begin(): RunHandle {
    if (current.value) void stop()
    const controller = new AbortController()
    const id = newRunId()
    const handle: RunHandle = {
      id,
      controller,
      stopping: false,
      // retry: 0: ofetch re-sends a GET that answered 409 once by default,
      // and a stopped run answers 409. A run is sent once; the backend also
      // refuses a run id it has already seen.
      fetchOptions: { headers: { [RUN_ID_HEADER]: id }, signal: controller.signal, retry: 0 },
    }
    current.value = handle
    stopping.value = false
    stopped.value = false
    return handle
  }

  /** The run's request returned (or failed). Returns whether it was stopped:
   *  the caller then shows the stopped state, not an error. */
  function end(handle: RunHandle, error?: any): boolean {
    const wasStopped = handle.stopping || isRunStoppedError(error)
    if (current.value === handle) {
      current.value = null
      stopping.value = false
      stopped.value = wasStopped
    }
    return wasStopped
  }

  /** Stop the run in flight (no-op when none). */
  async function stop(): Promise<void> {
    const handle = current.value
    if (!handle || handle.stopping) return
    handle.stopping = true
    if (current.value === handle) stopping.value = true
    try {
      // The backend stops the statement at the source; the run's own request
      // would answer 409. It is aborted below so the UI does not wait for it.
      await useMyFetch(`/query-runs/${handle.id}/stop`, { method: 'POST' })
    } catch {
      // The run is aborted here regardless; the source query then ends on its
      // own time limit, as it did before Stop existed.
    } finally {
      handle.controller.abort()
    }
  }

  /** Forget the last run's outcome (a new edit, the modal reopened). */
  function reset() {
    stopped.value = false
  }

  const active = computed(() => current.value !== null)

  // A run whose component is gone has nobody waiting for it.
  onBeforeUnmount(() => { void stop() })

  return { active, stopping, stopped, begin, end, stop, reset }
}
