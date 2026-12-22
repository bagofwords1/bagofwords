<template>
  <!-- Two sheets peeking out from under a closed folder: there is more inside. -->
  <template v-if="node.kind === 'folder' && hasChildren">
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
    <span v-else-if="node.kind === 'folder'" class="grid size-9 shrink-0 place-items-center rounded-lg" :class="tint">
      <UIcon :name="open && hasChildren ? 'i-heroicons-folder-open' : 'i-heroicons-folder'" class="size-[18px]" />
    </span>
    <span v-else class="grid size-8 shrink-0 place-items-center rounded-lg border border-line-subtle bg-surface-subtle dark:border-line">
      <DataSourceIcon :type="node.agent!.type" :connector-key="node.agent!.connector_key" :icon-token="node.agent!.icon_token" :icon="node.agent!.icon" class="h-[18px] max-w-[18px]" />
    </span>

    <span class="min-w-0 flex-1">
      <span class="bidi-label block truncate font-medium leading-5" :class="far ? 'text-lg' : 'text-sm'" :title="node.name" dir="auto">{{ node.name }}</span>
      <span v-if="!far" class="flex items-center gap-1 text-2xs" :class="node.kind === 'root' ? 'opacity-70' : 'text-ink-muted'">
        <UIcon v-if="locked" name="i-heroicons-lock-closed" class="size-2.5 shrink-0" /><span class="truncate">{{ subtitle }}</span>
      </span>
    </span>

    <span v-if="node.kind === 'agent'" class="size-1.5 shrink-0 rounded-full" :class="agentStatusDot(node.agent)" aria-hidden="true" />
    <button v-else-if="node.kind === 'folder' && hasChildren && !top" type="button" tabindex="-1" data-testid="chart-toggle"
      class="-me-1 grid size-7 shrink-0 place-items-center rounded-md text-ink-muted transition-colors hover:bg-surface-muted hover:text-ink dark:hover:bg-gray-700"
      :aria-label="$t(open ? 'agentChart.collapse' : 'agentChart.expand', { name: node.name })" @click.stop="$emit('toggle')" @dblclick.stop>
      <UIcon name="i-heroicons-chevron-down" class="size-4 transition-transform duration-slow" :class="open && 'rotate-180'" />
    </button>
  </div>
</template>

<script setup lang="ts">
import type { ChartNode } from '~/utils/agentChart'
import { agentStatusDot } from '~/composables/useConnectionStatus'

const props = defineProps<{ node: ChartNode; open: boolean; top: boolean; selected: boolean; matched: boolean; far: boolean; rootIcon?: string | null }>()
defineEmits<{ toggle: [] }>()
const { t } = useI18n()

// One tint per top-level folder, carried down its whole branch.
const TINTS = [
  'bg-blue-50 text-blue-600 dark:bg-blue-500/15 dark:text-blue-300',
  'bg-violet-50 text-violet-600 dark:bg-violet-500/15 dark:text-violet-300',
  'bg-emerald-50 text-emerald-600 dark:bg-emerald-500/15 dark:text-emerald-300',
  'bg-amber-50 text-amber-600 dark:bg-amber-500/15 dark:text-amber-300',
  'bg-rose-50 text-rose-600 dark:bg-rose-500/15 dark:text-rose-300',
  'bg-cyan-50 text-cyan-600 dark:bg-cyan-500/15 dark:text-cyan-300',
]
const tint = computed(() => TINTS[Math.max(0, props.node.branch) % TINTS.length])
const hasChildren = computed(() => props.node.folders.length + props.node.agents.length > 0)
const locked = computed(() => props.node.kind === 'folder' ? props.node.folder!.limited_access : props.node.agent?.is_public === false)
const subtitle = computed(() => {
  if (props.node.kind === 'agent') {
    return (props.node.agent!.connections || []).map((c: any) => c.name).filter(Boolean).join(', ') || t('connectionlessAgent.badge')
  }
  return chartSummary(props.node, t)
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
