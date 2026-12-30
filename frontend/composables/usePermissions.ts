import { hasInjectionContext, inject, type InjectionKey, type Ref } from 'vue'
export const usePermissions = () => {
  return useState<string[]>('permissions', () => [])
}

export const usePermissionsLoaded = () => {
  return useState<boolean>('permissionsLoaded', () => false)
}

export const useResourcePermissions = () => {
  return useState<Record<string, string[]>>('resourcePermissions', () => ({}))
}

// Mirror of backend ORG_PERM_IMPLIES_RESOURCE in app/core/permission_resolver.py.
// Holding any of these org perms implies the corresponding per-resource perm
// on every resource of that type.
const ORG_PERM_IMPLIES_RESOURCE: Record<string, Record<string, string[]>> = {
  manage_instructions: { data_source: ['manage_instructions'] },
  manage_entities:     { data_source: ['create_entities'] },
  manage_evals:        { data_source: ['manage_evals'] },
  // Org connection-admin: manage every connection's config + create agents on any.
  manage_connections:  { connection: ['manage_connection', 'create_data_sources'] },
  // Org harness-admin: manage and use every harness.
  manage_harnesses:    { harness: ['manage', 'use'] },
  // Org secrets-admin: manage and use every organization secret.
  manage_secrets:      { secret: ['manage', 'use'] },
}

// Mirror of backend ORG_PERM_IMPLIES_ORG in app/core/permission_resolver.py.
// The resolver already closes the set server-side, so this is belt-and-braces
// for any path that reads a role's raw permission list (e.g. the role editor
// preview) rather than a resolved one.
const ORG_PERM_IMPLIES_ORG: Record<string, string[]> = {
  run_custom_code: ['view_code'],
  // The org connection admin can create connections too.
  manage_connections: ['create_connections'],
  manage_harnesses: ['create_harnesses'],
  manage_secrets: ['create_secrets'],
}

const isImpliedByOrgPerm = (
  orgPerms: string[],
  resourceType: string,
  permission: string,
): boolean => {
  for (const orgPerm of orgPerms) {
    const implied = ORG_PERM_IMPLIES_RESOURCE[orgPerm]?.[resourceType]
    if (implied && implied.includes(permission)) return true
  }
  return false
}

// Mirror of backend RESOURCE_PERM_IMPLIES in app/core/permission_resolver.py.
// A `manage` grant on a resource is a superset implying the per-resource
// management permissions — so an agent owner/manager sees the same edit
// affordances (instructions, entities, evals, members) the backend allows.
const RESOURCE_PERM_IMPLIES: Record<string, Record<string, string[]>> = {
  harness: {
    manage: ['use'],
  },
  secret: {
    manage: ['use'],
  },
  data_source: {
    manage: ['manage_instructions', 'create_entities', 'manage_evals', 'train_models', 'manage_models', 'manage_members', 'view', 'view_schema'],
  },
  connection: {
    // Managing all agents on a connection includes being able to create them.
    manage_data_sources: ['create_data_sources'],
  },
  llm_provider: {
    // A provider manager manages that provider and its models (not org-wide
    // LLM settings): the LLM page opens for them, scoped to their providers.
    manage: ['manage_llm'],
  },
}

const isImpliedByGrant = (
  grantedPerms: string[],
  resourceType: string,
  permission: string,
): boolean => {
  const byPerm = RESOURCE_PERM_IMPLIES[resourceType]
  if (!byPerm) return false
  for (const held of grantedPerms) {
    if (byPerm[held]?.includes(permission)) return true
  }
  return false
}

// Check org-level or resource-level permissions
// Org-level:      useCan('view_reports')
// Resource-level: useCan('query', { type: 'data_source', id: '<uuid>' })
export const useCan = (permission: string, resource?: { type: string; id: string }) => {
  const permissions = usePermissions()
  const permissionsLoaded = usePermissionsLoaded()

  if (!permissionsLoaded.value) return false

  // full_admin_access bypasses all checks
  if (permissions.value.includes('full_admin_access')) return true

  if (!resource) {
    // Org-level check, closed over the org→org implication map.
    if (permissions.value.includes(permission)) return true
    return permissions.value.some(
      (held) => ORG_PERM_IMPLIES_ORG[held]?.includes(permission),
    )
  }

  // Resource-level check (with org-perm implication tier)
  if (isImpliedByOrgPerm(permissions.value, resource.type, permission)) return true

  const resourcePerms = useResourcePermissions()
  const key = `${resource.type}:${resource.id}`
  const granted = resourcePerms.value[key]
  if (!granted) return false
  // Superset grant (e.g. `manage`) implies the management sub-permissions.
  if (isImpliedByGrant(granted, resource.type, permission)) return true
  return granted.includes(permission)
}

// Org permissions that grant the org-wide monitoring console — mirrors
// CONSOLE_ADMIN_PERMISSIONS in app/core/console_access.py.
export const useHasOrgWideConsole = () =>
  useCan('manage_settings') || useCan('manage_connections')

// Who can open the monitoring console. Org admins get the org-wide view, and
// anyone who manages at least one agent gets the same console scoped to the
// agents they manage. Kept here so the sidebar entry, the tab strip and the
// page guards can't drift apart.
export const useCanAccessMonitoring = () =>
  useHasOrgWideConsole() || useCanAny('manage', 'data_source')

// Who can open the agent trace ("debugger") for ONE report — the bug icon on an
// assistant message, and the same drill-down reached from a build or an
// instruction suggestion.
//
// Mirrors ConsoleScope.assert_report_visible in app/core/console_access.py:
// org admins see every report; an agent manager sees a report only when EVERY
// agent it draws on is one they manage, because a trace replays the whole
// conversation (generated SQL, tool arguments, results) and nothing below the
// report carries agent attribution. A report with no agent at all is org-admin
// only, matching the backend's `not rows` branch — so an empty/unknown list
// fails closed here rather than reading as "nothing to check".
//
// Accepts the hydrated `report.data_sources` objects or plain ids.
// Usage: useCanViewReportTrace(report.value?.data_sources)
export const useCanViewReportTrace = (
  dataSources?: Array<string | { id?: string | null }> | null,
) => {
  if (useHasOrgWideConsole()) return true
  if (!Array.isArray(dataSources)) return false
  const ids = [...new Set(dataSources
    .map((item) => typeof item === 'string' ? item : item?.id)
    .filter((id): id is string => typeof id === 'string' && id.length > 0))]
  if (ids.length === 0) return false
  return ids.every((id) => useCan('manage', { type: 'data_source', id }))
}

// ALL-of check: does the user hold `permission` on EVERY resource id in the
// list? Mirrors the backend's ALL-attached-agents rule for editing a shared
// instruction (check_resource_permissions fails on the first miss). Ported
// from PR #732.
//
// Empty list => the instruction is GLOBAL (attached to no agent), which stays
// an org-level capability: require org-level `permission` (full_admin_access
// bypasses everywhere via useCan).
// Usage: useCanAll('manage_instructions', 'data_source', instruction.data_sources.map(d => d.id))
export const useCanAll = (permission: string, resourceType: string, ids: string[]) => {
  const permissions = usePermissions()
  const permissionsLoaded = usePermissionsLoaded()

  if (!permissionsLoaded.value) return false
  if (permissions.value.includes('full_admin_access')) return true

  // Global (no attached resources): org-level permission only.
  if (!ids || ids.length === 0) return permissions.value.includes(permission)

  // Every attached resource must be individually manageable.
  return ids.every((id) => useCan(permission, { type: resourceType, id }))
}

type InstructionPermissionTarget = {
  can_manage_scope?: boolean | null
  data_sources?: Array<string | { id?: string | null }> | null
  data_source_ids?: string[] | null
}

// Authority over one instruction mirrors the backend's
// _require_instruction_authority rule exactly:
//   - attached instruction: manage_instructions on EVERY attached agent
//   - global instruction: org-level manage_instructions
//
// Callers must pass a detail object that explicitly carries one of the scope
// fields. Missing scope data fails closed instead of being mistaken for an
// empty (global) scope while an instruction fetch is still in flight.
export const useCanManageInstruction = (
  instruction?: InstructionPermissionTarget | null,
) => {
  if (!instruction) return false
  if (typeof instruction.can_manage_scope === "boolean") return instruction.can_manage_scope

  const hasDataSources = Array.isArray(instruction.data_sources)
  const hasDataSourceIds = Array.isArray(instruction.data_source_ids)
  if (!hasDataSources && !hasDataSourceIds) return false

  // Some responses expose hydrated objects, others expose raw ids, and a few
  // expose both. Union both representations so an empty hydrated list can
  // never mask non-empty raw scope ids.
  const rawIds: Array<string | { id?: string | null }> = [
    ...(hasDataSources ? instruction.data_sources! : []),
    ...(hasDataSourceIds ? instruction.data_source_ids! : []),
  ]
  const ids = [...new Set(rawIds
    .map((item) => typeof item === 'string' ? item : item?.id)
    .filter((id): id is string => typeof id === 'string' && id.length > 0))]

  return useCanAll('manage_instructions', 'data_source', ids)
}

// Two-tier OR check: org-level permission OR has it on ANY resource of given type.
// Use this for UI decisions like "show Create vs Suggest" where the user might
// have the permission scoped to specific data sources rather than org-wide.
// Usage: useCanAny('manage_instructions', 'data_source')
export const useCanAny = (permission: string, resourceType?: string) => {
  const permissions = usePermissions()
  const permissionsLoaded = usePermissionsLoaded()
  const resourcePerms = useResourcePermissions()

  if (!permissionsLoaded.value) return false
  if (permissions.value.includes('full_admin_access')) return true
  if (permissions.value.includes(permission)) return true

  if (!resourceType) return false

  // Implied by an admin org perm on this resource type
  if (isImpliedByOrgPerm(permissions.value, resourceType, permission)) return true

  // Check if ANY resource grant of this type includes the permission
  // (directly or via a superset grant like `manage`).
  for (const [key, perms] of Object.entries(resourcePerms.value)) {
    if (!key.startsWith(`${resourceType}:`)) continue
    if (perms.includes(permission) || isImpliedByGrant(perms, resourceType, permission)) {
      return true
    }
  }
  return false
}

// Generated code (SQL/Python) visibility. The backend redacts `code` out of
// every payload for a user without `view_code`, so these only decide whether to
// render the affordance — they are never the boundary.
//
// Returned as computeds, matching the convention elsewhere: `useCan` reads
// permission state that loads asynchronously, so a value captured once in
// `<script setup>` would be stuck at whatever it was before whoami resolved.
// The Harnesses page: anyone who may create harnesses, plus anyone who manages
// at least one (a `manage` grant on a harness). Keep in step with the page's
// route guard in pages/harnesses/*.vue.
export const useCanAccessHarnesses = () => useCan('create_harnesses') || useCanAny('manage', 'harness')

// The organization Secrets page: anyone who may create organization secrets,
// plus anyone who manages at least one. Keep in step with the page's route
// guard in pages/settings/secrets/*.vue. Personal secrets need neither: they
// live in the profile.
export const useCanAccessSecrets = () => useCan('create_secrets') || useCanAny('manage', 'secret')

// A page showing content under someone else's rules (a shared conversation, whose
// viewer may have no session) provides the server's own decision, which replaces
// the viewer's role in their active org.
export const CODE_VISIBILITY: InjectionKey<Ref<boolean>> = Symbol('code-visibility')

export const useCanViewCode = () => {
  const provided = hasInjectionContext() ? inject(CODE_VISIBILITY, null) : null
  return computed(() => (provided ? provided.value : useCan('view_code')))
}

// Editing and executing caller-supplied code. Enforced server-side on the
// query run/preview routes; `run_custom_code` implies `view_code`.
export const useCanRunCustomCode = () => computed(() => useCan('run_custom_code'))

// What a result card's Edit means, set by its host. 'edit' opens the query
// itself. 'copy' offers to open its code as a new saved query instead: the
// run trace shows runs of reports the viewer may not read (an agent manager
// in monitoring), where the query routes 404. 'none' hides it (the host does
// not know yet). Not provided = 'edit'.
export type QueryEditMode = 'edit' | 'copy' | 'none'
export const QUERY_EDIT_MODE: InjectionKey<Ref<QueryEditMode>> = Symbol('bowQueryEditMode')

// Training chat is shared by instruction editors, trainers and model managers.
// Individual actions are separately authorized for every participating agent.
export const canEnterTraining = (agents: string[], folders: string[] = [], models = false) => {
  const grants = models ? ['manage_instructions', 'train_models', 'manage_models'] : ['manage_instructions']
  const allowed = (type: string, id: string) => grants.some(perm => useCan(perm, { type, id }))
  if (!folders.length && !agents.length)
    return grants.some(perm => useCanAny(perm, 'data_source') || useCanAny(perm, 'folder'))
  return folders.every(id => allowed('folder', id)) && agents.every(id => allowed('data_source', id))
}
