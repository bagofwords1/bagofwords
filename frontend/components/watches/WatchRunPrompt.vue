<template>
  <!-- Start the prompt for the current trip by hand, or open the run it had. -->
  <NuxtLink v-if="reportId" :to="`/reports/${reportId}`" class="inline-flex items-center gap-1 text-xs text-blue-600 hover:underline dark:text-blue-400" data-testid="watch-open-run" @click.stop>
    <UIcon name="i-heroicons-chat-bubble-left-right" class="h-3.5 w-3.5" /> {{ $t('watches.openRun') }}
  </NuxtLink>
  <UButton v-else-if="watch.can_run_prompt" size="2xs" color="blue" variant="soft" icon="i-heroicons-play" :loading="busy" data-testid="watch-run-prompt" @click.stop="run">
    {{ $t('watches.runNow') }}
  </UButton>
</template>

<script setup lang="ts">
const props = defineProps<{ watch: any }>()
const emit = defineEmits<{ (e: 'started'): void }>()
const { act } = useWatches()
const busy = ref(false)
const started = ref<string | null>(null)
const reportId = computed(() => started.value || props.watch.prompt_report_id || null)

async function run() {
  busy.value = true
  const res = await act<{ report_id: string }>(`/watches/${props.watch.id}/run-prompt`, 'POST', { trip_check_id: props.watch.trip_check_id })
  busy.value = false
  if (!res) return
  started.value = res.report_id
  emit('started')
}
defineExpose({ run })
</script>
