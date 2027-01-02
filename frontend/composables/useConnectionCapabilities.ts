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

/**
 * Where a connection's catalog lives: 'shared' (one, built when it is saved),
 * 'per_user' (each member's, built when they sign in) or 'none'.
 *
 * The connector's own word, unless the sign-in method the connection was
 * saved with says otherwise: a drive on a service account has one shared
 * catalog although the connector's catalogs are normally each member's own.
 * Mirrors `catalog_ownership_for` on the backend.
 */
export function connectionCatalogOwnership(
  conn: any,
  registry: Record<string, { catalog_ownership?: string; catalog_ownership_by_auth?: Record<string, string>; default_auth?: string } | undefined> = {},
): string {
  // The server's own answer for a saved connection, when it gave one.
  if (conn?.catalog_ownership) return String(conn.catalog_ownership)
  const entry = registry[conn?.type]
  if (!entry) return 'shared'
  let config = conn?.config
  if (typeof config === 'string') { try { config = JSON.parse(config) } catch { config = null } }
  const auth = (config && typeof config === 'object' ? config.auth_type : null) || entry.default_auth
  return entry.catalog_ownership_by_auth?.[auth as string] || entry.catalog_ownership || 'shared'
}
