// A tool call paused for a person's approval (its `confirmation` payload) can be
// newer on this page than in the server copy replacing it. These keep the card.
import { adoptBuiltinToolName } from './toolConfirmation.ts'
import { isToolRunning } from './toolOutcome.ts'

/** Carry the approval from the tool execution on screen to its replacement,
 *  while the same call still runs and the server copy says nothing about it.
 *  Once the server names a decision (e.g. answered in another tab), the card goes. */
export function keepPendingApproval(prev: any, next: any): void {
  if (!prev?.confirmation || !next || next.confirmation) return
  // Same call: same id, or the client-made placeholder that held the card
  // until the real execution arrived.
  const sameCall = String(prev.id) === String(next.id) || String(prev.id).startsWith('temp-')
  if (!sameCall || !isToolRunning(next.status)) return
  if (next.review_state && next.review_state !== 'pending') return
  next.confirmation = prev.confirmation
  if (!next.progress_stage) next.progress_stage = prev.progress_stage
}

/** The same for a reloaded transcript. The server leaves a running call out of
 *  its block until an approval exists, so a block that is still in progress
 *  with no call is a snapshot from before it asked. */
export function keepPendingApprovals(current: any[], fresh: any[]): void {
  const waiting = new Map<string, any>()
  for (const m of current) {
    for (const b of m?.completion_blocks || []) {
      const te = b?.tool_execution
      if (te?.confirmation && isToolRunning(te.status)) waiting.set(String(b.id), te)
    }
  }
  if (!waiting.size) return
  for (const m of fresh) {
    if (m?.status !== 'in_progress') continue
    for (const b of m.completion_blocks || []) {
      const prev = waiting.get(String(b.id))
      if (!prev) continue
      if (b.tool_execution) keepPendingApproval(prev, b.tool_execution)
      else if (b.status === 'in_progress') b.tool_execution = prev
    }
  }
}

/** A built-in reached through search must show its own card (the rows to delete),
 *  never call_tool's generic prompt. The server saves such a call under its real
 *  name; this holds a copy that still says `call_tool` to the live stream's rule. */
export function adoptPendingTools(messages: any[]): void {
  for (const m of messages) {
    for (const b of m?.completion_blocks || []) adoptBuiltinToolName(b?.tool_execution, b?.tool_execution?.confirmation)
  }
}
