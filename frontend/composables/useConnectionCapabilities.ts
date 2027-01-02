/**
 * What a connection gives an agent: tables, tools, files, or several of them.
 * One definition for every surface that splits an agent's connections by
 * kind (the agent page's tabs, the agent builder's lines), so a connector
 * that gains tools shows them everywhere at once.
 */

/** Built-in connectors with actions: they keep their tables or files and also get tools. */
export const ACTION_TYPES = ['outlook_mail', 'teams_messages', 'exchange_onprem', 'freshdesk']

/** Connection types that are tools and nothing else, whatever the registry says. */
export const TOOL_ONLY_TYPES = ['mcp', 'custom_api', 'remote_ssh', 'remote_smb']

type Registry = Record<string, { data_shape?: string } | undefined>

/** The connection's main shape: the registry's word, else what its type implies. */
export function connectionShape(conn: any, registry: Registry = {}): string | undefined {
  return registry[conn?.type]?.data_shape || (TOOL_ONLY_TYPES.includes(conn?.type) ? 'tools' : undefined)
}

export function connectionHasTables(conn: any, registry: Registry = {}): boolean {
  return !!conn?.has_file_tables || ['tables', 'objects'].includes(connectionShape(conn, registry) || '')
}

export function connectionHasTools(conn: any, registry: Registry = {}): boolean {
  return connectionShape(conn, registry) === 'tools' || ACTION_TYPES.includes(conn?.type)
}

export function connectionHasFiles(conn: any, registry: Registry = {}): boolean {
  return connectionShape(conn, registry) === 'files'
}
