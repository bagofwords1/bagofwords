// API helpers for broadcasts (backend: app/routes/broadcast.py).
// Each call resolves to { data, error } where `error` is a readable message.

type Result<T = any> = { data: T | null, error: string | null }

async function request<T = any>(path: string, method = 'GET', body?: any, describe?: (e: any) => string): Promise<Result<T>> {
  const opts: any = { method }
  if (body !== undefined) {
    opts.body = JSON.stringify(body)
    opts.headers = { 'Content-Type': 'application/json' }
  }
  const { data, error } = await useMyFetch(path, opts)
  if (error?.value) {
    const e: any = error.value
    if (describe) return { data: null, error: describe(e) }
    const msg = e?.data?.detail || e?.data?.message || e?.message || 'Request failed'
    return { data: null, error: typeof msg === 'string' ? msg : JSON.stringify(msg) }
  }
  return { data: (data?.value as T) ?? null, error: null }
}

// Run statuses that will not change any more.
export const BROADCAST_RUN_DONE = ['sent', 'partially_sent', 'failed', 'expired', 'cancelled']
export const BROADCAST_RUN_PROGRESS = ['writing', 'sending']

export function useBroadcasts() {
  // Resolve error codes against the catalog (call in setup).
  const { getErrorMessage } = useErrorMessage()
  const call = <T = any>(path: string, method = 'GET', body?: any) => request<T>(path, method, body, getErrorMessage)
  return {
    permissions: () => call('/broadcasts/permissions'),
    list: (reportId?: string) => call(`/broadcasts${reportId ? `?report_id=${encodeURIComponent(reportId)}` : ''}`),
    get: (id: string) => call(`/broadcasts/${id}`),
    update: (id: string, body: any) => call(`/broadcasts/${id}`, 'PATCH', body),
    remove: (id: string) => call(`/broadcasts/${id}`, 'DELETE'),
    sample: (id: string, body: any = {}) => call(`/broadcasts/${id}/sample`, 'POST', body),
    test: (id: string, deliveryId?: string) => call(`/broadcasts/${id}/test`, 'POST', { delivery_id: deliveryId || null }),
    pause: (id: string) => call(`/broadcasts/${id}/pause`, 'POST', {}),
    resume: (id: string) => call(`/broadcasts/${id}/resume`, 'POST', {}),
    schedule: (id: string, cron: string | null, mode = 'saved') => call(`/broadcasts/${id}/schedule`, 'PUT', { cron, mode }),
    runs: (id: string) => call(`/broadcasts/${id}/runs`),
    share: (id: string, body: any) => call(`/broadcasts/${id}/shares`, 'POST', body),
    unshare: (id: string, shareId: string) => call(`/broadcasts/${id}/shares/${shareId}`, 'DELETE'),
    transfer: (id: string, userId: string) => call(`/broadcasts/${id}/transfer`, 'POST', { user_id: userId }),
    run: (runId: string) => call(`/broadcasts/runs/${runId}`),
    // One page of the run's recipients: { items, total, counts, writing, estimate }.
    deliveries: (runId: string, p: { filter?: string, q?: string, offset?: number, limit?: number } = {}) => {
      const qs = new URLSearchParams()
      if (p.filter) qs.set('filter', p.filter)
      if (p.q) qs.set('q', p.q)
      qs.set('offset', String(p.offset || 0))
      qs.set('limit', String(p.limit || 100))
      return call(`/broadcasts/runs/${runId}/deliveries?${qs.toString()}`)
    },
    writeAll: (runId: string) => call(`/broadcasts/runs/${runId}/write_all`, 'POST', {}),
    preview: (id: string) => call(`/broadcasts/deliveries/${id}/preview`),
    writePreview: (id: string) => call(`/broadcasts/deliveries/${id}/write`, 'POST', {}),
    leaveOut: (id: string) => call(`/broadcasts/deliveries/${id}/leave_out`, 'POST', {}),
    putBack: (id: string) => call(`/broadcasts/deliveries/${id}/put_back`, 'POST', {}),
    approve: (runId: string, body: any = {}) => call(`/broadcasts/runs/${runId}/approve`, 'POST', body),
    cancel: (runId: string) => call(`/broadcasts/runs/${runId}/cancel`, 'POST', {}),
    delivery: (id: string) => call(`/broadcasts/deliveries/${id}`),
    editDelivery: (id: string, body: any) => call(`/broadcasts/deliveries/${id}`, 'PATCH', body),
    regenerate: (id: string) => call(`/broadcasts/deliveries/${id}/regenerate`, 'POST', {}),
  }
}

// The panel and the inline card talk through window events, so either can
// open the other and an approval in the panel answers a card still waiting.
export function openBroadcastPanel(broadcastId: string) {
  try { window.dispatchEvent(new CustomEvent('broadcast:open', { detail: { id: broadcastId } })) } catch {}
}
// New samples were made in the panel: a card still waiting for review
// follows them, so approving there sends what the user just looked at.
export function announceBroadcastSampled(broadcastId: string, payload: any) {
  try { window.dispatchEvent(new CustomEvent('broadcast:sampled', { detail: { id: broadcastId, payload } })) } catch {}
}

export function announceBroadcastApproved(broadcastId: string, runId: string) {
  try { window.dispatchEvent(new CustomEvent('broadcast:approved', { detail: { id: broadcastId, runId } })) } catch {}
}

const HELD = ['skipped', 'unreachable']

// A sample an approver can judge: written, not empty. Skipped and unreachable
// rows are shown elsewhere ("not sent") and never block approval.
export function sampleUsable(s: any): boolean {
  if (!s || HELD.includes(s.status)) return true
  return !['failed', 'pending'].includes(s.status) && !!String(s.body || '').trim()
}

export function sampleFailReason(s: any, t: (k: string) => string): string {
  if (s?.error) return s.error
  return s?.status === 'pending' ? t('broadcasts.failed.notWritten') : t('broadcasts.failed.empty')
}

// Changed outside the panel (by the agent, or approved on a card): the open
// panel shows it, and older cards check whether they can still be approved.
export const BROADCAST_TOOLS = ['create_broadcast', 'run_broadcast', 'schedule_broadcast']
export function announceBroadcastChanged(broadcastId?: string | null) {
  try { window.dispatchEvent(new CustomEvent('broadcast:changed', { detail: { id: broadcastId || null } })) } catch {}
}
