// What the agent's tool list may offer, from the rows the server returns
// (GET /data_sources/{id}/tools). The server decides which policies a tool can
// take; nothing here repeats its rules.

export type AgentTool = {
  id: string
  connection_id: string
  name: string
  description?: string | null
  is_enabled: boolean
  default_is_enabled: boolean
  policy: string
  user_policy?: string | null
  effective_policy?: string
  allowed_policies?: string[]
  my_allowed_policies?: string[]
  [key: string]: any
}

/** Whose rule is being set: the agent's (everyone) or the person's own. */
export type PolicyScope = 'agent' | 'mine'

const offered = (tool: AgentTool, scope: PolicyScope) =>
  (scope === 'agent' ? tool.allowed_policies : tool.my_allowed_policies) || []

/**
 * The options of one tool's select. A stored value the tool no longer allows is
 * listed too: a select with no matching option shows blank.
 */
export function policyOptions(tool: AgentTool, scope: PolicyScope): string[] {
  const options = offered(tool, scope)
  const current = scope === 'agent' ? tool.policy : myPolicyShown(tool)
  return current && !options.includes(current) ? [...options, current] : options
}

/**
 * The person's own choice is not what their runs get, e.g. an "allow" saved
 * before the connection locked the tool on "ask".
 */
export const myPolicyOverridden = (tool: AgentTool) =>
  !!tool.user_policy && !!tool.effective_policy && tool.user_policy !== tool.effective_policy

/** What the person's own select shows: the policy their runs get ('' = the agent's). */
export function myPolicyShown(tool: AgentTool): string {
  if (!myPolicyOverridden(tool)) return tool.user_policy || ''
  return tool.effective_policy === tool.policy ? '' : tool.effective_policy!
}

/**
 * Run one save, with its tools marked busy until it is answered. Null, and
 * nothing is sent, while any of them is still being saved: two answers that
 * cross would leave the older one on screen.
 */
export async function saveExclusively<T>(
  busy: Record<string, boolean>, tools: AgentTool[], run: () => Promise<T>,
): Promise<T | null> {
  if (tools.some(tool => busy[tool.id])) return null
  tools.forEach(tool => { busy[tool.id] = true })
  try {
    return await run()
  } finally {
    tools.forEach(tool => { delete busy[tool.id] })
  }
}

/** The policies every one of these tools can take, so a bulk change never fails halfway. */
export function commonPolicies(tools: AgentTool[], scope: PolicyScope): string[] {
  const [first, ...rest] = tools
  if (!first) return []
  return offered(first, scope).filter(p => rest.every(t => offered(t, scope).includes(p)))
}

/** Off for every agent: this agent cannot switch it on. */
export const offOnConnection = (tool: AgentTool) => tool.default_is_enabled === false

export function filterTools(tools: AgentTool[], query?: string): AgentTool[] {
  const q = (query || '').trim().toLowerCase()
  if (!q) return tools
  return tools.filter(t => t.name?.toLowerCase().includes(q) || t.description?.toLowerCase().includes(q))
}

export function groupByConnection(tools: AgentTool[]): Record<string, AgentTool[]> {
  const out: Record<string, AgentTool[]> = {}
  for (const tool of tools) (out[tool.connection_id] ||= []).push(tool)
  return out
}
