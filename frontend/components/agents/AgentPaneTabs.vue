<template>
  <header class="shrink-0 border-b border-line" data-testid="pane-header">
    <div class="flex h-11 items-center gap-2 pe-2.5 ps-4">
      <slot />
      <UButton class="ms-auto shrink-0" color="gray" variant="ghost" size="xs" icon="i-heroicons-x-mark" :title="$t('common.close')" :aria-label="$t('common.close')" data-testid="pane-close" @click="$emit('close')" />
    </div>
    <nav v-if="tabs.length > 1" ref="bar" class="tabs flex gap-0.5 overflow-x-auto px-2.5" :aria-label="$t('agentChart.sections')">
      <button v-for="tab in tabs" :key="tab.key" type="button" :data-testid="'pane-tab-' + tab.key" :aria-current="active === tab.key ? 'page' : undefined"
        class="relative h-8 shrink-0 whitespace-nowrap rounded-t px-2 text-xs transition-colors focus-visible:outline-blue-500"
        :class="active === tab.key ? 'font-medium text-ink after:absolute after:inset-x-2 after:bottom-0 after:h-0.5 after:rounded-full after:bg-blue-500' : 'text-ink-muted hover:text-ink'"
        @click="$emit('pick', tab.key)">{{ tab.label }}</button>
    </nav>
  </header>
</template>

<script setup lang="ts">
// Sections of an agent or folder in the org chart's pane, where the tree view
// has rows for them.
const props = defineProps<{ tabs: { key: string; label: string }[]; active: string }>()
defineEmits<{ pick: [key: string]; close: [] }>()
const bar = ref<HTMLElement>()
watch(() => [props.active, props.tabs.length], () => bar.value?.querySelector('[aria-current]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' }), { flush: 'post' })
</script>

<style scoped>
.tabs { scrollbar-width: none; }
.tabs::-webkit-scrollbar { display: none; }
</style>
