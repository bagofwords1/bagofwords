<template>
  <!-- One fixed size for the whole flow: the sentence on one side, the
       workspace on the other. The width never changes while the modal is open
       (a Nuxt UI modal whose width class changes mid-flight strands its panel),
       so the table diagram's "full screen" only hides the sentence side. -->
  <UModal
    v-model="isOpen"
    :ui="{ width: 'sm:max-w-[min(76rem,calc(100vw-2rem))]', margin: 'sm:my-4' }"
    :prevent-close="preventClose"
    @close-prevented="builder?.requestClose()"
  >
    <div class="h-[calc(100dvh-2rem)] sm:h-[min(52rem,calc(100dvh-2rem))] overflow-hidden rounded-xl" data-testid="new-agent-wizard">
      <AgentBuilder
        v-if="isOpen"
        ref="builder"
        mode="create"
        :folder-id="folderId"
        :folder-name="folderName"
        @draft="hasDraft = $event"
        @expanded="expanded = $event"
        @closed="isOpen = false"
        @created="onCreated"
      />
    </div>
  </UModal>
</template>

<script setup lang="ts">
import AgentBuilder from '~/components/agentBuilder/AgentBuilder.vue'

const props = defineProps<{ modelValue: boolean, folderId?: string | null, folderName?: string }>()
const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
  (e: 'finished', dsId: string): void
}>()

const isOpen = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v),
})

const builder = ref<InstanceType<typeof AgentBuilder> | null>(null)
// Once something was added the agent exists as a draft. Escape and a click
// outside must not drop it silently: the builder asks whether to discard it.
const hasDraft = ref(false)
const expanded = ref(false)
const preventClose = computed(() => hasDraft.value || expanded.value)

watch(isOpen, (open) => { if (open) hasDraft.value = false })

function onCreated(id: string) {
  hasDraft.value = false
  isOpen.value = false
  emit('finished', id)
}
</script>
