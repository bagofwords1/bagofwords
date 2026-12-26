const WRITTEN_BY_THE_ORGANIZATION = ['custom', 'guard']

/**
 * Whether a step renders in the conversation. Everything that is not a
 * decision step does; so does every built-in decision (agents, instructions,
 * earlier results…), also when it changed nothing: "kept" is an answer too.
 *
 * What an organization wrote itself (its checks, its stop condition) is the
 * exception. The server sends the conversation only the matched checks someone
 * chose to show, and a line saying that one ran unmatched would tell someone
 * probing a rule that it exists. The trace has them all.
 */
export function isDecisionShown(te: any): boolean {
  if (te?.tool_name !== 'decision' || te?.status !== 'success') return true
  const result = te.result_json || {}
  return !!result.changed || !WRITTEN_BY_THE_ORGANIZATION.includes(result.decision || te.tool_action)
}
