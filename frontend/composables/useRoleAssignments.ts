// Who holds a role, directly or through a group. Shared by the Roles and
// Groups admin pages so both show and change the same assignments.

export type RolePrincipalType = 'user' | 'group' | 'membership'

export interface RoleAssignmentRow {
  id: string
  role_id: string
  principal_type: RolePrincipalType
  principal_id: string
  role?: { id: string; name: string }
}

export interface RoleGroup {
  id: string
  name: string
  member_count: number
  member_user_ids?: string[]
  member_membership_ids?: string[]
}

export interface RoleMember {
  id: string
  user_id?: string
  user?: { id: string; name?: string; email: string }
  email?: string
}

export interface RolePerson {
  // "user:<id>", or "membership:<id>" for a pending invite.
  key: string
  name: string
  email: string
  pending: boolean
  // Set when the role is assigned to the person, not only to their groups.
  assignment?: RoleAssignmentRow
  via: RoleGroup[]
}

export interface RoleHolders {
  groups: { group: RoleGroup; assignment: RoleAssignmentRow }[]
  people: RolePerson[]
}

const principalKey = (a: RoleAssignmentRow) => `${a.principal_type}:${a.principal_id}`

export function memberKey(member: RoleMember): string {
  const userId = member.user_id || member.user?.id
  return userId ? `user:${userId}` : `membership:${member.id}`
}

const groupMemberKeys = (group: RoleGroup) => [
  ...(group.member_user_ids || []).map(id => `user:${id}`),
  ...(group.member_membership_ids || []).map(id => `membership:${id}`),
]

/** Assignments whose person or group is gone are left out. */
export function resolveRoleHolders(
  roleId: string, assignments: RoleAssignmentRow[], groups: RoleGroup[], members: RoleMember[],
): RoleHolders {
  const byPrincipal = new Map(assignments.filter(a => a.role_id === roleId).map(a => [principalKey(a), a]))
  const roleGroups = groups
    .filter(g => byPrincipal.has(`group:${g.id}`))
    .map(group => ({ group, assignment: byPrincipal.get(`group:${group.id}`)! }))

  const via = new Map<string, RoleGroup[]>()
  for (const { group } of roleGroups) {
    for (const key of groupMemberKeys(group)) via.set(key, [...(via.get(key) || []), group])
  }

  const people: RolePerson[] = []
  for (const member of members) {
    const key = memberKey(member)
    const assignment = byPrincipal.get(key)
    const inherited = via.get(key) || []
    if (!assignment && !inherited.length) continue
    const email = member.user?.email || member.email || ''
    people.push({
      key, email, assignment, via: inherited,
      name: member.user?.name || email,
      pending: key.startsWith('membership:'),
    })
  }
  return { groups: roleGroups, people }
}

/** How many of a group's members hold the role only because of that group. */
export function countRoleOnlyThroughGroup(
  roleId: string, group: RoleGroup, assignments: RoleAssignmentRow[], groups: RoleGroup[],
): number {
  const holders = new Set(assignments.filter(a => a.role_id === roleId).map(principalKey))
  const elsewhere = new Set(groups
    .filter(g => g.id !== group.id && holders.has(`group:${g.id}`))
    .flatMap(groupMemberKeys))
  return groupMemberKeys(group).filter(key => !holders.has(key) && !elsewhere.has(key)).length
}

export function useRoleAssignments(organizationId: string) {
  const base = `/organizations/${organizationId}/role-assignments`

  async function fetchAssignments(query: Record<string, string> = {}): Promise<RoleAssignmentRow[]> {
    const { data, error } = await useMyFetch(base, { query })
    if (error.value) throw error.value
    return (data.value || []) as RoleAssignmentRow[]
  }

  async function assignRole(roleId: string, principalType: RolePrincipalType, principalId: string) {
    const { error } = await useMyFetch(base, {
      method: 'POST',
      body: { role_id: roleId, principal_type: principalType, principal_id: principalId },
    })
    // 409: someone else assigned it meanwhile, which is the state asked for.
    if (error.value && (error.value as any).statusCode !== 409) throw error.value
  }

  async function unassignRole(assignmentId: string) {
    const { error } = await useMyFetch(`${base}/${assignmentId}`, { method: 'DELETE' })
    if (error.value && (error.value as any).statusCode !== 404) throw error.value
  }

  return { fetchAssignments, assignRole, unassignRole }
}
