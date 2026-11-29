// The 'awaiting_approval' keepalive (every 15s while a tool waits on a
// person) carries the same confirmation as the one tool.confirmation event.
// A client that missed that event — mobile tab backgrounded, stream
// reconnect, a reload that couldn't link the running tool — drew "Waiting for
// your approval…" with no Allow/Deny buttons until the ask timed out.
// Attach the card from the keepalive. Returns true when it changed anything.
export function applyApprovalKeepalive(te: any, progress: any): boolean {
  if (!te || progress?.stage !== 'awaiting_approval') return false
  const conf = progress.confirmation
  if (!conf?.confirmation_id) return false
  if (te.confirmation?.confirmation_id === conf.confirmation_id) return false
  te.confirmation = conf
  return true
}
