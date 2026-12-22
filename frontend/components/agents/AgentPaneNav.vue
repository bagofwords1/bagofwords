<template>
  <header class="absolute inset-x-0 top-0 flex h-[60px] items-center gap-3 border-b border-line pe-3 ps-4" data-testid="pane-header">
    <slot />
    <div class="ms-auto flex shrink-0 items-center gap-2">
      <slot name="actions" />
      <UButton class="hidden md:inline-flex" color="gray" variant="ghost" size="xs" :icon="expanded ? 'i-heroicons-arrows-pointing-in' : 'i-heroicons-arrows-pointing-out'" :title="$t(expanded ? 'agentChart.shrinkPane' : 'agentChart.expandPane')" :aria-label="$t(expanded ? 'agentChart.shrinkPane' : 'agentChart.expandPane')" data-testid="pane-expand" @click="$emit('expand')" />
      <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-x-mark" :title="$t('common.close')" :aria-label="$t('common.close')" data-testid="pane-close" @click="$emit('close')" />
    </div>
  </header>
  <!-- Beside the content; a single scrolling row on phones, where width is scarce. -->
  <nav v-if="tabs.length" ref="menu" class="pane-menu absolute inset-x-0 top-[60px] flex h-11 overflow-x-auto border-b border-line px-2 md:bottom-4 md:end-auto md:top-[76px] md:h-auto md:w-[148px] md:flex-col md:overflow-y-auto md:border-b-0 md:px-0"
    :aria-label="$t('agentChart.sections')">
    <button v-for="tab in tabs" :key="tab.key" type="button" :data-testid="'pane-tab-' + tab.key" :aria-current="active === tab.key ? 'page' : undefined"
      class="flex h-full shrink-0 items-center gap-2 whitespace-nowrap px-2.5 text-start text-sm transition-colors focus-visible:outline-blue-500 md:h-8 md:border-e md:border-line md:pe-4 md:ps-5"
      :class="active === tab.key ? 'font-medium text-ink' : 'text-ink-muted hover:text-ink'" @click="$emit('pick', tab.key)">
      <span class="truncate">{{ tab.label }}</span>
      <span v-if="tab.count" class="nums ms-auto hidden text-2xs font-normal text-ink-subtle md:inline">{{ tab.count }}</span>
    </button>
    <span v-if="marker" class="pane-marker absolute rounded-full bg-blue-500" :class="settled && 'pane-marker-moves'" :style="marker" aria-hidden="true" />
  </nav>
</template>

<script setup lang="ts">
import { useResizeObserver } from '@vueuse/core'

// Header and section menu of the org chart's pane. Sections are what the tree
// view shows as rows under an agent or folder.
const props = defineProps<{ tabs: { key: string; label: string; count?: number }[]; active: string; expanded: boolean }>()
defineEmits<{ pick: [key: string]; close: []; expand: [] }>()

// The marker glides from section to section; it lands in place at first. It
// sits on the line beside the menu, or under the section on phones.
const menu = ref<HTMLElement>()
const marker = ref<Record<string, string> | null>(null), settled = ref(false)
function place() {
  const item = menu.value?.querySelector<HTMLElement>('[aria-current]')
  if (!item) { marker.value = null; settled.value = false; return }
  const css = getComputedStyle(menu.value!)
  const [x, y, width, height] = css.flexDirection === 'column'
    ? [css.direction === 'rtl' ? item.offsetLeft : item.offsetLeft + item.offsetWidth - 2, item.offsetTop + 6, 2, item.offsetHeight - 12]
    : [item.offsetLeft + 10, item.offsetTop + item.offsetHeight - 2, item.offsetWidth - 20, 2]
  marker.value = { left: '0', top: '0', width: width + 'px', height: height + 'px', transform: `translate(${x}px, ${y}px)` }
  item.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  requestAnimationFrame(() => { settled.value = true })
}
watch(() => [props.active, props.tabs.map(tab => tab.key).join()], place, { flush: 'post' })
useResizeObserver(menu, place)
</script>

<style scoped>
.pane-menu { scrollbar-width: none; }
.pane-menu::-webkit-scrollbar { display: none; }
.pane-marker-moves { transition: transform var(--bow-duration-slow) var(--bow-ease-out), width var(--bow-duration-slow) var(--bow-ease-out); }
@media (prefers-reduced-motion: reduce) { .pane-marker-moves { transition: none; } }
</style>
