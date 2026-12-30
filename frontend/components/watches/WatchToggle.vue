<template>
  <button
    type="button" role="switch" :aria-checked="on" :aria-label="label" :disabled="disabled"
    class="relative inline-flex h-4 w-7 shrink-0 items-center rounded-full transition-colors disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-500"
    :class="on ? 'bg-blue-500' : 'bg-gray-300 dark:bg-gray-700'"
    @click.stop="$emit('toggle', !on)"
  >
    <span class="inline-block h-3 w-3 rounded-full bg-white transition-transform"
          :class="on ? 'translate-x-3.5 rtl:-translate-x-3.5' : 'translate-x-0.5 rtl:-translate-x-0.5'" />
  </button>
</template>

<script setup lang="ts">
defineProps<{ on: boolean; label: string; disabled?: boolean }>()
defineEmits<{ (e: 'toggle', on: boolean): void }>()
</script>
