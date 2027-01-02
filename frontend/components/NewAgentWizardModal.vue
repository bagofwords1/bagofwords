<template>
  <!-- One column, 40rem wide. The modal's own panel is a wider, invisible
       frame that never changes size (a Nuxt UI modal whose width class changes
       mid-flight strands its panel); the card inside it is what grows when the
       table diagram goes full size. -->
  <UModal
    v-model="isOpen"
    :ui="{ width: 'sm:max-w-[min(76rem,calc(100vw-2rem))]', margin: 'sm:my-4', background: 'bg-transparent dark:bg-transparent', shadow: 'shadow-none', ring: '' }"
    :prevent-close="preventClose"
    @close-prevented="builder?.requestClose()"
  >
    <div class="flex justify-center" @click.self="onFrameClick">
      <div
        class="ab-card w-full rounded-xl bg-surface shadow-xl"
        :class="expanded ? 'h-[calc(100dvh-2rem)] overflow-hidden sm:h-[min(52rem,calc(100dvh-2rem))] max-w-full' : compact ? 'max-w-[34rem] overflow-visible' : 'h-[calc(100dvh-2rem)] overflow-hidden sm:h-[min(33rem,calc(100dvh-2rem))] max-w-[36rem]'"
        data-testid="new-agent-wizard"
      >
        <AgentBuilder
          v-if="isOpen"
          ref="builder"
          mode="create"
          :folder-id="folderId"
          :folder-name="folderName"
          :initial-connection-ids="initialConnectionIds"
          @dirty="dirty = $event"
          @expanded="expanded = $event"
          @compact="compact = $event"
          @closed="isOpen = false"
          @created="onCreated"
        />
      </div>
    </div>
  </UModal>
</template>

<script setup lang="ts">
import AgentBuilder from '~/components/agentBuilder/AgentBuilder.vue'

const props = defineProps<{ modelValue: boolean, folderId?: string | null, folderName?: string, initialConnectionIds?: string[] }>()
const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
  // `then`: where the person chose to go from a first agent's celebration.
  (e: 'finished', dsId: string, then?: 'ask' | 'open' | 'stay'): void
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
// Step 1 and the last step are short: the card is only as tall as they are,
// and lets the connections list hang below it.
const compact = ref(false)
const preventClose = computed(() => dirty.value || expanded.value)

watch(isOpen, (open) => { if (open) dirty.value = false })

// The frame around the card is part of the modal's panel, so a click there
// does not count as "outside" on its own: treat it as one.
function onFrameClick() {
  if (preventClose.value) builder.value?.requestClose()
  else isOpen.value = false
}

function onCreated(id: string, then?: 'ask' | 'open' | 'stay') {
  dirty.value = false
  isOpen.value = false
  emit('finished', id, then)
}
</script>

<style scoped>
.ab-card { transition: max-width 200ms ease-out, height 200ms ease-out; }
</style>
