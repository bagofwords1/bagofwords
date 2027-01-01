<template>
  <!-- One fixed size for the whole flow: the sentence on one side, the
       workspace on the other. The width never changes while the modal is open
       (a Nuxt UI modal whose width class changes mid-flight strands its panel),
       so the table diagram's "full screen" only hides the sentence side. -->
  <UModal
    v-model="isOpen"
    :ui="{ width: 'sm:max-w-[min(64rem,calc(100vw-2rem))]', margin: 'sm:my-4' }"
    :prevent-close="preventClose"
    @close-prevented="builder?.requestClose()"
  >
    <div class="h-[calc(100dvh-2rem)] sm:h-[min(42rem,calc(100dvh-2rem))] overflow-hidden rounded-xl" data-testid="new-agent-wizard">
      <AgentBuilder
        v-if="isOpen"
        ref="builder"
        mode="create"
        :folder-id="folderId"
        :folder-name="folderName"
        @dirty="dirty = $event"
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
// Every way out (the X, Escape, a click outside) goes through the builder's
// one guard. With nothing typed or added the modal just closes; otherwise the
// builder asks whether to discard, as the connection modal does.
const dirty = ref(false)
const expanded = ref(false)
const preventClose = computed(() => dirty.value || expanded.value)

watch(isOpen, (open) => { if (open) dirty.value = false })

function onCreated(id: string) {
  dirty.value = false
  isOpen.value = false
  emit('finished', id)
}
</script>
