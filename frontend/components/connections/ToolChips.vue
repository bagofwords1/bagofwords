<template>
  <div v-if="names.length" class="flex flex-wrap items-center gap-1.5" data-testid="tool-chips">
    <span
      v-for="name in visible"
      :key="name"
      class="tool-chip max-w-full truncate rounded-md border border-line bg-surface-subtle px-1.5 py-px font-mono text-[11px] text-ink-2 rtl-no-flip"
      dir="ltr"
      :title="name"
    >{{ name }}</span>
    <button
      v-if="hiddenCount > 0 || expanded"
      type="button"
      class="rounded-md px-1.5 py-px text-[11px] font-medium text-blue-600 hover:bg-blue-50 hover:text-blue-700 dark:text-blue-400 dark:hover:bg-blue-950"
      :aria-expanded="expanded"
      data-testid="tool-chips-toggle"
      @click="expanded = !expanded"
    >{{ expanded ? $t('data.toolChipsLess') : $t('data.toolChipsMore', { count: hiddenCount }) }}</button>
  </div>
</template>

<script setup lang="ts">
// Tool names as chips: the first few, then "+19" that expands the rest in place.
const props = withDefaults(defineProps<{ names: string[]; max?: number }>(), { max: 8 })
const expanded = ref(false)
const visible = computed(() => (expanded.value ? props.names : props.names.slice(0, props.max)))
const hiddenCount = computed(() => Math.max(0, props.names.length - props.max))
watch(() => props.names, () => { expanded.value = false })
</script>
