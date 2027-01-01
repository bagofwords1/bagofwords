<template>
  <!-- Drop handling lives on the section: each row names the folder a drop on
       it lands in (data-drop-folder; "" = organization root). A folder's whole
       block — header, knowledge and child rows — is one drop zone, like
       instruction folders, so a drop doesn't have to hit the 32px header. -->
  <section :aria-label="$t('agentsPage.agentsSection')" class="space-y-0.5"
    @dragover="hoverRow" @dragleave="leaveDestination" @drop="dropRow">
    <!-- The root target pins to the top of the tree while an agent drags, so it
         stays reachable from anywhere in a long list. data-drag-sticky (always
         on) tells the tree's edge auto-scroll not to scroll while the pointer
         is on this header — it is a drop target, not the scroll band. -->
    <div :class="pinHeader && 'sticky top-0 z-10 bg-surface'" data-drag-sticky>
      <div data-drop-folder="" class="flex min-h-7 items-center gap-2 rounded-md px-2" :class="dropTarget === null && treeDropTarget">
        <span class="grow text-2xs font-semibold uppercase tracking-wider text-ink-muted">{{ $t('agentsPage.agentsSection') }}</span>
        <slot name="header" />
        <UButton v-if="canCreate" size="2xs" color="gray" variant="ghost" icon="i-heroicons-folder-plus"
          :title="$t('agentsPage.tipNewFolder')" :aria-label="$t('agentsPage.tipNewFolder')" @click="emit('create', null)" />
      </div>
    </div>
    <div v-if="loading || !foldersLoaded" class="flex h-8 items-center gap-2 px-2 text-sm text-ink-muted">
      <Spinner class="size-3.5" />{{ $t('agentsPage.loading') }}
    </div>
    <div v-for="row in rows" :key="row.key" :data-drop-folder="dropFolderOf(row)" :style="{ paddingInlineStart: Math.min(row.depth, 8) * 14 + 'px' }">
      <slot v-if="row.kind === 'agent'" name="agent" :agent="row.agent" />
      <template v-else-if="row.kind === 'folder'">
      <div class="group flex h-8 min-w-0 items-center gap-1.5 rounded-md pe-2 ps-1.5 text-sm" :data-drop-folder="row.folder.id" data-drop-header
        :class="dropTarget === row.folder.id ? treeDropTarget : activeFolder === row.folder.id ? 'bg-gray-100 dark:bg-gray-800 text-gray-900 dark:text-white' : 'text-gray-600 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-800/70'">
        <button type="button" class="flex h-full shrink-0 items-center" :aria-label="row.folder.name"
          :aria-expanded="expanded.has(row.folder.id)" @click="toggle(row.folder.id)">
          <UIcon name="i-heroicons-chevron-right" class="size-3 text-ink-muted transition-transform"
            :class="expanded.has(row.folder.id) ? 'rtl-own-transform rotate-90' : 'rtl:rotate-180'" />
        </button>
        <button type="button" class="flex h-full min-w-0 flex-1 items-center gap-1.5 text-start" :title="row.folder.name" @click="open(row.folder.id)">
          <UIcon :name="expanded.has(row.folder.id) ? 'i-heroicons-folder-open' : 'i-heroicons-folder'" class="size-4 shrink-0 text-ink-muted" />
          <span class="truncate bidi-label" dir="auto">{{ row.folder.name }}</span>
          <UIcon v-if="row.folder.limited_access" name="i-heroicons-lock-closed" class="size-3 shrink-0" :aria-label="$t('sharedFolders.limit')" />
          <UIcon v-if="row.folder.is_public" name="i-heroicons-globe-alt" class="size-3 shrink-0" :aria-label="$t('sharedFolders.public')" />
        </button>
        <div v-if="row.folder.can_manage" class="flex shrink-0 items-center opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 [@media(hover:none)]:opacity-100">
          <UButton size="2xs" variant="ghost" color="gray" icon="i-heroicons-folder-plus" :aria-label="$t('agentsPage.tipNewSubfolder')" :title="$t('agentsPage.tipNewSubfolder')" @click="emit('create', row.folder.id)" />
          <UButton size="2xs" variant="ghost" color="gray" icon="i-heroicons-pencil" :aria-label="$t('sharedFolders.edit')" :title="$t('sharedFolders.edit')" @click="editItem('folder', row.folder.id, row.folder.name)" />
          <UButton size="2xs" variant="ghost" color="gray" icon="i-heroicons-user-plus" :aria-label="$t('sharedFolders.share')" :title="$t('sharedFolders.share')" @click="openShare('folder', row.folder.id)" />
        </div>
      </div>
      <FolderKnowledgeTree v-if="expanded.has(row.folder.id)" :folder="row.folder" :revision="knowledgeRevision" @pick="(kind, item) => emit('knowledge', row.folder.id, kind, item)" @add="kind => kind === 'files' ? emit('uploadFiles', row.folder.id) : emit('createInstruction', row.folder.id)" />
      </template>
      <div v-else class="ps-5 py-1 text-2xs italic text-ink-muted">{{ $t('agentsPage.dirEmpty') }}</div>
    </div>
    <UModal v-model="editing" :ui="{ width: 'sm:max-w-md' }">
      <div v-if="item" class="flex max-h-[85dvh] flex-col">
        <header class="flex items-start justify-between gap-3 border-b border-line px-5 py-4">
          <div class="min-w-0">
            <h2 class="text-base font-semibold text-ink">{{ $t('sharedFolders.edit') }}</h2>
            <p class="truncate text-sm text-ink-muted" :title="item.name">{{ item.name }}</p>
          </div>
          <UButton icon="i-heroicons-x-mark" variant="ghost" color="gray" :aria-label="$t('common.close')" @click="editing = false" />
        </header>
        <div class="min-h-0 space-y-5 overflow-y-auto px-5 py-4">
          <form v-if="item.kind === 'folder'" class="space-y-2" @submit.prevent="rename">
            <label for="folder-name" class="text-sm font-medium">{{ $t('sharedFolders.name') }}</label>
            <div class="flex items-center gap-2">
              <UInput id="folder-name" v-model="editName" class="min-w-0 flex-1" required maxlength="160" />
              <UButton type="submit" color="blue" :disabled="!editName.trim() || editName.trim() === item.name">{{ $t('sharedFolders.rename') }}</UButton>
            </div>
          </form>
          <UButton v-if="canMoveFolder" variant="ghost" color="gray" icon="i-heroicons-folder-arrow-down"
            @click="beginMove()">{{ $t('sharedFolders.moveFolder') }}</UButton>
        </div>
        <footer class="flex items-center justify-between border-t border-line px-5 py-3">
          <UButton color="blue" @click="editing = false">{{ $t('dashboardCollab.share.done') }}</UButton>
        </footer>
      </div>
    </UModal>
    <UModal v-model="moving" :prevent-close="busy" :ui="{ width: 'sm:max-w-md' }">
      <div v-if="item" class="space-y-4 p-5">
        <h2 class="break-words text-sm font-semibold">{{ $t('sharedFolders.moveNamed', {name: item.name}) }}</h2>
        <dl class="grid grid-cols-[auto_minmax(0,1fr)] items-baseline gap-x-4 gap-y-2 text-sm">
          <dt class="text-ink-muted">{{ $t('sharedFolders.from') }}</dt>
          <dd class="break-words">{{ folderPath(originalDestination) }}</dd>
          <dt><label for="move-target" class="text-ink-muted">{{ $t('sharedFolders.to') }}</label></dt>
          <dd>
            <select id="move-target" v-model="destination" :disabled="busy" class="w-full rounded-md border border-line bg-surface px-2 py-1.5 text-sm">
              <option disabled :value="null">{{ $t('sharedFolders.chooseDestination') }}</option>
              <option v-for="target in destinations" :key="target.id" :value="target.id">{{ target.label }}</option>
            </select>
            <p v-if="destination !== null" class="mt-1 break-words text-xs text-ink-muted sm:hidden">{{ folderPath(destination) }}</p>
          </dd>
        </dl>
        <div v-if="destination !== null" aria-live="polite" class="rounded-md bg-surface-muted p-3 text-xs">
          <p class="font-medium">{{ $t('sharedFolders.parentAccess') }}</p>
          <p v-if="previewError" role="alert" class="mt-1 text-red-600">{{ previewError }}
            <button class="underline" @click="loadPreview">{{ $t('changelog.retry') }}</button>
          </p>
          <p v-else-if="!preview" class="mt-1 text-ink-muted">{{ $t('agentsPage.loading') }}</p>
          <template v-else>
            <p v-if="!preview.audience_hidden && !preview.changes.length" class="mt-1">{{ $t('sharedFolders.sameParentAccess') }}</p>
            <ul v-else-if="preview.changes.length" class="mt-1 max-h-40 space-y-1 overflow-y-auto">
              <li v-for="(change, i) in preview.changes" :key="i" class="break-words" :class="change.everyone ? 'flex items-center gap-1 font-medium' : ''" :data-testid="change.everyone ? 'move-preview-everyone' : undefined"><UIcon v-if="change.everyone" name="i-heroicons-globe-alt" class="size-3.5 shrink-0" />{{ change.everyone ? $t('agentAccess.everyone') : change.principal }} · {{ accessLabel(change.from) }} → {{ accessLabel(change.to) }}</li>
            </ul>
            <p class="mt-1 text-ink-muted">{{ $t('sharedFolders.directUnchanged') }}</p>
          </template>
        </div>
        <footer class="flex justify-end gap-2">
          <UButton color="gray" variant="ghost" :disabled="busy" @click="moving = false">{{ $t('common.cancel') }}</UButton>
          <UButton color="blue" :disabled="!preview || !destinationEligible" :loading="busy" @click="confirmMove">{{ $t(item.kind === 'agent' ? 'sharedFolders.moveAgent' : 'sharedFolders.moveFolder') }}</UButton>
        </footer>
      </div>
    </UModal>
    <AccessShareModal :target="shareTarget" :prefill="sharePrefill" @close="sharing = null" @changed="shareChanged" @inspect="inspectSource" />
  </section>
</template>

<script setup lang="ts">
import { treeDropTarget } from '~/utils/treeDragStyles'
import type { ShareTarget } from '~/utils/accessShare'
import AccessShareModal from './AccessShareModal.vue'

type Folder = { id: string, parent_id: string | null, name: string, limited_access: boolean, is_public?: boolean, public_via?: {id: string, name: string} | null, can_manage: boolean, can_move_from_folder: boolean, can_query: boolean, capabilities: string[] }
const props = defineProps<{ agents: DragAgent[], knowledgeRevision: number, loading: boolean, showAll?: boolean, canLeave?: () => boolean, activeFolder?: string | null, activeAgent?: string | null }>()
const emit = defineEmits<{ knowledge: [folderId:string, kind:'instructions'|'evals'|'files', item?:{id:string,name:string}], select: [id: string | null], create: [parentId: string | null], createInstruction: [folderId: string], uploadFiles: [folderId: string], changed: [] }>()
const foldersLoaded = ref(false), foldersFailed = ref(false)
const expanded = ref(new Set<string>())
const folders = ref<Folder[]>([])
const selected = ref<string | null>(null)
const current = computed(() => folders.value.find(f => f.id === selected.value))
const canCreate = ref(false)
const busy = ref(false)
const toast = useToast()

function open(id: string | null) {
  if (props.canLeave && !props.canLeave()) return
  selected.value = id
  expandPath(id ? foldersById.value.get(id)?.parent_id : null)
  emit('select', id)
}
async function load() {
  const { data, error } = await useMyFetch<{ folders: Folder[], can_create: boolean }>('/folders', { query: { show_all: !!props.showAll } })
  folders.value = data.value?.folders || []
  canCreate.value = !!data.value?.can_create
  foldersLoaded.value = true
  foldersFailed.value = !!error.value
  if (selected.value && !current.value) open(null)
}
// The Share window reads the live folder or agent, so a change shows at once.
const sharing = ref<{kind: 'folder' | 'agent', id: string} | null>(null), sharePrefill = ref('')
const shareTarget = computed<ShareTarget | null>(() => {
  if (!sharing.value) return null
  const {kind, id} = sharing.value
  if (kind === 'folder') {
    const folder = foldersById.value.get(id)
    return folder?.can_manage ? {kind, id, name: folder.name, isPublic: !!folder.is_public, publicVia: folder.public_via?.name,
      parented: !!folder.parent_id, limited: folder.limited_access} : null
  }
  const agent = props.agents.find(a => a.id === id), home = foldersById.value.get(agent?.folder_id || '')
  return agent ? {kind, id, name: agent.name, isPublic: !!agent.is_public, parented: !!home, limited: !!agent.limited_access,
    publicVia: agent.limited_access ? undefined : home?.is_public ? home.name : home?.public_via?.name} : null
})
function openShare(kind: 'folder' | 'agent', id: string, prefill = '') {
  sharePrefill.value = prefill
  sharing.value = {kind, id}
}
function inspectSource(id: string) {
  if (foldersById.value.get(id)?.can_manage) openShare('folder', id)
}
async function shareChanged() {
  await load()
  accessRevision.value++
  if (sharing.value?.kind === 'agent') emit('changed')
}
async function save(path: string, method: 'POST' | 'PUT' | 'PATCH' | 'DELETE', body?: object) {
  busy.value = true
  try {
    const { error } = await useMyFetch(path, { method, body })
    if (error.value) {
      toast.add({ title: error.value.data?.detail || error.value.message, color: 'red' })
      return false
    }
    await load()
    accessRevision.value++
    return true
  } finally { busy.value = false }
}
async function folderCreated(parentId: string | null) {
  await load()
  expandPath(parentId)
}
const editing = ref(false), editName = ref('')
const moving = ref(false)
const destination = ref<string | null>(null)
const previewError = ref('')
const item = ref<{kind: 'agent' | 'folder', id: string, name: string} | null>(null)
type MovePreview = {audience_hidden: boolean, audience_version: string, changes: {principal: string | null, everyone?: boolean, from?:string, to?:string}[]}
const preview = ref<MovePreview | null>(null)
const originalDestination = ref('')
const foldersById = computed(() => new Map(folders.value.map(f => [f.id, f])))
const managedFolders = computed(() => folders.value.filter(f => f.can_manage))
function folderPath(id: string) {
  const names: string[] = []
  let folder = foldersById.value.get(id)
  while (folder) {
    names.unshift(folder.name)
    folder = foldersById.value.get(folder.parent_id || '')
  }
  return names.join(' / ') || t('sharedFolders.root')
}
function isDescendantOrSelf(id: string, ancestor: string) {
  let folder = foldersById.value.get(id)
  while (folder) {
    if (folder.id === ancestor) return true
    folder = foldersById.value.get(folder.parent_id || '')
  }
  return false
}
const destinations = computed(() => {
  const current = item.value
  if (!current) return []
  const options = managedFolders.value.filter(f => f.id !== originalDestination.value
    && (current.kind !== 'folder' || !isDescendantOrSelf(f.id, current.id)))
    .map(f => ({id: f.id, label: folderPath(f.id)}))
  if (originalDestination.value && (current.kind === 'agent' || canCreate.value)) options.unshift({id: '', label: t('sharedFolders.root')})
  return options
})
const destinationEligible = computed(() => destinations.value.some(target => target.id === destination.value))
const canMoveFolder = computed(() => item.value?.kind === 'folder' && foldersById.value.get(item.value.id)?.can_move_from_folder && destinations.value.length > 0)
function editItem(kind: 'folder', id: string, name: string) {
  item.value = {kind, id, name}
  editName.value = name
  originalDestination.value = foldersById.value.get(id)?.parent_id || ''
  editing.value = true
}
function beginMove(target: string | null = null) {
  editing.value = false
  destination.value = target
  moving.value = true
}
function moveAgent(id: string, target: string | null = null) {
  const agent = props.agents.find(a => a.id === id)
  if (!agent || !canDrag(agent)) return
  item.value = {kind: 'agent', id, name: agent.name}
  originalDestination.value = agent.folder_id || ''
  beginMove(target)
}
async function rename() {
  if (item.value && await save(`/folders/${item.value.id}`, 'PATCH', {name:editName.value})) editing.value = false
}
const accessRevision = ref(0)
function moveFolder(id: string) {
  const folder = foldersById.value.get(id)
  if (!folder) return
  editItem('folder', id, folder.name)
  beginMove()
}
async function afterDelete() {
  open(null)
  await load()
  emit('changed')
}
const { t } = useI18n()
const accessLabel = (role?: string) => role ? t('sharedFolders.' + role.toLowerCase()) : '—'
let previewRequest = 0
async function loadPreview() {
  const request = ++previewRequest
  preview.value = null
  previewError.value = ''
  if (!moving.value || !item.value || !destinationEligible.value) return
  const path = `/folders/items/${item.value.kind}/${item.value.id}/placement`
  const {data, error} = await useMyFetch<MovePreview>(path, {method:'PUT', body:{parent_id: destination.value || null, preview:true}})
  if (request !== previewRequest) return
  if (error.value) previewError.value = error.value.data?.detail || error.value.message
  else preview.value = data.value
}
watch([moving, destination, destinationEligible], loadPreview, {flush: 'sync'})
async function confirmMove() {
  if (!preview.value || !destinationEligible.value || !item.value || busy.value) return
  const path = `/folders/items/${item.value.kind}/${item.value.id}/placement`
  const parent_id = destination.value || null
  if (await save(path, 'PUT', {parent_id, audience_version: preview.value.audience_version})) {
    moving.value = false
    expandPath(parent_id)
    emit('changed')
  } else await loadPreview()
}
type DragAgent = {[key: string]: any, id: string, name: string, folder_id?: string | null, limited_access?: boolean}
const dragged = ref<DragAgent | null>(null)
const dropTarget = ref<string | null>()
// Pin the root header only after dragstart has returned: a layout change
// inside the drag-initiation sequence can make Chromium abort the drag (see
// the NOTE on drag state in KnowledgeExplorer).
const pinHeader = ref(false)
let pinFrame = 0
let browseTimer: ReturnType<typeof setTimeout> | undefined
let hoveringHeader = false
function clearHover() {
  clearTimeout(browseTimer)
  dropTarget.value = undefined
  hoveringHeader = false
}
function leaveDestination(event: DragEvent) {
  if (!(event.relatedTarget instanceof Node) || !(event.currentTarget as Node).contains(event.relatedTarget)) clearHover()
}
function toggle(id: string) {
  if (expanded.value.has(id)) expanded.value.delete(id)
  else expanded.value.add(id)
}
function expandPath(id?: string | null) {
  while (id) {
    expanded.value.add(id)
    id = foldersById.value.get(id)?.parent_id
  }
}
watch(
  () => [foldersLoaded.value, props.agents.find(agent => agent.id === props.activeAgent)?.folder_id] as const,
  ([loaded, folderId]) => { if (loaded) expandPath(folderId) },
  { immediate: true },
)
type TreeRow = { key: string, depth: number } & (
  { kind: 'folder', folder: Folder } | { kind: 'agent', agent: DragAgent } | { kind: 'empty', parent: string }
)
// The folder a drop on this row lands in ("" = organization root): a folder's
// own header, and every row listed under a folder, all target that folder.
function dropFolderOf(row: TreeRow) {
  if (row.kind === 'folder') return row.folder.id
  if (row.kind === 'empty') return row.parent
  const parent = row.agent.folder_id
  return parent && foldersById.value.has(parent) ? parent : ''
}
const rows = computed(() => {
  if (!foldersLoaded.value) return []
  const children = new Map<string | null, TreeRow[]>()
  function append(parent: string | null | undefined, row: TreeRow) {
    const id = parent && foldersById.value.has(parent) ? parent : null
    if (!children.has(id)) children.set(id, [])
    children.get(id)!.push(row)
  }
  for (const folder of folders.value) append(folder.parent_id, {kind: 'folder', folder, key: 'folder:' + folder.id, depth: 0})
  for (const agent of props.agents) append(agent.folder_id, {kind: 'agent', agent, key: 'agent:' + agent.id, depth: 0})
  const visible: TreeRow[] = []
  function visit(parent: string | null, depth: number) {
    const entries = children.get(parent) || []
    if (parent && !entries.length && !props.loading && !foldersById.value.get(parent)?.can_query && !foldersById.value.get(parent)?.capabilities.length) visible.push({kind: 'empty', parent, key: 'empty:' + parent, depth})
    for (const row of entries) {
      visible.push({...row, depth})
      if (row.kind === 'folder' && expanded.value.has(row.folder.id)) visit(row.folder.id, depth + 1)
    }
  }
  visit(null, 0)
  return visible
})
function canDrag(agent?: DragAgent) {
  return !!agent?.can_move_from_folder && (!!agent.folder_id || managedFolders.value.length > 0)
}
function startDrag(event: DragEvent, agent: DragAgent) {
  if (!event.dataTransfer || !canDrag(agent)) { event.preventDefault(); return }
  event.dataTransfer.effectAllowed = 'move'
  event.dataTransfer.setData('application/x-bow-agent', agent.id)
  event.dataTransfer.setData('text/plain', agent.id)
  dragged.value = agent
  pinFrame = requestAnimationFrame(() => { pinHeader.value = !!dragged.value })
}
function endDrag() {
  clearHover()
  cancelAnimationFrame(pinFrame)
  pinHeader.value = false
  dragged.value = null
}
function validDrop(id: string | null) {
  return dragged.value && (dragged.value.folder_id || null) !== id && canDrag(dragged.value) && (!id || foldersById.value.get(id)?.can_manage)
}
// The row under the pointer → the folder it drops into (null = root), and
// whether it is that folder's own header row.
function targetOf(event: DragEvent) {
  const el = event.target instanceof Element ? event.target.closest('[data-drop-folder]') : null
  if (!el || !(event.currentTarget as Element).contains(el)) return undefined
  return { id: el.getAttribute('data-drop-folder') || null, header: el.hasAttribute('data-drop-header') }
}
function hoverRow(event: DragEvent) {
  const target = targetOf(event)
  if (target) hoverDestination(event, target.id, target.header)
  else clearHover()
}
function dropRow(event: DragEvent) {
  const target = targetOf(event)
  if (target) dropAgent(event, target.id)
}
function hoverDestination(event: DragEvent, id: string | null, header = false) {
  // Moving onto a row that can't take the drop (e.g. the agent's own folder)
  // must drop the previous highlight, or it would promise a drop that won't happen.
  if (!validDrop(id)) return clearHover()
  event.preventDefault()
  if (event.dataTransfer) event.dataTransfer.dropEffect = 'move'
  if (dropTarget.value === id && hoveringHeader === header) return
  clearHover()
  dropTarget.value = id
  hoveringHeader = header
  // Only resting on a collapsed folder's header opens it; hovering its rows
  // (already visible) doesn't need to.
  if (id && header && !expanded.value.has(id)) browseTimer = setTimeout(() => expanded.value.add(id), 650)
}
async function dropAgent(event: DragEvent, id: string | null) {
  const agent = dragged.value
  if (!agent || !validDrop(id)) return
  event.preventDefault()
  endDrag()
  moveAgent(agent.id, id || '')
}
onBeforeUnmount(endDrag)
defineExpose({afterDelete, reload: load, openShare, accessRevision, canCreate, editItem, moveFolder, open, folders, foldersLoaded, foldersFailed, current, moveAgent, canDrag, startDrag, endDrag, dragged, folderCreated})
onMounted(load)
// Follows the agents "Show all" toggle: off lists only folders shared with the caller.
watch(() => props.showAll, load)
</script>
