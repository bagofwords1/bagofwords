<template>
  <nav class="inline-flex shrink-0 gap-0.5 rounded-md border border-line p-0.5" :aria-label="$t('agentsPage.title')">
    <NuxtLink v-for="item in views" :key="item.view" :to="item.to"
      :data-testid="'open-' + item.view" :aria-current="active === item.view ? 'page' : undefined"
      :title="$t(item.label)" :aria-label="$t(item.label)"
      class="grid h-6 w-6 place-items-center rounded focus-visible:outline-blue-500"
      :class="active === item.view ? 'bg-surface-muted text-ink' : 'text-ink-muted hover:bg-surface-subtle'">
      <UIcon :name="item.icon" class="h-3.5 w-3.5" />
    </NuxtLink>
  </nav>
</template>

<script setup lang="ts">
/** `pane`: what is open beside the tree or chart, as its path under /agents, so switching keeps it. */
const props = defineProps<{ active: 'tree' | 'chart' | 'world'; pane?: string }>()
const { isWorldEnabled } = useOrgSettings()
const views = computed(() => [
  { view: 'tree', to: '/agents' + (props.pane ? '/' + props.pane : ''), label: 'world.tree', icon: 'i-heroicons-list-bullet' },
  { view: 'chart', to: { path: '/agents/chart', query: props.pane ? { pane: props.pane } : {} }, label: 'agentChart.title', icon: 'i-lucide-network' },
  ...(isWorldEnabled.value ? [{ view: 'world', to: '/agents/world', label: 'world.title', icon: 'i-heroicons-globe-alt' }] : []),
])
</script>
