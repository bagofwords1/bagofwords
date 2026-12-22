<template>
  <section class="chart-view flex flex-col bg-surface text-sm text-ink" :style="{ '--chart-banner': showTopBanner ? bannerHeight : '0px' }">
    <header class="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-2 border-b border-line py-3 pe-4 ps-3">
      <div class="min-w-0 grow basis-60">
        <h1 class="text-lg font-semibold">{{ t('agentsPage.title') }}</h1>
        <p class="mt-1 text-sm text-ink-muted">{{ t('agentsPage.subtitle') }}</p>
      </div>
      <div class="ms-auto flex w-full items-center gap-2.5 sm:w-auto">
        <UTooltip v-if="canViewAllAgents" :text="t('data.showAllAgentsHint')">
          <label class="flex shrink-0 cursor-pointer select-none items-center gap-1.5 text-xs text-ink-muted hover:text-ink">
            <UToggle v-model="showAll" size="2xs" />{{ t('data.showAllAgents') }}
          </label>
        </UTooltip>
        <UInput v-model="search" icon="i-heroicons-magnifying-glass" size="xs" class="min-w-0 flex-1 sm:w-56 sm:flex-none" :placeholder="t('agentChart.search')" :aria-label="t('agentChart.search')"
          data-testid="chart-search" :ui="{ icon: { trailing: { pointer: '' } } }" @keydown.enter.prevent="nextMatch($event.shiftKey ? -1 : 1)" @keydown.escape="search = ''">
          <template v-if="query" #trailing>
            <span class="nums text-2xs text-ink-muted" role="status">{{ matchList.length ? `${matchIndex + 1}/${matchList.length}` : t('agentChart.noMatches') }}</span>
          </template>
        </UInput>
        <WorldViewSwitch active="chart" />
      </div>
    </header>

    <div ref="stage" class="relative min-h-0 flex-1 overflow-hidden">
      <AgentChartCanvas v-if="ready && !isEmpty" ref="canvas" :key="generation" :root="chart.root" :by-id="chart.byId" :open="open" :full="full" :selected="selectedId"
        :matches="query ? matchSet : null" :current="matchList[matchIndex] || null" :root-icon="orgIcon" :panel-inset="selected && !narrow ? 336 : 0"
        @toggle="toggle" @full="id => full = flipped(full, id)" @select="selectedId = $event" @open="openNode">
        <template #controls>
          <span class="mx-1 h-4 border-s border-line" />
          <UButton color="gray" variant="ghost" size="xs" :icon="allOpen ? 'i-lucide-chevrons-down-up' : 'i-lucide-chevrons-up-down'" data-testid="chart-expand-all"
            :title="t(allOpen ? 'agentChart.collapseAll' : 'agentChart.expandAll')" :aria-label="t(allOpen ? 'agentChart.collapseAll' : 'agentChart.expandAll')" @click="toggleAll" />
        </template>
      </AgentChartCanvas>

      <div v-else class="absolute inset-0 grid place-items-center bg-surface-subtle p-6">
        <div v-if="failed || ready" class="max-w-xs text-center">
          <UIcon :name="failed ? 'i-heroicons-exclamation-triangle' : 'i-lucide-network'" class="mb-3 size-8 text-ink-muted" />
          <p class="font-medium">{{ t(failed ? 'agentChart.loadFailed' : 'agentChart.empty') }}</p>
          <p v-if="!failed" class="mt-1 text-xs text-ink-muted">{{ t('agentChart.emptyHint') }}</p>
          <UButton v-if="failed" class="mt-4" color="gray" variant="solid" @click="load">{{ t('agentChart.retry') }}</UButton>
          <UButton v-else class="mt-4" color="gray" variant="solid" to="/agents">{{ t('world.tree') }}</UButton>
        </div>
        <div v-else class="flex flex-col items-center gap-14" role="status" :aria-label="t('agentsPage.loading')">
          <span class="bow-shimmer h-16 w-64 rounded-xl" />
          <span class="flex gap-9"><span v-for="i in 3" :key="i" class="bow-shimmer h-[60px] w-40 rounded-xl sm:w-56" /></span>
        </div>
      </div>

      <Transition name="chart-panel">
        <aside v-if="selected" class="absolute inset-x-3 bottom-3 z-raised flex max-h-[45%] flex-col rounded-xl border border-line bg-surface-elevated shadow-xl md:inset-x-auto md:bottom-auto md:end-4 md:top-4 md:max-h-[calc(100%-2rem)] md:w-80"
          :aria-label="selected.name" data-testid="chart-detail">
          <div class="flex items-start gap-3 p-4 pb-3">
            <span class="grid size-10 shrink-0 place-items-center rounded-lg border border-line bg-surface-subtle">
              <DataSourceIcon v-if="selected.agent" :type="selected.agent.type" :connector-key="selected.agent.connector_key" :icon-token="selected.agent.icon_token" :icon="selected.agent.icon" class="h-5 max-w-5" />
              <UIcon v-else name="i-heroicons-folder" class="size-5 text-ink-muted" />
            </span>
            <div class="min-w-0 flex-1">
              <h2 class="break-words font-semibold leading-5" dir="auto">{{ selected.name }}</h2>
              <p class="mt-0.5 text-xs text-ink-muted">{{ selected.agent ? t('agentChart.agent') : chartSummary(selected, t) }}</p>
            </div>
            <UButton class="-me-1.5 -mt-1.5" color="gray" variant="ghost" size="2xs" icon="i-heroicons-x-mark" :aria-label="t('common.close')" @click="selectedId = null" />
          </div>
          <div class="min-h-0 space-y-4 overflow-y-auto px-4 pb-4">
            <p v-if="selected.agent?.description" class="line-clamp-6 whitespace-pre-line break-words text-xs leading-relaxed text-ink-2" dir="auto">{{ selected.agent.description }}</p>
            <nav v-if="ancestors.length" class="flex flex-wrap items-center gap-1 text-xs text-ink-muted">
              <template v-for="(folder, i) in ancestors" :key="folder.id">
                <UIcon v-if="i" name="i-heroicons-chevron-right" class="size-3 rtl:rotate-180" />
                <button type="button" class="inline-flex max-w-full items-center gap-1 rounded hover:text-ink hover:underline" @click="goTo(folder.id)">
                  <UIcon v-if="!i" name="i-heroicons-folder" class="size-3.5 shrink-0" /><span class="truncate" dir="auto">{{ folder.name }}</span>
                </button>
              </template>
            </nav>
            <ul v-if="selected.agent" class="space-y-1.5">
              <li v-for="connection in selected.agent.connections" :key="connection.id" class="flex items-center gap-2 text-xs">
                <DataSourceIcon :type="connection.type" :connector-key="connection.connector_key" class="h-4 max-w-4 shrink-0" />
                <span class="min-w-0 flex-1 truncate">{{ connection.name }}</span>
                <span class="size-1.5 shrink-0 rounded-full" :class="statusDotClass(getEffectiveStatus(connection))" aria-hidden="true" />
                <span class="text-ink-muted">{{ t(statusLabelKey(getEffectiveStatus(connection))) }}</span>
              </li>
              <li v-if="!selected.agent.connections.length" class="text-xs text-ink-muted">{{ t('connectionlessAgent.badge') }}</li>
            </ul>
          </div>
          <footer class="border-t border-line p-3">
            <UButton block color="blue" size="xs" :to="nodeUrl(selected)" data-testid="chart-open">{{ t(selected.agent ? 'agentChart.openAgent' : 'sharedFolders.viewFolder') }}</UButton>
          </footer>
        </aside>
      </Transition>
    </div>
  </section>
</template>

<script setup lang="ts">
import { useMediaQuery } from '@vueuse/core'
import { ROOT_ID, buildAgentChart, chartPath, chartSummary, initialOpen, OPENING_ZOOM, type ChartAgent, type ChartFolder, type ChartNode } from '~/utils/agentChart'
import { getEffectiveStatus, statusDotClass, statusLabelKey } from '~/composables/useConnectionStatus'
import { useCan } from '~/composables/usePermissions'
import WorldViewSwitch from '~/components/world/WorldViewSwitch.vue'
import AgentChartCanvas from './AgentChartCanvas.vue'

const { t, locale } = useI18n()
const { showTopBanner, bannerHeight } = useTopBanner()
const { organization } = useOrganization()
const { data: session } = useAuth()
const narrow = useMediaQuery('(max-width: 767px)')
const orgIcon = computed(() => ((session.value as any)?.organizations || []).find((o: any) => o.id === organization.value.id)?.icon_url || null)
const canViewAllAgents = computed(() => useCan('manage_connections'))

// ── Data: the same folders and agents the tree lists ────────────────────
const folders = ref<ChartFolder[]>([]), agents = ref<ChartAgent[]>([])
const showAll = ref(false), ready = ref(false), failed = ref(false)
const generation = ref(0)
let request = 0
async function load() {
  const current = ++request
  failed.value = false
  const query = { show_all: showAll.value }
  const [folderResult, agentResult] = await Promise.all([
    useMyFetch<{ folders: ChartFolder[] }>('/folders', { query }),
    useMyFetch<any[]>('/data_sources', { method: 'GET', query }),
  ])
  if (current !== request) return
  if (folderResult.error.value || agentResult.error.value) { failed.value = true; ready.value = false; return }
  folders.value = folderResult.data.value?.folders || []
  // Connectors are each person's own accounts, not agents (see KnowledgeExplorer).
  agents.value = (agentResult.data.value || []).filter(d => d?.kind !== 'connector').map(d => ({ ...d, connections: d.connections || [] }))
  // Folders open as they were left, until the workspace changes under them.
  if (saved.value.org !== organization.value.id || !saved.value.open.length) open.value = initialOpen(chart.value.root, readableRoom())
  if (selectedId.value && !chart.value.byId.has(selectedId.value)) selectedId.value = null
  if (ready.value) generation.value++
  ready.value = true
}
const stage = ref<HTMLElement>()
/** Chart units that fit on screen at the smallest zoom the chart opens at. */
const readableRoom = () => ({ w: ((stage.value?.clientWidth || 1200) - 80) / OPENING_ZOOM, h: ((stage.value?.clientHeight || 800) - 116) / OPENING_ZOOM })
const chart = computed(() => buildAgentChart(folders.value, agents.value, organization.value.name, locale.value))
const isEmpty = computed(() => !folders.value.length && !agents.value.length)
onMounted(load)
watch(showAll, load)
watch(() => organization.value.id, (id, old) => { if (id && old) load() })

// ── Open folders ────────────────────────────────────────────────────────
const saved = useState<{ org: string | null; open: string[] }>('agent-chart-open', () => ({ org: null, open: [] }))
const open = computed({
  get: () => new Set(saved.value.open),
  set: ids => { saved.value = { org: organization.value.id, open: [...ids] } },
})
const full = ref(new Set<string>())
function flipped(set: Set<string>, id: string) {
  const next = new Set(set)
  if (!next.delete(id)) next.add(id)
  return next
}
const canvas = ref<InstanceType<typeof AgentChartCanvas>>()
function toggle(id: string) { open.value = flipped(open.value, id) }
const openable = computed(() => [...chart.value.byId.values()].filter(n => n.kind !== 'agent' && n.folders.length + n.agents.length).map(n => n.id))
const allOpen = computed(() => openable.value.every(id => open.value.has(id)))
async function toggleAll() {
  open.value = new Set(allOpen.value ? [ROOT_ID] : openable.value)
  await nextTick()
  canvas.value?.fit()
}

// ── Selection ───────────────────────────────────────────────────────────
const selectedId = ref<string | null>(null)
const selected = computed(() => (selectedId.value && chart.value.byId.get(selectedId.value)) || null)
const ancestors = computed(() => selected.value ? chartPath(chart.value.byId, selected.value.id).slice(1, -1).map(id => chart.value.byId.get(id)!) : [])
const nodeUrl = (node: ChartNode) => node.agent ? `/agents/${node.agent.id}` : `/agents/folders/${node.folder!.id}`
function openNode(id: string) { navigateTo(nodeUrl(chart.value.byId.get(id)!)) }
/** Open whatever hides a card, then bring it to the middle of the screen. */
async function goTo(id: string) {
  const path = chartPath(chart.value.byId, id).slice(0, -1)
  if (path.some(p => !open.value.has(p))) open.value = new Set([...open.value, ...path])
  const parent = path[path.length - 1]
  if (parent && !full.value.has(parent) && chart.value.byId.get(id)?.kind === 'agent') full.value = new Set([...full.value, parent])
  await nextTick()
  canvas.value?.focusOn(id)
}

// ── Search ──────────────────────────────────────────────────────────────
const search = ref('')
const query = computed(() => search.value.trim().toLocaleLowerCase())
const matchList = computed(() => {
  if (!query.value) return []
  const found: string[] = []
  const visit = (node: ChartNode) => {
    if (node.kind !== 'root' && node.name.toLocaleLowerCase().includes(query.value)) found.push(node.id)
    node.agents.forEach(visit)
    node.folders.forEach(visit)
  }
  visit(chart.value.root)
  return found
})
const matchSet = computed(() => new Set(matchList.value))
const matchIndex = ref(0)
function nextMatch(by: number) {
  if (!matchList.value.length) return
  matchIndex.value = (matchIndex.value + by + matchList.value.length) % matchList.value.length
  goTo(matchList.value[matchIndex.value]!)
}
let settle: ReturnType<typeof setTimeout> | undefined
watch(query, () => {
  clearTimeout(settle)
  matchIndex.value = 0
  if (query.value) settle = setTimeout(() => nextMatch(0), 180)
})
onBeforeUnmount(() => clearTimeout(settle))
</script>

<style scoped>
.chart-view { height: calc(100vh - var(--chart-banner, 0px)); height: calc(100dvh - var(--chart-banner, 0px)); }
/* Below sm the layout pins a 3rem top bar over the page. */
@media (max-width: 639px) { .chart-view { height: calc(100dvh - 3rem - var(--chart-banner, 0px)); } }
.chart-panel-enter-active { transition: transform var(--bow-duration-slow) var(--bow-ease-out), opacity var(--bow-duration-slow) var(--bow-ease-out); }
.chart-panel-leave-active { transition: transform var(--bow-duration-fast) var(--bow-ease), opacity var(--bow-duration-fast) var(--bow-ease); }
.chart-panel-enter-from, .chart-panel-leave-to { opacity: 0; transform: translateY(8px) scale(0.98); }
@media (prefers-reduced-motion: reduce) { .chart-panel-enter-active, .chart-panel-leave-active { transition: none; } }
</style>
