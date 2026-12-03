<template>
  <!-- Org-wide connection overview. Opened from the Agents page footer
       ("View all"): every connection with the agents built on it, its catalog
       size, last sync and health, plus search, health filters and sorting.
       Stat tiles double as filters so the numbers are never a dead end. -->
  <UModal v-model="open" :ui="{ width: 'sm:max-w-5xl' }">
    <div class="flex flex-col max-h-[85vh]" data-testid="connections-overview">
      <!-- Header -->
      <div class="flex items-start justify-between gap-4 px-6 pt-5">
        <div class="min-w-0">
          <div class="text-base font-semibold text-gray-900 dark:text-white">{{ $t('agentsPage.connections') }}</div>
          <div class="mt-0.5 text-xs text-gray-500 dark:text-gray-400">{{ $t('agentsPage.connOverviewSubtitle') }}</div>
        </div>
        <div class="flex items-center gap-2 shrink-0">
          <button v-if="canCreate" type="button" class="inline-flex items-center gap-1.5 h-8 px-3 rounded-lg bg-gray-900 dark:bg-white text-white dark:text-gray-900 text-xs font-medium hover:bg-gray-800 dark:hover:bg-gray-100" data-testid="connections-new" @click="emit('new')">
            <UIcon name="i-heroicons-plus" class="w-3.5 h-3.5" />{{ $t('agentsPage.newConnection') }}
          </button>
          <button type="button" class="inline-flex items-center justify-center w-8 h-8 rounded-lg text-gray-400 hover:text-gray-600 hover:bg-gray-50 dark:hover:bg-gray-800/50" :aria-label="$t('agentsPage.close')" @click="open = false">
            <UIcon name="i-heroicons-x-mark" class="w-4 h-4" />
          </button>
        </div>
      </div>

      <!-- Stat tiles (also the health filter) -->
      <div class="grid grid-cols-2 sm:grid-cols-4 gap-2 px-6 mt-4">
        <button
          v-for="s in stats" :key="s.key" type="button"
          class="text-start rounded-xl border px-3.5 py-2.5 transition-colors"
          :class="filter === s.key ? 'border-gray-900 dark:border-gray-200 bg-gray-50 dark:bg-gray-800/60' : 'border-gray-200 dark:border-gray-800 hover:bg-gray-50 dark:hover:bg-gray-800/40'"
          :data-testid="`connections-stat-${s.key}`"
          @click="filter = filter === s.key && s.key !== 'all' ? 'all' : s.key"
        >
          <div class="flex items-center gap-1.5 text-2xs font-medium uppercase tracking-wide text-ink-muted">
            <UIcon :name="s.icon" class="w-3.5 h-3.5" :class="s.iconClass" />{{ s.label }}
          </div>
          <div class="mt-1 text-xl font-semibold tabular-nums text-gray-900 dark:text-white">{{ s.value }}</div>
          <div class="text-2xs text-ink-muted truncate">{{ s.hint }}</div>
        </button>
      </div>

      <!-- Search + sort -->
      <div class="flex items-center gap-2 px-6 mt-4">
        <div class="relative flex-1">
          <UIcon name="i-heroicons-magnifying-glass" class="absolute start-2.5 top-1/2 -translate-y-1/2 w-4 h-4 text-gray-400" />
          <input
            ref="searchRef" v-model="query" v-text-dir type="text"
            :placeholder="$t('agentsPage.connSearchPlaceholder')"
            class="w-full h-9 ps-8 pe-3 text-sm rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 text-gray-900 dark:text-gray-100 placeholder-gray-400 focus:outline-none focus:ring-2 focus:ring-blue-200 dark:focus:ring-blue-900"
            data-testid="connections-search"
          />
        </div>
        <select v-model="sortKey" class="h-9 px-2.5 text-xs rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 text-gray-700 dark:text-gray-300 focus:outline-none" :aria-label="$t('agentsPage.connSortLabel')" data-testid="connections-sort">
          <option value="name">{{ $t('agentsPage.connSortName') }}</option>
          <option value="agents">{{ $t('agentsPage.connSortAgents') }}</option>
          <option value="synced">{{ $t('agentsPage.connSortSynced') }}</option>
          <option value="type">{{ $t('agentsPage.connSortType') }}</option>
        </select>
      </div>

      <!-- Column headers -->
      <div class="hidden md:grid grid-cols-[minmax(0,2.2fr)_minmax(0,2fr)_minmax(0,1.1fr)_minmax(0,0.9fr)_minmax(0,1fr)_1rem] gap-4 px-8 mt-4 pb-2 border-b border-gray-100 dark:border-gray-800 text-2xs font-medium uppercase tracking-wide text-ink-muted">
        <span>{{ $t('agentsPage.connColConnection') }}</span>
        <span>{{ $t('agentsPage.connColAgents') }}</span>
        <span>{{ $t('agentsPage.connColCatalog') }}</span>
        <span>{{ $t('agentsPage.connColSynced') }}</span>
        <span>{{ $t('agentsPage.connColStatus') }}</span>
        <span></span>
      </div>

      <!-- Rows -->
      <div class="flex-1 min-h-0 overflow-auto px-4 pb-4 pt-1">
        <div
          v-for="r in visibleRows" :key="r.conn.id"
          role="button" tabindex="0"
          class="group grid grid-cols-[minmax(0,1fr)_1rem] md:grid-cols-[minmax(0,2.2fr)_minmax(0,2fr)_minmax(0,1.1fr)_minmax(0,0.9fr)_minmax(0,1fr)_1rem] items-center gap-x-4 gap-y-1.5 px-4 py-2.5 rounded-lg cursor-pointer hover:bg-gray-50 dark:hover:bg-gray-800/50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-500"
          data-testid="connections-row"
          @click="emit('open', r.conn)"
          @keydown.enter.prevent="emit('open', r.conn)"
        >
          <!-- Connection -->
          <div class="flex items-center gap-3 min-w-0">
            <span class="relative inline-flex items-center justify-center w-9 h-9 rounded-lg border border-gray-200 dark:border-gray-800 bg-white dark:bg-gray-900 shrink-0">
              <DataSourceIcon :type="r.conn.type" :connector-key="r.conn.connector_key" class="w-5 h-5" />
              <span class="absolute -bottom-0.5 -end-0.5 w-2.5 h-2.5 rounded-full ring-2 ring-white dark:ring-gray-900" :class="dotClass(r)" aria-hidden="true"></span>
            </span>
            <span class="min-w-0">
              <span class="block text-sm font-medium text-gray-900 dark:text-gray-100 truncate">{{ r.conn.name }}</span>
              <span class="block text-xs text-ink-muted truncate">{{ r.conn.type }}<template v-if="r.conn.auth_policy === 'user_required'"> · {{ $t('agentsPage.connPerUser') }}</template></span>
            </span>
          </div>
          <UIcon name="i-heroicons-chevron-right" class="md:hidden w-4 h-4 text-gray-300 dark:text-gray-600 rtl:rotate-180" />

          <!-- Agents -->
          <div class="col-span-2 md:col-span-1 min-w-0 flex items-center gap-1 flex-wrap">
            <template v-if="r.agentCount">
              <button
                v-for="a in shownAgents(r)" :key="a.id" type="button"
                class="inline-flex items-center gap-1 h-6 max-w-[12rem] px-2 rounded-md border border-gray-200 dark:border-gray-700 text-xs text-gray-700 dark:text-gray-300 hover:border-gray-300 hover:bg-white dark:hover:bg-gray-900"
                :title="a.name"
                @click.stop="emit('open-agent', a.id)"
              >
                <UIcon name="i-heroicons-cpu-chip" class="w-3 h-3 text-ink-muted shrink-0" /><span class="truncate">{{ a.name }}</span>
              </button>
              <UTooltip v-if="r.agentCount > shownAgents(r).length" :text="r.agentNames.slice(shownAgents(r).length).join(', ')">
                <span class="inline-flex items-center h-6 px-1.5 rounded-md bg-gray-100 dark:bg-gray-800 text-2xs font-medium text-gray-600 dark:text-gray-300">{{ shownAgents(r).length ? `+${r.agentCount - shownAgents(r).length}` : $t('agentsPage.connAgentCount', { n: r.agentCount }) }}</span>
              </UTooltip>
            </template>
            <span v-else class="inline-flex items-center gap-1 text-xs text-ink-muted">
              <UIcon name="i-heroicons-minus-circle" class="w-3.5 h-3.5" />{{ $t('agentsPage.connNotInUse') }}
            </span>
          </div>

          <!-- Catalog -->
          <div class="hidden md:block min-w-0 text-xs text-gray-600 dark:text-gray-300">
            <div class="truncate"><bdi>{{ r.catalog }}</bdi></div>
            <div v-if="r.extraTools" class="truncate text-ink-muted">{{ $t('agentsPage.connToolCount', { n: r.extraTools }) }}</div>
          </div>

          <!-- Last synced -->
          <div class="hidden md:block text-xs text-gray-600 dark:text-gray-300 truncate" :title="r.conn.last_synced_at || ''">
            {{ r.conn.last_synced_at ? relativeTime(r.conn.last_synced_at) : $t('agentsPage.connNeverSynced') }}
          </div>

          <!-- Status -->
          <div class="hidden md:block min-w-0">
            <span class="inline-flex items-center gap-1.5 h-6 px-2 rounded-full border text-2xs font-medium max-w-full" :class="badgeClass(r)">
              <span class="w-1.5 h-1.5 rounded-full shrink-0" :class="dotClass(r)"></span>
              <span class="truncate">{{ r.conn.is_active === false ? $t('agentsPage.inactive') : $t(statusKey(r)) }}</span>
            </span>
          </div>

          <UIcon name="i-heroicons-chevron-right" class="hidden md:block w-4 h-4 text-gray-300 dark:text-gray-600 group-hover:text-gray-500 rtl:rotate-180" />
        </div>

        <div v-if="!visibleRows.length" class="py-12 text-center text-sm text-ink-muted" data-testid="connections-empty">
          {{ rows.length ? $t('agentsPage.connNoMatch') : $t('agentsPage.connectDataHint') }}
        </div>
      </div>

      <!-- Footer -->
      <div class="flex items-center justify-between px-6 py-3 border-t border-gray-100 dark:border-gray-800 text-2xs text-ink-muted">
        <span>{{ $t('agentsPage.connShowing', { shown: visibleRows.length, total: rows.length }) }}</span>
        <button v-if="filter !== 'all' || query" type="button" class="hover:text-gray-700 dark:hover:text-gray-300" @click="filter = 'all'; query = ''">{{ $t('agentsPage.connClearFilters') }}</button>
      </div>
    </div>
  </UModal>
</template>

<script setup lang="ts">
import DataSourceIcon from '~/components/DataSourceIcon.vue'
import { getEffectiveStatus, statusDotClass, statusLabelKey, type ConnectionEffectiveStatus } from '~/composables/useConnectionStatus'
import { connectionCatalogLabel } from '~/composables/useCatalogCount'

const props = defineProps<{
  modelValue: boolean
  // Merged org + agent-attached connections (org record wins for counts).
  connections: any[]
  // Agents visible to the viewer; used to name the agents built on each connection.
  agents: any[]
  canCreate?: boolean
}>()
const emit = defineEmits<{
  (e: 'update:modelValue', v: boolean): void
  (e: 'open', conn: any): void
  (e: 'open-agent', id: string): void
  (e: 'new'): void
}>()

const { t } = useI18n()
const { relativeTime } = useRelativeTime()

const open = computed({ get: () => props.modelValue, set: v => emit('update:modelValue', v) })
const query = ref('')
const filter = ref<'all' | 'agents' | 'attention' | 'unused'>('all')
const sortKey = ref<'name' | 'agents' | 'synced' | 'type'>('name')
const searchRef = ref<HTMLInputElement | null>(null)

watch(open, (v) => {
  if (v) { query.value = ''; filter.value = 'all'; nextTick(() => searchRef.value?.focus()) }
})

const ATTENTION: ConnectionEffectiveStatus[] = ['error', 'indexing_failed', 'sign_in_required']

// connection id -> visible agents that use it
const agentsByConn = computed(() => {
  const m = new Map<string, any[]>()
  for (const a of props.agents || []) {
    for (const c of (a.connections || [])) {
      const list = m.get(c.id) || []
      list.push(a)
      m.set(c.id, list)
    }
  }
  return m
})

const rows = computed(() => (props.connections || []).map((conn: any) => {
  const agents = agentsByConn.value.get(conn.id) || []
  const visibleNames = agents.map(a => a.name)
  // The server counts every linked agent, including ones this viewer can't
  // see; never show fewer than the agents we can name.
  const agentCount = Math.max(agents.length, conn.agent_count || 0)
  const hiddenNames = (conn.agent_names || []).filter((n: string) => !visibleNames.includes(n))
  const status = getEffectiveStatus(conn)
  const shape = conn.data_shape || 'tables'
  return {
    conn,
    agents,
    agentCount,
    agentNames: [...visibleNames, ...hiddenNames],
    status,
    attention: conn.is_active !== false && ATTENTION.includes(status),
    catalog: connectionCatalogLabel(conn),
    extraTools: shape !== 'tools' ? (conn.tool_count || 0) : 0,
    syncedAt: conn.last_synced_at ? new Date(conn.last_synced_at).getTime() : 0,
  }
}))

const agentsBuilt = computed(() => {
  const ids = new Set<string>()
  for (const a of props.agents || []) if ((a.connections || []).length) ids.add(a.id)
  return ids.size
})

const stats = computed(() => {
  const total = rows.value.length
  const attention = rows.value.filter(r => r.attention).length
  const unused = rows.value.filter(r => !r.agentCount).length
  const types = new Set(rows.value.map(r => r.conn.type)).size
  return [
    { key: 'all', label: t('agentsPage.connections'), value: total, hint: t('agentsPage.connStatTypes', { n: types }), icon: 'i-heroicons-circle-stack', iconClass: 'text-gray-400' },
    { key: 'agents', label: t('agentsPage.connStatAgents'), value: agentsBuilt.value, hint: t('agentsPage.connStatAgentsHint', { n: total - unused }), icon: 'i-heroicons-cpu-chip', iconClass: 'text-blue-500' },
    { key: 'attention', label: t('agentsPage.connStatAttention'), value: attention, hint: t('agentsPage.connStatAttentionHint'), icon: 'i-heroicons-exclamation-triangle', iconClass: attention ? 'text-amber-500' : 'text-gray-400' },
    { key: 'unused', label: t('agentsPage.connStatUnused'), value: unused, hint: t('agentsPage.connStatUnusedHint'), icon: 'i-heroicons-minus-circle', iconClass: 'text-gray-400' },
  ] as const
})

const visibleRows = computed(() => {
  const q = query.value.trim().toLowerCase()
  let list = rows.value.filter((r) => {
    if (filter.value === 'agents' && !r.agentCount) return false
    if (filter.value === 'attention' && !r.attention) return false
    if (filter.value === 'unused' && r.agentCount) return false
    if (!q) return true
    return [r.conn.name, r.conn.type, r.conn.connector_key, ...r.agentNames]
      .some((s: any) => String(s || '').toLowerCase().includes(q))
  })
  const byName = (a: any, b: any) => String(a.conn.name || '').localeCompare(String(b.conn.name || ''))
  list = [...list].sort((a, b) => {
    if (sortKey.value === 'agents') return (b.agentCount - a.agentCount) || byName(a, b)
    if (sortKey.value === 'synced') return (b.syncedAt - a.syncedAt) || byName(a, b)
    if (sortKey.value === 'type') return String(a.conn.type).localeCompare(String(b.conn.type)) || byName(a, b)
    return byName(a, b)
  })
  return list
})

const shownAgents = (r: any) => r.agents.slice(0, 2)
const dotClass = (r: any) => {
  if (r.conn.is_active === false) return 'bg-gray-300'
  return r.status === 'unknown' ? 'bg-green-500' : statusDotClass(r.status)
}
const badgeClass = (r: any) => {
  if (r.conn.is_active === false) return 'border-gray-200 dark:border-gray-700 text-gray-500'
  switch (r.status) {
    case 'error': return 'border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/40 text-red-700 dark:text-red-300'
    case 'indexing_failed':
    case 'sign_in_required': return 'border-amber-200 dark:border-amber-900 bg-amber-50 dark:bg-amber-950/40 text-amber-700 dark:text-amber-300'
    case 'indexing': return 'border-blue-200 dark:border-blue-900 bg-blue-50 dark:bg-blue-950/40 text-blue-700 dark:text-blue-300'
    default: return 'border-green-200 dark:border-green-900 bg-green-50 dark:bg-green-950/40 text-green-700 dark:text-green-300'
  }
}
// 'unknown' (never tested) renders green everywhere else on the Agents page,
// so label it the same way the dot already reads.
const statusKey = (r: any) => r.status === 'unknown' ? 'data.connected' : statusLabelKey(r.status)
</script>
