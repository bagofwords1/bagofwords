interface RoleForSummary {
  permissions?: string[]
  resource_grants?: { resource_type: string }[]
}

const GRANT_KEYS: [string, string][] = [
  ['data_source', 'agents'], ['folder', 'folders'], ['connection', 'connections'], ['llm_model', 'models'],
]

/** "1 group" / "3 groups", from the rolesManager.meta.<key>One/Many pair. */
export function roleCountLabel(n: number, key: string, t: (key: string, params?: any) => string): string {
  return t(`rolesManager.meta.${key}${n === 1 ? 'One' : 'Many'}`, { n })
}

/**
 * "2 permissions · 3 agents · 1 model": counts what the role editor shows.
 * `known` is the set of permissions it lists; hidden baseline ones don't count.
 */
export function roleSummary(role: RoleForSummary, known: Set<string>, t: (key: string, params?: any) => string): string {
  const permissions = role.permissions || []
  if (permissions.includes('full_admin_access')) return t('rolesManager.meta.everything')
  const parts = [roleCountLabel(permissions.filter(p => known.has(p)).length, 'permissions', t)]
  for (const [type, key] of GRANT_KEYS) {
    const n = (role.resource_grants || []).filter(g => g.resource_type === type).length
    if (n) parts.push(roleCountLabel(n, key, t))
  }
  return parts.join(' · ')
}
