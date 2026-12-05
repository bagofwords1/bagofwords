// What each chart on a dashboard shows while its own run is on its way: sent
// into the artifact frame as ARTIFACT_VIZ_STATUS (public/libs/artifact-globals.js
// draws it over the chart's card). Keyed by visualization id; a chart's job
// is found by its query (each visualization belongs to one query).
import type { RunJob } from '~/composables/useDashboardRunJobs'
import { vizRunState } from '~/composables/useDashboardRunJobs'

export interface VizRunStatus {
  state: 'queued' | 'running' | 'error' | 'cancelled' | 'stale' | 'ready'
  label: string
}

export function vizRunStatuses(opts: {
  visualizations: Array<{ id: string | number; queryId?: string | number | null; query_id?: string | number | null }>
  jobForQuery: (queryId: string | null | undefined) => RunJob | undefined
  staleQueryIds?: Set<string>
  updatingQueryIds?: Set<string>
  failedQueryIds?: Set<string>
  // Jobs this page load asked for: an error or a Stop is shown only for
  // those (an older day's ended job says nothing about the rows on screen).
  currentJobIds?: Set<string>
  t: (key: string, params?: Record<string, any>) => string
}): Record<string, VizRunStatus> {
  const out: Record<string, VizRunStatus> = {}
  for (const viz of opts.visualizations || []) {
    const queryId = viz.queryId ?? viz.query_id
    if (viz.id == null || queryId == null) continue
    const job = opts.jobForQuery(String(queryId))
    let state = vizRunState(job) as VizRunStatus['state']
    if ((state === 'error' || state === 'cancelled') && job && opts.currentJobIds && !opts.currentJobIds.has(job.id)) {
      state = 'ready'
    }
    if (opts.updatingQueryIds?.has(String(queryId))) state = 'running'
    else if (opts.failedQueryIds?.has(String(queryId))) state = 'error'
    // Ended without new rows, or nothing ran: the reader's older rows after a refresh.
    // A job of this load that succeeded wrote new rows: not stale, even in
    // the moment before they are fetched.
    const freshNow = job?.status === 'succeeded' && !!opts.currentJobIds?.has(job.id)
    if (!freshNow && (state === 'ready' || state === 'cancelled') && opts.staleQueryIds?.has(String(queryId))) {
      state = state === 'cancelled' ? 'cancelled' : 'stale'
    }
    if (state === 'ready') continue
    out[String(viz.id)] = { state, label: opts.t(`chartRuns.chip.${state}`) }
  }
  return out
}
