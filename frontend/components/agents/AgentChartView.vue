<template>
  <div ref="stage" class="absolute inset-0 overflow-hidden bg-surface text-sm text-ink">
    <AgentChartCanvas v-if="ready && !isEmpty" ref="canvas" :access="cardAccess" :addable="node => (node.kind === 'root' || node.kind === 'folder') && addable(node.folder?.id || null).length > 0" :root="top" :by-id="chart.byId" :open="open" :full="full" :selected="selected"
      :matches="query ? matchSet : null" :current="matchList[matchIndex] || null" :root-icon="orgIcon" :panel-inset="inset"
      @toggle="id => open = flipped(open, id)" @full="id => full = flipped(full, id)" @select="id => $emit('select', id ? chart.byId.get(id)! : null)"
      @enter="id => $emit('level', chart.byId.get(id)!.folder!.id)" @up="goUp" @add="openAdd" @pointerdown="adding = null" @wheel="adding = null">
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
        <UButton v-if="failed" class="mt-4" color="gray" variant="solid" @click="$emit('retry')">{{ t('agentChart.retry') }}</UButton>
      </div>
      <div v-else class="flex flex-col items-center gap-14" role="status" :aria-label="t('agentsPage.loading')">
        <span class="bow-shimmer h-16 w-64 rounded-xl" />
        <span class="flex gap-9"><span v-for="i in 3" :key="i" class="bow-shimmer h-[60px] w-40 rounded-xl sm:w-56" /></span>
      </div>
    </div>

    <Transition name="chart-menu">
      <div v-if="adding" ref="menu" class="absolute z-10 w-44 rounded-lg border border-line bg-surface-elevated p-1 shadow-lg" :style="{ left: adding.x + 'px', top: adding.y + 6 + 'px' }"
        role="menu" :aria-label="t('agentChart.addTo', { name: adding.name })" data-testid="chart-add-menu" @keydown.escape.stop="adding = null">
        <button v-for="kind in adding.kinds" :key="kind" type="button" role="menuitem" class="flex h-8 w-full items-center gap-2 rounded-md px-2 text-start text-xs text-ink hover:bg-surface-muted focus-visible:bg-surface-muted focus-visible:outline-none"
          @click="create(kind)">
          <UIcon :name="kind === 'agent' ? 'i-heroicons-cube' : 'i-heroicons-folder-plus'" class="size-4 text-ink-muted" />{{ t(kind === 'agent' ? 'agentChart.newAgent' : 'sharedFolders.create') }}
        </button>
      </div>
    </Transition>

    <!-- Floats over the canvas, clear of the pane. -->
    <div class="chart-bar pointer-events-none absolute start-0 top-0 flex flex-wrap items-start justify-end gap-2 p-3" :style="{ insetInlineEnd: inset + 'px' }">
      <Transition name="chart-crumbs">
        <nav v-if="top.kind === 'folder'" class="pointer-events-auto me-auto flex h-8 min-w-0 max-w-full items-center rounded-lg border border-line bg-surface-elevated pe-2.5 ps-0.5 text-xs shadow-sm"
          :aria-label="t('agentChart.levels')" data-testid="chart-levels">
          <UButton color="gray" variant="ghost" size="2xs" icon="i-lucide-corner-left-up" :ui="{ icon: { base: 'rtl:-scale-x-100' } }" :title="t('agentChart.levelUp')" :aria-label="t('agentChart.levelUp')" data-testid="chart-up" @click="goUp" />
          <span class="mx-1 h-4 shrink-0 border-s border-line" />
          <template v-for="(node, i) in levels" :key="node.id">
            <UIcon v-if="i" name="i-heroicons-chevron-right" class="mx-0.5 size-3 shrink-0 text-ink-muted rtl:rotate-180" />
            <button v-if="i < levels.length - 1" type="button" class="min-w-6 truncate rounded px-1 py-0.5 text-ink-muted hover:bg-surface-muted hover:text-ink" dir="auto" :title="node.name"
              @click="$emit('level', node.folder?.id || null)">{{ node.name }}</button>
            <span v-else class="min-w-10 truncate px-1 font-medium" dir="auto" aria-current="location" :title="node.name">{{ node.name }}</span>
          </template>
        </nav>
      </Transition>
      <div class="pointer-events-auto flex h-8 items-center gap-2.5 rounded-lg border border-line bg-surface-elevated pe-0.5 shadow-sm" :class="canShowAll ? 'ps-2.5' : 'ps-0.5'">
        <UTooltip v-if="canShowAll" :text="t('data.showAllAgentsHint')">
          <label class="flex shrink-0 cursor-pointer select-none items-center gap-1.5 text-xs text-ink-muted hover:text-ink">
            <UToggle v-model="showAll" size="2xs" />{{ t('data.showAllAgents') }}
          </label>
        </UTooltip>
        <UInput v-model="search" icon="i-heroicons-magnifying-glass" size="xs" variant="none" class="w-52" :placeholder="t('agentChart.search')" :aria-label="t('agentChart.search')"
          data-testid="chart-search" @keydown.enter.prevent="nextMatch($event.shiftKey ? -1 : 1)" @keydown.escape="search = ''">
          <template v-if="query" #trailing>
            <span class="nums text-2xs text-ink-muted" role="status">{{ matchList.length ? `${matchIndex + 1}/${matchList.length}` : t('agentChart.noMatches') }}</span>
          </template>
        </UInput>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onClickOutside, until } from '@vueuse/core'
import { ROOT_ID, agentKey, buildAgentChart, chartPath, folderKey, initialOpen, OPENING_ZOOM, type ChartAgent, type ChartFolder, type ChartNode } from '~/utils/agentChart'
import type { Audience, AudienceMap } from '~/utils/accessShare'
import AgentChartCanvas from './AgentChartCanvas.vue'

// The chart is a way to move around the agents page: KnowledgeExplorer owns the
// data, the pane beside it and the URL.
const props = defineProps<{
  folders: ChartFolder[]; agents: ChartAgent[]; ready: boolean; failed: boolean; canShowAll: boolean
  /** What the pane shows. */
  active: { kind: 'agent' | 'folder'; id: string } | null
  /** Folder the chart is drawn from; null for the whole organization. */
  level: string | null
  /** Pixels the pane covers at the inline end. */
  inset: number
  /** Who can use what; null until it has loaded. */
  access: AudienceMap | null
  /** What the reader can create in a folder; null is the organization root. */
  addable: (folderId: string | null) => ('agent' | 'folder')[]
}>()
const emit = defineEmits<{ select: [node: ChartNode | null]; level: [folderId: string | null]; retry: []; create: [kind: 'agent' | 'folder', folderId: string | null] }>()
const showAll = defineModel<boolean>('showAll', { required: true })

const { t, locale } = useI18n()
const { organization } = useOrganization()
const { data: session } = useAuth()
const orgIcon = computed(() => ((session.value as any)?.organizations || []).find((o: any) => o.id === organization.value.id)?.icon_url || null)
const chart = computed(() => buildAgentChart(props.folders, props.agents, organization.value.name, locale.value, t('agentChart.loose')))
const cardAccess = computed(() => {
  const cards: Record<string, Audience> = {}
  for (const [id, item] of Object.entries(props.access?.folders || {})) cards[folderKey(id)] = item
  for (const [id, item] of Object.entries(props.access?.agents || {})) cards[agentKey(id)] = item
  return cards
})
const isEmpty = computed(() => !props.folders.length && !props.agents.length)
const selected = computed(() => props.active && (props.active.kind === 'agent' ? agentKey : folderKey)(props.active.id))

// ── Levels: any folder can be the top of the chart ──────────────────────
const top = computed(() => (props.level && chart.value.byId.get(folderKey(props.level))) || chart.value.root)
const levels = computed(() => chartPath(chart.value.byId, top.value.id).map(id => chart.value.byId.get(id)!))
function goUp() { if (levels.value.length > 1) emit('level', levels.value[levels.value.length - 2]!.folder?.id || null) }

// ── Open folders ────────────────────────────────────────────────────────
const stage = ref<HTMLElement>()
/** Chart units that fit on screen at the smallest zoom the chart opens at. */
const readableRoom = () => ({ w: ((stage.value?.clientWidth || 1200) - props.inset - 80) / OPENING_ZOOM, h: ((stage.value?.clientHeight || 800) - 144) / OPENING_ZOOM })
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
// Folders open as they were left; a level seen for the first time opens as far
// as stays readable.
watch(() => props.ready, () => {
  if (props.ready && (saved.value.org !== organization.value.id || !saved.value.open.length)) open.value = initialOpen(top.value, readableRoom())
}, { immediate: true })
watch(() => top.value.id, () => {
  const { folders } = top.value
  if (!folders.some(f => open.value.has(f.id))) open.value = new Set([...open.value, ...initialOpen(top.value, readableRoom())])
})

const canvas = ref<InstanceType<typeof AgentChartCanvas>>()
const openable = computed(() => {
  const ids: string[] = []
  const visit = (node: ChartNode) => { if (node.folders.length + node.agents.length) ids.push(node.id); node.folders.forEach(visit) }
  top.value.folders.forEach(visit)
  return ids
})
const allOpen = computed(() => openable.value.every(id => open.value.has(id)))
async function toggleAll() {
  const next = new Set(open.value)
  const close = allOpen.value
  openable.value.forEach(id => close ? next.delete(id) : next.add(id))
  open.value = next
  await nextTick()
  canvas.value?.fit()
}

/** Open whatever hides a card, then bring it to the middle of the screen. */
async function goTo(id: string) {
  let path = chartPath(chart.value.byId, id)
  if (!path.includes(top.value.id)) {
    // Outside this level: back out first, and carry on once that has happened.
    emit('level', null)
    await until(top).toMatch(node => path.includes(node.id), { timeout: 2000 })
  }
  path = path.slice(0, -1)
  if (path.some(p => !open.value.has(p))) open.value = new Set([...open.value, ...path])
  await nextTick()
  const parent = path[path.length - 1]
  if (parent && !canvas.value?.has(id)) { full.value = new Set([...full.value, parent]); await nextTick() }
  canvas.value?.focusOn(id)
}
// The pane can move to something the chart is hiding: a link in it, or a URL.
watch([selected, canvas], async () => {
  await nextTick()
  if (selected.value && canvas.value && chart.value.byId.has(selected.value) && !canvas.value.has(selected.value)) goTo(selected.value)
})

// ── Creating in place ───────────────────────────────────────────────────
type Kind = 'agent' | 'folder'
const adding = ref<{ folderId: string | null; name: string; kinds: Kind[]; x: number; y: number } | null>(null)
const menu = ref<HTMLElement>()
onClickOutside(menu, () => { adding.value = null })
async function openAdd(node: ChartNode, at: { x: number; y: number }) {
  const folderId = node.folder?.id || null, width = stage.value!.clientWidth, height = stage.value!.clientHeight
  adding.value = { folderId, name: node.name, kinds: props.addable(folderId), x: Math.max(8, Math.min(width - 184, at.x - 88)), y: Math.min(height - 92, at.y) }
  await nextTick()
  menu.value?.querySelector('button')?.focus({ preventScroll: true })
}
function create(kind: Kind) {
  emit('create', kind, adding.value!.folderId)
  adding.value = null
}
/** Open a folder on the chart, after something was put in it. */
function expand(folderId: string | null) { if (folderId) open.value = new Set([...open.value, folderKey(folderId)]) }
defineExpose({ expand })

// ── Search ──────────────────────────────────────────────────────────────
const search = ref('')
const query = computed(() => search.value.trim().toLocaleLowerCase())
const matchList = computed(() => {
  if (!query.value) return []
  const found: string[] = []
  const visit = (node: ChartNode) => {
    if (node.id !== ROOT_ID && node.name.toLocaleLowerCase().includes(query.value)) found.push(node.id)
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
// Typed while the chart was still loading, it runs once there is something to find.
watch([query, () => props.ready], () => {
  clearTimeout(settle)
  // Start from a match on this level, if there is one.
  matchIndex.value = Math.max(0, matchList.value.findIndex(id => chartPath(chart.value.byId, id).includes(top.value.id)))
  if (query.value) settle = setTimeout(() => nextMatch(0), 180)
})
onBeforeUnmount(() => clearTimeout(settle))
</script>

<style scoped>
.chart-bar { transition: inset-inline-end var(--bow-duration-slow) var(--bow-ease-out); }
.chart-crumbs-enter-active, .chart-crumbs-leave-active { transition: opacity var(--bow-duration-slow) var(--bow-ease-out), transform var(--bow-duration-slow) var(--bow-ease-out); }
.chart-crumbs-enter-from, .chart-crumbs-leave-to { opacity: 0; transform: translateY(-6px); }
.chart-menu-enter-active { transition: opacity var(--bow-duration-base) var(--bow-ease-out), transform var(--bow-duration-base) var(--bow-ease-out); }
.chart-menu-enter-from { opacity: 0; transform: translateY(-4px); }
@media (prefers-reduced-motion: reduce) { .chart-menu-enter-active, .chart-bar, .chart-crumbs-enter-active, .chart-crumbs-leave-active { transition: none; } }
</style>
