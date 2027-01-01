interface AgentFolder {
  id: string
  name: string
  parent_id: string | null
  can_query: boolean
}

export interface AgentFolderOption {
  id: string
  name: string
  path: string
  parentPath: string
  ancestors: string[]
}

export function buildAgentFolderOptions<T extends {id: string, name: string, parent_id?: string | null}>(
  folders: T[], selectable: (folder: T) => boolean,
): AgentFolderOption[] {
  const byId = new Map(folders.map(folder => [folder.id, folder]))
  return folders.filter(selectable).map(folder => {
    const path = [folder.name]
    const ancestors = [folder.id]
    let parent = folder.parent_id && byId.get(folder.parent_id)
    while (parent && !ancestors.includes(parent.id)) {
      path.unshift(parent.name)
      ancestors.push(parent.id)
      parent = parent.parent_id && byId.get(parent.parent_id)
    }
    return { id: folder.id, name: folder.name, parentPath: path.slice(0, -1).join(' / '), path: path.join(' / '), ancestors }
  })
}

export async function loadAgentFolderOptions() {
  const { data, error } = await useMyFetch<{folders: AgentFolder[]}>('/folders')
  if (error.value) throw error.value
  const folders = data.value?.folders || []
  return buildAgentFolderOptions(folders, folder => folder.can_query)
}

export function channelScopeValues(agents: string[] = [], folders: string[] = []) {
  return [...folders.map(id => 'folder:' + id), ...agents]
}

export function channelScopePayload(values: string[]) {
  return {
    agent_ids: values.filter(id => !id.startsWith('folder:')),
    agent_folder_ids: values.filter(id => id.startsWith('folder:')).map(id => id.slice(7)),
  }
}

/**
 * Folders in scope through a selected one: {folder id: the nearest selected
 * folder on its path}. A selected folder maps to itself. A folder the user
 * can't query ends the walk, as it does when the backend resolves the scope.
 */
export function coveringFolders(
  selectedIds: readonly string[], folders: readonly AgentFolderOption[],
): Map<string, string> {
  const selected = new Set(selectedIds)
  const visible = new Set(folders.map(folder => folder.id))
  const covering = new Map<string, string>()
  for (const folder of folders) {
    for (const id of folder.ancestors) {
      if (!visible.has(id)) break
      if (selected.has(id)) { covering.set(folder.id, id); break }
    }
  }
  return covering
}

/** How many selected agents and folders sit inside each folder, at any depth. */
export function selectedInsideFolders(
  agents: readonly {folder_id?: string | null}[], selectedIds: readonly string[], folders: readonly AgentFolderOption[],
): Record<string, number> {
  const byId = new Map(folders.map(folder => [folder.id, folder]))
  const counts: Record<string, number> = {}
  const add = (ids: string[] = []) => { for (const id of ids) counts[id] = (counts[id] || 0) + 1 }
  for (const agent of agents) add(byId.get(agent.folder_id || '')?.ancestors)
  for (const id of selectedIds) add(byId.get(id)?.ancestors.slice(1))
  return counts
}

/** "A / B / C / D" → "A / … / D": the closest folder is the part worth keeping. */
export function shortenFolderPath(path: string) {
  const parts = path.split(' / ')
  return parts.length > 3 ? `${parts[0]} / … / ${parts[parts.length - 1]}` : path
}

export function agentsInSelection<T extends {id: string, folder_id?: string | null}>(
  agents: readonly T[], pins: readonly string[], folderIds: readonly string[], folders: readonly AgentFolderOption[],
): T[] {
  if (!folderIds.length && !pins.length) return [...agents]
  const branch = coveringFolders(folderIds, folders)
  return agents.filter(agent => pins.includes(agent.id) || (agent.folder_id && branch.has(agent.folder_id)))
}
