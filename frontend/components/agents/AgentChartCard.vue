<template>
  <!-- Two sheets peeking out from under a closed folder: there is more inside. -->
  <template v-if="(node.kind === 'folder' || node.kind === 'group') && hasChildren">
    <span class="chart-sheet" :class="open ? 'opacity-0' : 'translate-y-2 scale-x-[.9] opacity-60'" aria-hidden="true" />
    <span class="chart-sheet" :class="open ? 'opacity-0' : 'translate-y-1 scale-x-[.95]'" aria-hidden="true" />
  </template>

  <div class="chart-card" :class="[
    node.kind === 'root' ? 'chart-card-root' : 'border-line bg-surface-elevated group-hover:border-line-strong',
    selected && 'chart-card-selected', matched && !selected && 'chart-card-matched', node.kind === 'agent' ? 'px-2.5' : 'px-3',
  ]">
    <span v-if="node.kind === 'root'" class="grid size-9 shrink-0 place-items-center overflow-hidden rounded-lg bg-white/10 dark:bg-black/5">
      <img v-if="rootIcon" :src="rootIcon" alt="" class="size-full object-contain" />
      <UIcon v-else name="i-heroicons-building-office-2" class="size-5" />
    </span>
    <span v-else-if="node.kind !== 'agent'" class="grid size-9 shrink-0 place-items-center rounded-lg" :class="tint">
      <UIcon :name="node.kind === 'group' ? 'i-heroicons-cube' : open && hasChildren ? 'i-heroicons-folder-open' : 'i-heroicons-folder'" class="size-[18px]" />
    </span>
    <DataSourceIcon v-else :type="node.agent!.type" :connector-key="node.agent!.connector_key" :icon-token="node.agent!.icon_token" :icon="node.agent!.icon" class="mx-1 h-5 max-w-5 shrink-0" />

    <span class="min-w-0 flex-1">
      <span class="bidi-label block truncate font-medium leading-5" :class="far ? 'text-lg' : 'text-sm'" :title="tooltip" dir="auto">{{ node.name }}</span>
      <span v-if="!far && node.kind === 'root'" class="block truncate text-2xs opacity-70">{{ chartSummary(node, t) }}</span>
      <span v-else-if="!far && audience" class="flex items-center gap-1 text-2xs text-ink-muted" :title="audience.title" data-testid="chart-audience">
        <UIcon :name="audience.icon" class="size-3 shrink-0" /><span class="truncate" dir="auto">{{ audience.text }}</span>
      </span>
    </span>

    <!-- Too small for words: the icon alone still tells public from private. -->
    <UIcon v-if="far && audience" :name="audience.icon" class="size-5 shrink-0 text-ink-muted" :title="audience.title" />
    <UTooltip v-if="assigned" :text="assigned.name" :popper="{ placement: 'bottom-end' }"
      :ui="{ base: 'h-auto flex-col items-start gap-1 py-2 text-xs', width: 'max-w-xs' }">
      <UIcon name="i-heroicons-cpu-chip" class="size-4 shrink-0"
        :class="assigned.health === 'unavailable' ? 'text-amber-500' : 'text-teal-600'"
        :aria-label="assigned.name" data-testid="chart-agent-model" />
      <template #text>
        <bdi>{{ assigned.name }}</bdi>
        <div v-if="assigned.trained_at">{{ $t('modelTraining.lastTrain') }} · {{ trainingTime(assigned.trained_at) }}</div>
      </template>
    </UTooltip>
    <span v-if="trouble" class="size-1.5 shrink-0 rounded-full" :class="trouble" aria-hidden="true" />
    <button v-else-if="node.kind !== 'root' && hasChildren && !top" type="button" tabindex="-1" data-testid="chart-toggle"
      class="-me-1.5 flex h-7 shrink-0 items-center gap-0.5 rounded-md pe-1 ps-1.5 text-ink-muted transition-colors hover:bg-surface-muted hover:text-ink dark:hover:bg-gray-700"
      :title="chartSummary(node, t)" :aria-label="$t(open ? 'agentChart.collapse' : 'agentChart.expand', { name: node.name })" @click.stop="$emit('toggle')">
      <span v-if="node.totalAgents" class="nums text-2xs">{{ node.totalAgents }}</span>
      <UIcon name="i-heroicons-chevron-down" class="size-3.5 transition-transform duration-slow" :class="open && 'rotate-180'" />
    </button>
  </div>
</template>

<script setup lang="ts">
import type { ChartNode } from '~/utils/agentChart'
import { audienceLabel, type Audience } from '~/utils/accessShare'
import { agentStatusDot } from '~/composables/useConnectionStatus'

const assignedModels = inject<Ref<Record<string, { name: string; health?: string; trained_at?: string }>>>('agentModels')
const props = defineProps<{ node: ChartNode; open: boolean; top: boolean; selected: boolean; matched: boolean; far: boolean; rootIcon?: string | null; access?: Audience }>()
defineEmits<{ toggle: [] }>()
const { t } = useI18n()
const trainingTime = useTrainingTime()
const assigned = computed(() => props.node.kind === 'agent' && props.node.agent ? assignedModels?.value[props.node.agent.id] : undefined)

// One tint per top-level folder, carried down its whole branch.
const TINTS = [
  'bg-blue-50 text-blue-600 dark:bg-blue-500/15 dark:text-blue-300',
  'bg-violet-50 text-violet-600 dark:bg-violet-500/15 dark:text-violet-300',
  'bg-emerald-50 text-emerald-600 dark:bg-emerald-500/15 dark:text-emerald-300',
  'bg-amber-50 text-amber-600 dark:bg-amber-500/15 dark:text-amber-300',
  'bg-rose-50 text-rose-600 dark:bg-rose-500/15 dark:text-rose-300',
  'bg-cyan-50 text-cyan-600 dark:bg-cyan-500/15 dark:text-cyan-300',
]
const tint = computed(() => props.node.kind === 'group' ? 'bg-surface-muted text-ink-muted' : TINTS[Math.max(0, props.node.branch) % TINTS.length])
const hasChildren = computed(() => props.node.folders.length + props.node.agents.length > 0)
// A folder says who can use it. An agent only does when its folder does not
// already answer that.
const audience = computed(() => props.access && (props.node.kind === 'folder' || props.access.differs) ? audienceLabel(props.access, t) : null)
/** Working agents carry no dot: one stands out only when something needs a look. */
const trouble = computed(() => {
  const dot = props.node.kind === 'agent' ? agentStatusDot(props.node.agent) : ''
  return dot === 'bg-green-500' ? '' : dot
})
const tooltip = computed(() => {
  const connections = (props.node.agent?.connections || []).map((c: any) => c.name).filter(Boolean).join(', ')
  return connections ? `${props.node.name} · ${connections}` : props.node.name
})
</script>

<style scoped>
.chart-card, .chart-sheet { position: absolute; inset: 0; border-radius: 12px; border-width: 1px; }
.chart-sheet {
  border-color: rgb(var(--bow-line-rgb));
  background: rgb(var(--bow-bg-elevated-rgb));
  transition: transform var(--bow-duration-slow) var(--bow-ease-out), opacity var(--bow-duration-slow) var(--bow-ease-out);
}
.chart-card {
  display: flex;
  align-items: center;
  gap: 0.625rem;
  color: rgb(var(--bow-ink-rgb));
  box-shadow: var(--bow-shadow-sm);
  transition: border-color var(--bow-duration-base) var(--bow-ease), box-shadow var(--bow-duration-base) var(--bow-ease), transform var(--bow-duration-base) var(--bow-ease-out);
}
.group:hover > .chart-card { box-shadow: var(--bow-shadow-lg); transform: translateY(-1px); }
.chart-card-root { border-color: transparent; background: rgb(var(--bow-bg-inverted-rgb)); color: rgb(var(--bow-ink-inverted-rgb)); box-shadow: var(--bow-shadow-lg); }
.chart-card-matched { border-color: rgb(var(--bow-accent-400)); }
.chart-card-selected, .group:hover > .chart-card-selected {
  border-color: rgb(var(--bow-accent-500));
  box-shadow: 0 0 0 3px rgb(var(--bow-accent-500) / 0.16), var(--bow-shadow-md);
}
@media (prefers-reduced-motion: reduce) { .chart-card, .chart-sheet { transition: none; } }
</style>
