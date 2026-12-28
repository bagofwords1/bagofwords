// Where the samples on a broadcast card stand. The agent's run ended when the
// card appeared, so the card asks the server: its own run, the broadcast's
// newest run and the broadcast's current version.
export type BroadcastReviewPhase =
  'loading' | 'review' | 'closed' | 'waiting' | 'scheduled' | 'sending' | 'sent' | 'failed'

const PHASES: Record<string, BroadcastReviewPhase> = {
  waiting_approval: 'waiting',
  approved: 'scheduled',
  writing: 'sending',
  sending: 'sending',
  sent: 'sent',
  partially_sent: 'sent',
  failed: 'failed',
}

export function broadcastReviewPhase(run: any, latestRunId?: string | null, version?: number | null): BroadcastReviewPhase {
  if (!run) return 'loading'
  // Samples can be approved only while they are the newest ones, made from the
  // broadcast as it is now. Anything else would send a message nobody sees here.
  if (run.status === 'sampled') return run.id === latestRunId && run.version === version ? 'review' : 'closed'
  return PHASES[run.status] || 'closed'
}
