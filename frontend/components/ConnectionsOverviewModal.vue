<template>
  <!-- Org-wide connection overview. Opened from the Agents page footer
       ("View all"): every connection with the agents built on it, its catalog
       size, last sync and health, plus search, health filters and sorting.
       Styled after AddConnectionModal so the two read as one family. -->
  <UModal v-model="open" :ui="{ width: 'sm:max-w-4xl' }">
    <div class="p-5" data-testid="connections-overview">
      <!-- Header -->
      <div class="flex items-center justify-between mb-4">
        <h3 class="text-lg font-semibold text-ink">{{ $t('agentsPage.connections') }}</h3>
        <div class="flex items-center gap-2">
          <UButton v-if="canCreate" color="white" size="xs" icon="i-heroicons-plus" data-testid="connections-new" @click="emit('new')">{{ $t('agentsPage.newConnection') }}</UButton>
          <button :aria-label="$t('common.close')" class="text-ink-muted hover:text-gray-600 dark:hover:text-gray-400" @click="open = false">
            <UIcon name="heroicons-x-mark" class="w-5 h-5" />
          </button>
        </div>
      </div>
      <p class="text-sm text-ink-muted mb-4">{{ $t('agentsPage.connOverviewSummary', { connections: rows.length, agents: agentsBuilt }) }}</p>

      <!-- Search + sort -->
      <div class="flex items-center gap-2 mb-3">
        <UInput
          ref="searchRef" v-model="query" class="flex-1"
          :placeholder="$t('agentsPage.connSearchPlaceholder')"
          icon="i-heroicons-magnifying-glass" size="sm"
          :ui="{ wrapper: 'w-full' }"
          data-testid="connections-search"
        />
        <USelectMenu v-model="sortKey" :options="sortOptions" value-attribute="value" option-attribute="label" size="sm" class="w-48" data-testid="connections-sort" />
      </div>

      <!-- Health filter chips (same pills as the Add Connection categories) -->
      <div class="flex flex-wrap gap-1.5 mb-4">
        <button
          v-for="chip in chips" :key="chip.key" type="button"
          :data-testid="`connections-chip-${chip.key}`"
          :class="[
            'inline-flex items-center gap-1.5 px-2.5 py-1 text-xs rounded-full border transition-colors',
            filter === chip.key
              ? 'bg-blue-50 dark:bg-blue-950 border-blue-300 dark:border-blue-800 text-blue-700 dark:text-blue-300 font-medium'
              : 'bg-white dark:bg-gray-900 border-gray-200 dark:border-gray-700 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800 hover:border-gray-300 dark:hover:border-gray-600'
          ]"
          @click="filter = chip.key"
        >
          <span v-if="chip.dot" class="w-1.5 h-1.5 rounded-full" :class="chip.dot"></span>
          {{ chip.label }}
          <span class="nums text-ink-muted">{{ chip.count }}</span>
        </button>
      </div>

      <!-- Column headers -->
      <div class="hidden md:grid grid-cols-[minmax(0,2.2fr)_minmax(0,2fr)_minmax(0,1fr)_minmax(0,0.9fr)_minmax(0,1fr)_1rem] gap-4 px-3 pb-2 text-xs font-medium text-ink-muted">
        <span>{{ $t('agentsPage.connColConnection') }}</span>
        <span>{{ $t('agentsPage.connColAgents') }}</span>
        <span>{{ $t('agentsPage.connColCatalog') }}</span>
        <span>{{ $t('agentsPage.connColSynced') }}</span>
        <span>{{ $t('agentsPage.connColStatus') }}</span>
        <span></span>
      </div>

      <!-- Rows -->
      <div class="max-h-[420px] overflow-y-auto -mx-1 px-1 space-y-1.5">
        <div
          v-for="r in visibleRows" :key="r.conn.id"
          role="button" tabindex="0"
          class="group grid grid-cols-[minmax(0,1fr)_1rem] md:grid-cols-[minmax(0,2.2fr)_minmax(0,2fr)_minmax(0,1fr)_minmax(0,0.9fr)_minmax(0,1fr)_1rem] items-center gap-x-4 gap-y-1.5 px-3 py-2.5 rounded-lg border border-gray-100 dark:border-gray-800 bg-white dark:bg-gray-900 cursor-pointer hover:bg-gray-50 dark:hover:bg-gray-800 hover:border-blue-200 transition-colors"
          data-testid="connections-row"
          @click="emit('open', r.conn)"
          @keydown.enter.prevent="emit('open', r.conn)"
        >
          <!-- Connection -->
          <div class="flex items-center gap-3 min-w-0">
            <span class="relative inline-flex items-center justify-center w-8 h-8 shrink-0">
              <DataSourceIcon :type="r.conn.type" :connector-key="r.conn.connector_key" class="h-6" />
              <span class="absolute -bottom-0.5 -end-0.5 w-2 h-2 rounded-full ring-2 ring-white dark:ring-gray-900" :class="dotClass(r)" aria-hidden="true"></span>
            </span>
            <span class="min-w-0">
              <span class="block text-sm font-medium text-ink truncate">{{ r.conn.name }}</span>
              <span class="block text-xs text-ink-muted truncate">{{ r.conn.type }}<template v-if="r.conn.auth_policy === 'user_required'"> · {{ $t('agentsPage.connPerUser') }}</template></span>
            </span>
          </div>
          <UIcon name="i-heroicons-chevron-right" class="md:hidden w-4 h-4 text-ink-subtle rtl:rotate-180" />

          <!-- Agents -->
          <div class="col-span-2 md:col-span-1 min-w-0 flex items-center gap-1 flex-nowrap overflow-hidden">
            <template v-if="r.agentCount">
              <button
                v-for="a in shownAgents(r)" :key="a.id" type="button"
                class="inline-flex items-center gap-1 min-w-0 max-w-[10rem] px-2 py-0.5 text-xs rounded-full border border-gray-200 dark:border-gray-700 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800 hover:border-gray-300 dark:hover:border-gray-600 transition-colors"
                :title="a.name"
                @click.stop="emit('open-agent', a.id)"
              >
                <span class="truncate">{{ a.name }}</span>
              </button>
              <!-- Connections can back dozens of agents: past the first two,
                   collapse the rest into one "+N" pill so the row never wraps. -->
              <UTooltip v-if="r.agentCount > shownAgents(r).length" :text="moreAgentsTooltip(r)" class="shrink-0">
                <span class="nums inline-flex items-center px-2 py-0.5 text-xs rounded-full bg-gray-100 dark:bg-gray-800 text-ink-2" data-testid="connections-agents-more">{{ shownAgents(r).length ? `+${r.agentCount - shownAgents(r).length}` : $t('agentsPage.connAgentCount', { n: r.agentCount }) }}</span>
              </UTooltip>
            </template>
            <span v-else class="text-xs text-ink-subtle">{{ $t('agentsPage.connNotInUse') }}</span>
          </div>

          <!-- Catalog -->
          <div class="hidden md:block min-w-0 text-xs text-ink-2 nums">
            <div class="truncate"><bdi>{{ r.catalog }}</bdi></div>
            <div v-if="r.extraTools" class="truncate text-ink-muted">{{ $t('agentsPage.connToolCount', { n: r.extraTools }) }}</div>
          </div>

          <!-- Last synced -->
          <div class="hidden md:block text-xs text-ink-muted truncate" :title="r.conn.last_synced_at || ''">
            {{ r.conn.last_synced_at ? relativeTime(r.conn.last_synced_at) : $t('agentsPage.connNeverSynced') }}
          </div>

          <!-- Status -->
          <div class="hidden md:flex items-center gap-1.5 min-w-0 text-xs" :class="statusTextClass(r)">
            <span class="w-1.5 h-1.5 rounded-full shrink-0" :class="dotClass(r)"></span>
            <span class="truncate">{{ r.conn.is_active === false ? $t('agentsPage.inactive') : $t(statusKey(r)) }}</span>
          </div>

          <UIcon name="i-heroicons-chevron-right" class="hidden md:block w-4 h-4 text-ink-subtle group-hover:text-ink-muted rtl:rotate-180" />
        </div>

        <div v-if="!visibleRows.length" class="text-center py-8 text-ink-muted text-sm" data-testid="connections-empty">
          {{ rows.length ? $t('agentsPage.connNoMatch') : $t('agentsPage.connectDataHint') }}
        </div>
      </div>

      <!-- Footer -->
      <div class="flex items-center justify-between mt-4 pt-3 border-t border-gray-100 dark:border-gray-800 text-xs text-ink-muted">
        <span>{{ $t('agentsPage.connShowing', { shown: visibleRows.length, total: rows.length }) }}</span>
        <button v-if="filter !== 'all' || query" type="button" class="hover:text-ink" @click="filter = 'all'; query = ''">{{ $t('agentsPage.connClearFilters') }}</button>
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
const searchRef = ref<any>(null)

watch(open, (v) => {
  if (v) { query.value = ''; filter.value = 'all'; nextTick(() => searchRef.value?.input?.focus?.()) }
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

const sortOptions = computed(() => [
  { value: 'name', label: t('agentsPage.connSortName') },
  { value: 'agents', label: t('agentsPage.connSortAgents') },
  { value: 'synced', label: t('agentsPage.connSortSynced') },
  { value: 'type', label: t('agentsPage.connSortType') },
])

const chips = computed(() => [
  { key: 'all', label: t('data.catAll'), count: rows.value.length, dot: '' },
  { key: 'agents', label: t('agentsPage.connStatInUse'), count: rows.value.filter(r => r.agentCount).length, dot: '' },
  { key: 'attention', label: t('agentsPage.connStatAttention'), count: rows.value.filter(r => r.attention).length, dot: 'bg-amber-500' },
  { key: 'unused', label: t('agentsPage.connStatUnused'), count: rows.value.filter(r => !r.agentCount).length, dot: 'bg-gray-300' },
] as const)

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
// Tooltip for the "+N" pill: name up to 12 of the hidden agents, then a count.
const moreAgentsTooltip = (r: any) => {
  const rest = r.agentNames.slice(shownAgents(r).length)
  const named = rest.slice(0, 12).join(', ')
  const unnamed = r.agentCount - shownAgents(r).length - Math.min(rest.length, 12)
  return unnamed > 0 ? `${named}${named ? ', ' : ''}+${unnamed}` : named
}
const dotClass = (r: any) => {
  if (r.conn.is_active === false) return 'bg-gray-300'
  return r.status === 'unknown' ? 'bg-green-500' : statusDotClass(r.status)
}
const statusTextClass = (r: any) => {
  if (r.conn.is_active === false) return 'text-ink-muted'
  switch (r.status) {
    case 'error': return 'text-red-600 dark:text-red-400'
    case 'indexing_failed':
    case 'sign_in_required': return 'text-amber-600 dark:text-amber-400'
    case 'indexing': return 'text-blue-600 dark:text-blue-400'
    default: return 'text-ink-2'
  }
}
// 'unknown' (never tested) renders green everywhere else on the Agents page,
// so label it the same way the dot already reads.
const statusKey = (r: any) => r.status === 'unknown' ? 'data.connected' : statusLabelKey(r.status)
</script>
