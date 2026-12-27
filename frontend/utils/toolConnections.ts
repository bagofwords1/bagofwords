// Connection types whose tools are managed on a Tools tab or panel: tool
// providers (MCP, custom API, remote servers) and built-in connectors with
// native actions. One list, because a type missing from one screen's copy hid
// that connection's tools there.
export const NATIVE_ACTION_CONNECTION_TYPES = ['outlook_mail', 'teams_messages', 'exchange_onprem', 'gitlab']

export const TOOL_CONNECTION_TYPES = ['mcp', 'custom_api', 'remote_ssh', 'remote_smb', ...NATIVE_ACTION_CONNECTION_TYPES]

export function hasConnectionTools(type?: string | null): boolean {
  return !!type && TOOL_CONNECTION_TYPES.includes(type)
}

/** Built-in connectors: their actions are defined by BOW, not discovered from
 *  a server, so there is nothing to refresh. */
export function hasNativeActions(type?: string | null): boolean {
  return !!type && NATIVE_ACTION_CONNECTION_TYPES.includes(type)
}
