<template>
  <UModal v-model="isOpen" :ui="{ width: 'sm:max-w-2xl' }">
    <div class="p-5">
      <div class="flex items-start justify-between mb-3">
        <div class="flex items-center gap-2 min-w-0">
          <Icon name="heroicons:pencil-square" class="w-4 h-4 text-amber-500 flex-shrink-0" />
          <h3 class="text-sm font-semibold text-gray-900 dark:text-white truncate">
            {{ note?.title || $t('tools.createNote.untitled') }}
          </h3>
          <span class="text-2xs px-1.5 py-0.5 rounded bg-amber-50 dark:bg-amber-950 text-amber-600 dark:text-amber-400 flex-shrink-0">
            {{ note?.source === 'user' ? $t('notes.byYou') : $t('notes.byAgent') }}
          </span>
        </div>
        <button @click="isOpen = false" class="text-ink-muted hover:text-ink-2 flex-shrink-0">
          <Icon name="heroicons:x-mark" class="w-4 h-4" />
        </button>
      </div>

      <div class="note-markdown text-sm text-gray-700 dark:text-gray-300 max-h-[60vh] overflow-y-auto">
        <MarkdownRender v-if="note?.content" :content="note.content" :final="true" :typewriter="false" :render-code-blocks-as-pre="true" />
      </div>

      <div class="mt-4 pt-3 border-t border-gray-100 dark:border-gray-800 text-2xs text-ink-muted">
        {{ $t('notes.updated') }} {{ formatTime(note?.updated_at) }}
      </div>
    </div>
  </UModal>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { MarkdownRender } from 'markstream-vue'

const props = defineProps<{ modelValue: boolean; note: any }>()
const emit = defineEmits(['update:modelValue'])

const isOpen = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v),
})

function formatTime(ts?: string): string {
  if (!ts) return ''
  try { return new Date(ts).toLocaleString() } catch { return ts }
}
</script>

<style scoped>
.note-markdown :deep(p) { margin: 0.4rem 0; }
.note-markdown :deep(ul) { list-style: disc; padding-inline-start: 1.25rem; margin: 0.4rem 0; }
.note-markdown :deep(ol) { list-style: decimal; padding-inline-start: 1.25rem; margin: 0.4rem 0; }
.note-markdown :deep(li) { margin: 0.1rem 0; }
/* Compact, note-scale headings (MarkdownRender's defaults are far too large here) */
.note-markdown :deep(h1) { font-size: 0.9375rem; font-weight: 600; margin: 0.9rem 0 0.35rem; }
.note-markdown :deep(h2) { font-size: 0.875rem; font-weight: 600; margin: 0.8rem 0 0.3rem; }
.note-markdown :deep(h3) { font-size: 0.8125rem; font-weight: 600; margin: 0.7rem 0 0.25rem; color: rgb(var(--color-gray-600, 75 85 99)); }
.note-markdown :deep(h1:first-child), .note-markdown :deep(h2:first-child), .note-markdown :deep(h3:first-child) { margin-top: 0; }
.dark .note-markdown :deep(h3) { color: rgb(156 163 175); }
.note-markdown :deep(code) { font-size: 0.8125rem; background: rgb(243 244 246); border-radius: 0.25rem; padding: 0.05rem 0.3rem; }
.dark .note-markdown :deep(code) { background: rgb(var(--color-gray-800, 31 41 55)); }
</style>
