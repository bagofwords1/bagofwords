/*
 * A built-in tool reached through search is called as
 * `call_tool({ name, arguments })`. The agent then runs the tool itself, and
 * the stored execution carries its real name; but the block on screen was
 * opened under `call_tool` while the call streamed.
 *
 * When such a block is asked to confirm, it has to become the tool it is:
 * that tool's own card is what shows the user what they are approving (the
 * rows to delete, the branding to change). Left as `call_tool`, the block drew
 * the generic "Allow once / Always allow" prompt with none of it.
 *
 * MCP approvals keep the generic prompt: only a `builtin_tool` confirmation
 * qualifies, and only when it names a tool other than the gateways.
 */
export interface StreamedToolExecution {
  tool_name?: string
  arguments_json?: any
  [key: string]: any
}

export function adoptBuiltinToolName(te: StreamedToolExecution | null | undefined, card: any): boolean {
  if (!te || te.tool_name !== 'call_tool' || card?.kind !== 'builtin_tool') return false
  const real = card?.tool_name
  if (typeof real !== 'string' || !real) return false
  if (real === 'call_tool' || real === 'execute_mcp' || real === 'search_tools' || real.startsWith('mcp__')) return false
  const inner = te.arguments_json?.arguments
  te.tool_name = real
  // The tool's card reads its own arguments, not call_tool's wrapper.
  if (inner && typeof inner === 'object' && !Array.isArray(inner)) te.arguments_json = inner
  return true
}
