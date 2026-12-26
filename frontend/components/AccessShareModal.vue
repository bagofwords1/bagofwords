<template>
  <UModal :model-value="!!target" :ui="{ width: 'sm:max-w-md' }" @update:model-value="!$event && $emit('close')">
    <div v-if="target" class="flex max-h-[85dvh] flex-col" data-testid="share-access">
      <header class="flex items-center justify-between gap-3 px-5 pb-3 pt-4">
        <h2 class="min-w-0 truncate text-base font-semibold" :title="target.name">{{ $t('dashboardCollab.share.shareNamed', { name: target.name }) }}</h2>
        <UButton icon="i-heroicons-x-mark" variant="ghost" color="gray" :aria-label="$t('common.close')" @click="$emit('close')" />
      </header>
      <div class="min-h-0 overflow-y-auto px-5 pb-4">
        <UInput v-model="search" icon="i-heroicons-magnifying-glass" :placeholder="$t('dashboardCollab.share.addPeopleAndGroups')" data-testid="share-search" />
        <label v-if="!query" class="mt-4 flex items-center gap-3 rounded-lg border border-line px-3 py-2.5" :class="!publicVia && 'cursor-pointer'">
          <UIcon name="i-heroicons-globe-alt" class="size-5 shrink-0" :class="everyone ? 'text-blue-500' : 'text-ink-muted'" />
          <span class="min-w-0 flex-1">
            <span class="block text-sm">{{ $t('agentAccess.everyone') }}</span>
            <span class="block text-xs text-ink-muted">{{ publicVia ? $t('sharedFolders.publicInherited', { name: publicVia }) : $t(everyone ? 'sharedFolders.viewer' : 'accessShare.everyoneOff') }}</span>
          </span>
          <UToggle :model-value="everyone" :disabled="busy || !!publicVia" :aria-label="$t('agentAccess.everyone')" data-testid="share-everyone" @update:model-value="setEveryone" />
        </label>
        <h3 class="mb-1 mt-4 text-sm font-medium">{{ $t(query ? 'common.search' : 'dashboardCollab.share.peopleWithAccess') }}</h3>
        <p v-if="failed" role="alert" class="py-2 text-xs text-red-600">{{ $t('common.error') }}</p>
        <div v-else-if="!loaded" class="space-y-2 py-2" role="status" :aria-label="$t('common.loading')"><span v-for="i in 2" :key="i" class="bow-shimmer block h-8 rounded-md" /></div>
        <p v-else-if="!shown.length" class="py-2 text-xs text-ink-muted">{{ $t(query ? 'accessShare.noMatches' : 'agentAccess.noMembers') }}</p>
        <div v-for="entry in shown" v-else :key="entry.type + entry.id" class="flex items-center gap-3 py-2">
          <UIcon :name="ICONS[entry.type] || ICONS.user!" class="size-5 shrink-0 text-ink-muted" />
          <div class="min-w-0 flex-1 text-sm">
            <div class="truncate" :title="entry.name">{{ entry.name }}</div>
            <template v-for="grant in entry.inherited" :key="grant.source_id">
              <button v-if="grant.source_id" type="button" class="block max-w-full truncate text-start text-xs text-ink-muted hover:underline" :title="grant.source"
                @click="$emit('inspect', grant.source_id)">{{ roleLabel(grant.role) }} · {{ $t('sharedFolders.via', { name: grant.source }) }}</button>
              <span v-else class="block truncate text-xs text-ink-muted" :title="grant.source">{{ roleLabel(grant.role) }} · {{ $t('sharedFolders.via', { name: grant.source }) }}</span>
            </template>
          </div>
          <span v-if="entry.owner" class="text-xs text-ink-muted">{{ $t('agentAccess.ownerLabel') }}</span>
          <span v-else-if="entry.type === 'role'" class="text-xs text-ink-muted">{{ entry.role ? roleLabel(entry.role) : '' }}</span>
          <UButton v-else-if="!entry.role && !entry.inherited?.length" size="xs" color="gray" variant="solid" :disabled="busy" @click="add(entry)">{{ $t('agentAccess.add') }}</UButton>
          <USelect v-else size="xs" color="gray" :aria-label="$t('sharedFolders.direct', { name: entry.name })" :model-value="entry.role || ''" :disabled="busy"
            :options="roleOptions(entry)" @update:model-value="setRole(entry, $event)" />
        </div>
        <p v-if="hidden" class="mt-2 text-xs text-ink-muted">{{ $t('agentAccess.inheritedHidden') }}</p>
        <p class="mt-2 text-xs text-ink-muted">{{ target.kind === 'folder' ? $t('sharedFolders.hints') + ' ' : '' }}{{ $t('accessShare.admins') }}</p>
      </div>
      <footer class="flex shrink-0 items-center justify-between gap-2 border-t border-line px-5 py-3">
        <label v-if="target.parented" class="flex items-center gap-2 text-sm" :title="$t('sharedFolders.stops')">
          <input type="checkbox" :checked="!target.limited" :disabled="busy" @change="setInherit" />{{ $t('sharedFolders.inherit') }}
        </label>
        <UButton color="blue" class="ms-auto" @click="$emit('close')">{{ $t('dashboardCollab.share.done') }}</UButton>
      </footer>
    </div>
  </UModal>
</template>

<script setup lang="ts">
import type { ShareTarget } from '~/utils/accessShare'

// Who can use a folder or an agent, and the one place to change it: people,
// groups, everyone, and whether the parent folder's access carries over.
type Role = 'Viewer' | 'Manager' | 'Custom'
type Entry = { id: string; type: string; name: string; role?: Role | null; owner?: boolean; grant?: string; inherited?: { role: string; source: string; source_id?: string }[] }
const props = defineProps<{ target: ShareTarget | null; prefill?: string }>()
const emit = defineEmits<{ close: []; changed: []; inspect: [folderId: string] }>()
const { t } = useI18n()
const toast = useToast()
const { organization } = useOrganization()
const ICONS: Record<string, string> = { user: 'i-heroicons-user-circle', group: 'i-heroicons-user-group', role: 'i-heroicons-identification' }

const entries = ref<Entry[]>([]), loaded = ref(false), failed = ref(false), hidden = ref(false), busy = ref(false)
const search = ref('')
const query = computed(() => search.value.trim().toLocaleLowerCase())
const shown = computed(() => entries.value.filter(e => query.value ? e.name.toLocaleLowerCase().includes(query.value) : e.owner || e.role || e.inherited?.length).slice(0, 100))
const publicVia = computed(() => props.target?.publicVia || '')
const everyone = computed(() => !!props.target?.isPublic || !!publicVia.value)
const roleLabel = (role: string) => t(role === 'Custom' ? 'rolesManager.levels.custom' : 'sharedFolders.' + role.toLowerCase())
const roleOptions = (entry: Entry) => [
  { value: '', label: entry.inherited?.length ? t('sharedFolders.noDirect') : t('agentAccess.remove') },
  ...(entry.role === 'Custom' ? [{ value: 'Custom', label: roleLabel('Custom'), disabled: true }] : []),
  ...['Viewer', 'Manager'].map(value => ({ value, label: roleLabel(value) })),
]

async function get<T>(url: string): Promise<T> {
  const { data, error } = await useMyFetch<T>(url)
  if (error.value) throw error.value
  return data.value as T
}
async function readAgent(id: string): Promise<Entry[]> {
  const [agent, members, inherited, people, groups] = await Promise.all([
    get<any>(`/data_sources/${id}`), get<any[]>(`/data_sources/${id}/members`), get<any>(`/data_sources/${id}/inherited_access`),
    get<any[]>('/organization/members'), get<any[]>(`/organizations/${organization.value.id}/groups`).catch(() => []),
  ])
  const all = new Map<string, Entry>()
  const entry = (type: string, id: string, name?: string) => {
    const key = type + id
    if (!all.has(key)) all.set(key, { type, id, name: name || '' })
    const found = all.get(key)!
    found.name ||= name || ''
    return found
  }
  for (const p of people || []) entry('user', p.id, p.name || p.display_name || p.email)
  for (const g of groups || []) entry('group', g.id, g.name)
  for (const m of members || []) Object.assign(entry(m.principal_type || 'user', m.principal_id, m.principal_name), { role: agentRole(m.permissions || []), grant: m.id })
  for (const p of inherited?.principals || []) {
    const found = entry(p.principal_type, p.principal_id, p.principal_name)
    ;(found.inherited ||= []).push({ role: p.access === 'manage' ? 'Manager' : 'Viewer', source: p.source_name, source_id: p.source_type === 'folder' ? p.source_id : undefined })
  }
  if (agent?.owner_user_id && all.has('user' + agent.owner_user_id)) all.get('user' + agent.owner_user_id)!.owner = true
  hidden.value = !!inherited?.hidden
  return [...all.values()].filter(e => e.name)
}
const agentRole = (permissions: string[]): Role => permissions.includes('manage') ? 'Manager' : permissions.length ? 'Custom' : 'Viewer'

let request = 0
async function load() {
  const target = props.target, mine = ++request
  if (!target) return
  try {
    const list = target.kind === 'folder' ? await get<Entry[]>(`/folders/${target.id}/audience`) : await readAgent(target.id)
    if (mine !== request) return
    entries.value = list
    failed.value = false
  } catch { if (mine === request) failed.value = true }
  if (mine === request) loaded.value = true
}
watch(() => props.target && props.target.kind + props.target.id, () => {
  entries.value = []; loaded.value = failed.value = hidden.value = false
  search.value = props.prefill || ''
  load()
}, { immediate: true })

async function send(url: string, method: 'POST' | 'PUT' | 'DELETE', body?: object) {
  const { data, error } = await useMyFetch<any>(url, { method, body })
  if (error.value) throw error.value
  return data.value
}
/** Runs a change, then shows what the server now says, also when it refused. */
async function change(work: () => Promise<unknown>) {
  if (busy.value) return false
  busy.value = true
  try { await work(); return true }
  catch (e: any) { toast.add({ title: typeof e?.data?.detail === 'string' ? e.data.detail : t('agentAccess.updateFailed'), color: 'red' }); return false }
  finally {
    busy.value = false
    emit('changed')
    await load()
  }
}
const setRole = (entry: Entry, role: string) => change(async () => {
  const target = props.target!
  if (target.kind === 'folder') return send(`/folders/${target.id}/share`, 'PUT', { principal_id: entry.id, principal_type: entry.type, role: role || null })
  const members = `/data_sources/${target.id}/members`
  if (!role) return send(`${members}/${entry.id}?principal_type=${entry.type}`, 'DELETE')
  if (!entry.grant) {
    await send(members, 'POST', { principal_type: entry.type, principal_id: entry.id })
    if (role === 'Viewer') return
    entry.grant = (await get<any[]>(members)).find(m => m.principal_id === entry.id && (m.principal_type || 'user') === entry.type)?.id
  }
  await send(`/organizations/${organization.value.id}/resource-grants/${entry.grant}`, 'PUT', { permissions: role === 'Manager' ? ['manage'] : [] })
})
async function add(entry: Entry) { if (await setRole(entry, 'Viewer')) search.value = '' }
const setEveryone = (value: boolean) => change(() => props.target!.kind === 'folder'
  ? send(`/folders/${props.target!.id}/visibility`, 'PUT', { is_public: value })
  : send(`/data_sources/${props.target!.id}`, 'PUT', { is_public: value }))
async function setInherit(event: Event) {
  const input = event.target as HTMLInputElement, target = props.target!, limited_access = !input.checked
  const names = entries.value.filter(e => e.inherited?.length).map(e => e.name)
  if (limited_access && names.length && !window.confirm(t('sharedFolders.stopConfirm', { names: names.join(', ') }))) { input.checked = true; return }
  const url = target.kind === 'folder' ? `/folders/${target.id}/inheritance` : `/folders/agents/${target.id}/inheritance`
  if (!await change(() => send(url, 'PUT', { limited_access }))) input.checked = !target.limited
}
</script>
