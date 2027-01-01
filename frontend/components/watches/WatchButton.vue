<template>
  <!-- "Create watch" beside Save Query on a result; "Watching" once it is. -->
  <button
    v-if="enabled && stepId"
    type="button"
    class="flex items-center whitespace-nowrap rounded px-2 py-0.5 text-xs transition-colors hover:bg-surface-muted"
    :data-testid="mine ? 'watching-result' : 'create-watch'"
    @click.stop="mine ? navigateTo(`/automations?tab=watches&watch=${mine.id}`) : openForm({ source: { step_id: stepId }, title })"
  >
    <Icon :name="mine ? 'heroicons-check-circle' : 'heroicons-eye'" class="me-1 h-3.5 w-3.5" :class="mine ? 'text-green-500' : 'text-blue-500'" />
    {{ $t(mine ? 'watches.watching' : 'watches.create') }}
  </button>
</template>

<script setup lang="ts">
const props = defineProps<{ stepId?: string | null; title?: string }>()
const { enabled, ensure, watchOnStep, openForm } = useWatches()
const mine = computed(() => watchOnStep(props.stepId))
onMounted(ensure)
</script>
