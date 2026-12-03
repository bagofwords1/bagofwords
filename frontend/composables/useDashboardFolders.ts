// Dashboard folders (dashfold01): the API the dashboards page, the folder
// page (/f/{id}) and the launcher share. The rules are the server's
// (backend/app/services/dashboard_folders.py); this only calls it.

export type FolderRole = 'view' | 'edit' | 'manage'

export interface DashboardFolder {
  id: string
  name: string
  description?: string | null
  parent_id?: string | null
  role: FolderRole | null
  is_owner: boolean
  owner?: { id: string; name?: string | null } | null
  limited_access: boolean
  // Inside another folder (seen or not): limited access applies.
  nested?: boolean
  shared: boolean
  // view, add, create_folder, rename, share, move, delete, limit_access, transfer
  capabilities: string[]
  counts: { folders: number; dashboards: number }
  breadcrumbs?: Array<{ id: string; name: string; can_add?: boolean }>
  root?: 'my' | 'shared'
}

export interface FolderPrincipal {
  type: 'user' | 'group'
  id: string
  name?: string | null
  email?: string | null
  role: FolderRole
  from_folder?: { id: string; name?: string | null }
}

export interface FolderSharing {
  folder_id: string
  owner: { id: string; name?: string | null; email?: string | null }
  limited_access: boolean
  shares: FolderPrincipal[]
  inherited: FolderPrincipal[]
  people_count: number
  can_manage: boolean
  // General access: 'view' = every member of the organization may view it.
  org_access: 'none' | 'view'
  // The folder above it that is open to the organization, if any.
  org_access_from?: { id: string; name?: string | null } | null
}

export interface FolderTreeEntry {
  id: string
  name: string
  role: FolderRole
  parent_id?: string | null
  path: Array<{ id: string; name: string }>
  is_owner: boolean
  depth: number
}

export interface FolderAudience {
  people_count: number
  new_people_count: number
  groups: string[]
  creator_data: boolean
}

/** The API error's typed code, if any (AppError: {error_code, params}). */
export function folderErrorCode(error: any): string | null {
  const data = error?.data ?? error?.value?.data ?? error
  return data?.error_code ?? data?.detail?.error_code ?? null
}

export function folderErrorParams(error: any): Record<string, any> {
  const data = error?.data ?? error?.value?.data ?? error
  return data?.params ?? {}
}

async function call<T>(url: string, opts: Record<string, any> = {}): Promise<T> {
  const { data, error } = await useMyFetch(url, opts)
  if (error.value) throw error.value
  return data.value as T
}

const enc = encodeURIComponent

export const useDashboardFolders = () => ({
  list: (opts: { parentId?: string | null; scope?: 'my' | 'shared' } = {}) =>
    call<{ folders: DashboardFolder[] }>('/dashboard-folders', {
      method: 'GET',
      query: { ...(opts.parentId ? { parent_id: opts.parentId } : {}), scope: opts.scope ?? 'my' },
    }),
  tree: () => call<{ folders: FolderTreeEntry[] }>('/dashboard-folders/tree', { method: 'GET' }),
  get: (id: string) => call<DashboardFolder>(`/dashboard-folders/${enc(id)}`, { method: 'GET' }),
  items: (id: string, page = 1) =>
    call<{ folder: DashboardFolder; folders: DashboardFolder[]; dashboards: any[]; meta: any }>(
      `/dashboard-folders/${enc(id)}/items`, { method: 'GET', query: { page } }),
  create: (body: { name: string; parent_id?: string | null; description?: string | null }) =>
    call<DashboardFolder>('/dashboard-folders', { method: 'POST', body }),
  update: (id: string, body: { name?: string; description?: string | null }) =>
    call<DashboardFolder>(`/dashboard-folders/${enc(id)}`, { method: 'PATCH', body }),
  moveFolder: (id: string, parentId: string | null, confirmAudience = false) =>
    call<DashboardFolder>(`/dashboard-folders/${enc(id)}/parent`, {
      method: 'PUT', body: { parent_id: parentId, confirm_audience: confirmAudience },
    }),
  remove: (id: string) =>
    call<{ deleted_folders: number; returned_dashboards: number }>(`/dashboard-folders/${enc(id)}`, { method: 'DELETE' }),
  sharing: (id: string) => call<FolderSharing>(`/dashboard-folders/${enc(id)}/shares`, { method: 'GET' }),
  setShares: (id: string, shares: Array<{ user_id?: string; group_id?: string; role: FolderRole }>, confirmAudience = false) =>
    call<FolderSharing>(`/dashboard-folders/${enc(id)}/shares`, { method: 'PUT', body: { shares, confirm_audience: confirmAudience } }),
  setLimited: (id: string, limited: boolean, confirmAudience = false) =>
    call<FolderSharing>(`/dashboard-folders/${enc(id)}/inheritance`, {
      method: 'PUT', body: { limited_access: limited, confirm_audience: confirmAudience },
    }),
  setOrgAccess: (id: string, orgAccess: 'none' | 'view', confirmAudience = false) =>
    call<FolderSharing>(`/dashboard-folders/${enc(id)}/org-access`, {
      method: 'PUT', body: { org_access: orgAccess, confirm_audience: confirmAudience },
    }),
  transfer: (id: string, userId: string, confirmAudience = false) =>
    call<DashboardFolder>(`/dashboard-folders/${enc(id)}/owner`, {
      method: 'PUT', body: { user_id: userId, confirm_audience: confirmAudience },
    }),
  audience: (id: string, opts: { artifactId?: string; fromFolderId?: string } = {}) =>
    call<FolderAudience>(`/dashboard-folders/${enc(id)}/audience`, {
      method: 'GET',
      query: {
        ...(opts.artifactId ? { artifact_id: opts.artifactId } : {}),
        ...(opts.fromFolderId ? { from_folder_id: opts.fromFolderId } : {}),
      },
    }),
  requestAccess: (id: string, note?: string) =>
    call<{ requested: boolean }>(`/dashboard-folders/${enc(id)}/access-requests`, { method: 'POST', body: { note: note || null } }),
  moveDashboard: (artifactId: string, folderId: string | null, confirmAudience = false) =>
    call<{ id: string; folder_id: string | null }>(`/artifacts/${enc(artifactId)}/folder`, {
      method: 'PUT', body: { folder_id: folderId, confirm_audience: confirmAudience },
    }),
})
