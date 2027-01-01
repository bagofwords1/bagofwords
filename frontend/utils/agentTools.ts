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
  const current = scope === 'agent' ? tool.policy : tool.user_policy
  return current && !options.includes(current) ? [...options, current] : options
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
