<template>
  <span class="inline-flex shrink-0 items-center rounded px-1.5 py-0.5 text-2xs font-medium" :class="watchStatusClass(status)" :data-testid="`watch-status-${status}`">
    {{ $t(`watches.status.${status}`) }}
  </span>
</template>

<script setup lang="ts">
import { watchStatusClass } from '~/utils/watches'
defineProps<{ status: string }>()
</script>
