<template>
  <p v-if="hint.lead" class="field-hint text-[11px] leading-4 text-ink-muted" :data-expanded="open || undefined">
    <span>{{ open ? text : hint.lead }}</span>
    <button
      v-if="hint.rest"
      type="button"
      class="ms-1 font-medium text-blue-600 hover:text-blue-700 dark:text-blue-400 dark:hover:text-blue-300 no-press"
      :aria-expanded="open"
      @click="open = !open"
    >{{ open ? $t('data.hintLess') : $t('data.hintMore') }}</button>
  </p>
</template>

<script setup lang="ts">
import { splitFieldHint } from '~/utils/fieldHint'

// A field's help text: the first sentence, with the rest behind "More".
// It expands in place and stays open while the field is edited, so an example
// in it can be read and copied.
const props = defineProps<{ text?: string | null }>()
const open = ref(false)
const hint = computed(() => splitFieldHint(props.text))
</script>
