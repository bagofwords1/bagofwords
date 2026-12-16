// Pure pieces of dashboard folders (dashfold01) that the page, its modals
// and the folder page share; tested in tests/unit/dashboardFolders.mjs.

/** The drag payload's type: a dashboard's id, dragged from its card. */
export const DASHBOARD_DRAG_TYPE = 'application/x-bow-dashboard'
/** Also set when the reader owns the dragged dashboard: only then may it go to their root. */
export const OWN_DASHBOARD_DRAG_TYPE = 'application/x-bow-own-dashboard'

export type FolderAction = 'open' | 'openPage' | 'rename' | 'share' | 'move' | 'delete'

/** A folder's menu, in order, from what the server says the reader may do. */
export function folderActions(capabilities: readonly string[] | null | undefined): FolderAction[] {
  const caps = new Set(capabilities ?? [])
  const out: FolderAction[] = ['open', 'openPage']
  if (caps.has('rename')) out.push('rename')
  if (caps.has('share')) out.push('share')
  if (caps.has('move')) out.push('move')
  if (caps.has('delete')) out.push('delete')
  return out
}

/** What the move picker moves. */
export interface MoveItem {
  kind: 'dashboard' | 'folder'
  id: string
  name: string
  // Where it is now: its folder (a dashboard) or its parent (a folder).
  currentFolderId: string | null
  // A dashboard may go back to its owner's top; a folder only by its owner.
  canGoToRoot: boolean
}

export interface TreeEntry {
  id: string
  name: string
  path: Array<{ id: string; name: string }>
  depth: number
}

/**
 * Where something may move to: every folder the reader may add to, less the
 * place it is in now and -- for a folder -- itself and everything below it
 * (the server refuses those too). Sorted by path, as the picker lists them.
 */
export function moveTargets<T extends TreeEntry>(
  entries: readonly T[],
  item: { kind: 'dashboard' | 'folder'; id: string; currentFolderId?: string | null },
  search = '',
): T[] {
  const needle = search.trim().toLocaleLowerCase()
  return entries.filter((entry) => {
    if (entry.id === (item.currentFolderId ?? null)) return false
    if (item.kind === 'folder' && (entry.id === item.id || entry.path.some(p => p.id === item.id))) return false
    if (!needle) return true
    return [...entry.path.map(p => p.name), entry.name].some(n => n.toLocaleLowerCase().includes(needle))
  })
}

/** The path a picker row shows under the folder's name: "Finance › Q4", or ''. */
export function pathLabel(entry: TreeEntry, separator = ' › '): string {
  return entry.path.map(p => p.name).join(separator)
}

/** The folder roles in order, for the share picker. */
export const FOLDER_ROLES = ['view', 'edit', 'manage'] as const

/**
 * Who is added and with what role, from the modal's rows: one per person or
 * group, the owner never (they manage it already).
 */
export function sharesPayload(
  rows: ReadonlyArray<{ type: 'user' | 'group'; id: string; role: string }>,
  ownerId?: string | null,
): Array<{ user_id?: string; group_id?: string; role: 'view' | 'edit' | 'manage' }> {
  const seen = new Set<string>()
  const out: Array<{ user_id?: string; group_id?: string; role: 'view' | 'edit' | 'manage' }> = []
  for (const row of rows) {
    const key = `${row.type}:${row.id}`
    if (seen.has(key) || (row.type === 'user' && row.id === ownerId)) continue
    if (!(FOLDER_ROLES as readonly string[]).includes(row.role)) continue
    seen.add(key)
    out.push(row.type === 'user'
      ? { user_id: row.id, role: row.role as 'view' | 'edit' | 'manage' }
      : { group_id: row.id, role: row.role as 'view' | 'edit' | 'manage' })
  }
  return out
}
