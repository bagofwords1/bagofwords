// Status shown for a turn or step in the trace. A tool paused on a person's
// approval is still "in_progress" on the server; showing that as "running"
// made a run that was only waiting for a click look stuck.
export const AWAITING_APPROVAL = 'awaiting_approval'

const isRunning = (status?: string | null) => status === 'in_progress' || status === 'running'

export function traceBlockStatus(block: any): string {
  const status = block?.status || ''
  return isRunning(status) && block?.tool_execution?.review_state === 'pending' ? AWAITING_APPROVAL : status
}

export function traceTurnStatus(turn: any): string {
  const status = turn?.status || ''
  if (!isRunning(status)) return status
  return (turn?.completion_blocks || []).some((b: any) => traceBlockStatus(b) === AWAITING_APPROVAL)
    ? AWAITING_APPROVAL : status
}
