<template>
  <div ref="root" class="chat-markdown-table min-w-0 max-w-full">
    <div class="chat-table-tools mb-1 flex justify-end gap-1">
      <UButton color="gray" variant="ghost" size="xs" :icon="copied ? 'i-heroicons-check' : 'i-heroicons-square-2-stack'" :aria-label="t(copied ? 'common.copied' : 'common.copy')" :title="t(copied ? 'common.copied' : 'common.copy')" @click="copyTable" />
      <UButton color="gray" variant="ghost" size="xs" icon="i-heroicons-arrows-pointing-out" :aria-label="t('tools.common.expand')" :title="t('tools.common.expand')" @click="expand" />
    </div>
    <ChatTableView :node="node" :custom-id="customId" :index-key="indexKey" />
    <UModal v-model="expanded" :ui="{ width: 'sm:max-w-7xl', margin: 'sm:my-8', padding: 'p-3 sm:p-6' }">
      <div class="p-4 sm:p-6">
        <div class="mb-3 flex items-center justify-between gap-3">
          <h2 class="font-semibold text-ink">{{ t('markdownTable.title') }}</h2>
          <div class="flex gap-1">
            <UButton color="gray" variant="ghost" icon="i-heroicons-square-2-stack" :aria-label="t('common.copy')" @click="copyTable" />
            <UButton color="gray" variant="ghost" icon="i-heroicons-x-mark" :aria-label="t('common.close')" @click="expanded = false" />
          </div>
        </div>
        <!-- Teleported out of the answer: carry the table's direction along,
             or the dialog falls back to the UI language's. -->
        <div class="markdown-wrapper" :dir="tableDir" :data-response-dir="tableDir">
          <ChatTableView :node="node" :custom-id="customId" :index-key="`${indexKey}-expanded`" expanded />
        </div>
      </div>
    </UModal>
  </div>
</template>

<script setup lang="ts">
import { copyText } from '~/utils/clipboard'
import type { TextDir } from '~/utils/textDirection'
import { onBeforeUnmount, ref } from 'vue'
import ChatTableView from './ChatTableView.vue'
defineOptions({ inheritAttrs: false })
const props = defineProps<{ node: any; customId?: string; indexKey?: string | number }>()
const { t } = useI18n()
const root = ref<HTMLElement | null>(null)
const expanded = ref(false)
const tableDir = ref<TextDir>('ltr')
function expand() {
  const table = root.value?.querySelector('table')
  if (table) tableDir.value = getComputedStyle(table).direction as TextDir
  expanded.value = true
}
const copied = ref(false)
let copyTimer: ReturnType<typeof setTimeout> | undefined
async function copyTable() {
  try {
    await copyText(props.node.raw || '')
    copied.value = true
    clearTimeout(copyTimer)
    copyTimer = setTimeout(() => { copied.value = false }, 1800)
  } catch {
    useToast().add({ title: t('markdownTable.copyFailed'), color: 'red' })
  }
}
onBeforeUnmount(() => clearTimeout(copyTimer))
</script>

<style>
/*
 * markstream-vue ships its own copy of some Tailwind utilities, scoped as
 * `.markstream-vue .text-gray-700` with a literal colour and no dark variant.
 * At (0,2,0) it outranks the `dark:text-gray-200` Nuxt UI puts on these ghost
 * buttons, so in the dark appearance the toolbar icons were #374151 on the
 * dark page (1.7:1) — all but invisible. Restated here, above that rule,
 * through the neutral variables so an organization's own page colour
 * (Settings → Branding) carries through as well.
 *
 * Not scoped: the buttons are Nuxt UI's, and `.dark` is on <html>.
 */
.dark .chat-markdown-table .chat-table-tools button {
  color: rgb(var(--color-gray-200));
}
.dark .chat-markdown-table .chat-table-tools button:hover {
  color: rgb(var(--color-gray-50));
}
</style>
