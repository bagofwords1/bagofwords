// Which policies a tool may be set to. The backend is the one rule set
// (tool_policy_service.policy_options) and sends the answer on every tool row
// and approval card as `allowed_policies` / `my_allowed_policies`. The rule
// below is only for rows from a server that does not send them yet.

export const TOOL_POLICY_ORDER = ['allow', 'ask', 'auto', 'deny'] as const

type PolicyTool = {
  name?: string | null
  effect?: string | null
  allowed_policies?: unknown
  my_allowed_policies?: unknown
} | null | undefined

function sent(value: unknown): string[] | null {
  if (!Array.isArray(value)) return null
  const list = value.filter((p): p is string => typeof p === 'string' && !!p)
  return list.length ? list : null
}

/** The rule used before the backend sent the list: a destructive tool is
 *  never set to run silently, and a remote shell has no automatic review. */
export function legacyPolicyOptions(tool: PolicyTool, connectionType?: string | null): string[] {
  const base: string[] = tool?.effect === 'destructive' ? ['ask', 'auto', 'deny'] : [...TOOL_POLICY_ORDER]
  return tool?.name === 'execute_shell' && connectionType === 'remote_ssh' ? base.filter(p => p !== 'auto') : base
}

/** Policies to offer for a tool: the admin's choices, or with `mine` the
 *  current user's own. */
export function policyOptionsFor(tool: PolicyTool, opts: { mine?: boolean; connectionType?: string | null } = {}): string[] {
  const fromServer = (opts.mine ? sent(tool?.my_allowed_policies) : null) || sent(tool?.allowed_policies)
  return fromServer || legacyPolicyOptions(tool, opts.connectionType)
}

/** Every policy at least one of `tools` may take, most permissive first:
 *  what a bulk "set policy" menu offers for a selection. */
export function policyOptionsForAll(tools: PolicyTool[], opts: { mine?: boolean; connectionType?: string | null } = {}): string[] {
  const seen = new Set<string>()
  for (const tool of tools) for (const p of policyOptionsFor(tool, opts)) seen.add(p)
  const known = TOOL_POLICY_ORDER.filter(p => seen.has(p)) as string[]
  return [...known, ...[...seen].filter(p => !known.includes(p))]
}

/** Whether an approval card may offer "Always allow". `allowedPolicies` is
 *  the card's own list; without it, `legacy` (the rule the card used) decides. */
export function canAlwaysAllow(allowedPolicies: unknown, legacy: boolean): boolean {
  const list = sent(allowedPolicies)
  return list ? list.includes('allow') : legacy
}
