<template>
  <!-- A broadcast message attached to a prompt: the box above the text while
       composing, and the sent prompt it started. Compact like a file; opens
       in place to read the message. -->
  <div
    class="rounded-xl border border-gray-200 dark:border-gray-800 bg-white dark:bg-gray-900 text-start overflow-hidden"
    :class="block ? 'w-full' : 'w-full max-w-sm'"
    data-testid="broadcast-attachment"
  >
    <div class="flex items-center gap-2.5 px-2 py-1.5">
      <button
        type="button"
        class="flex items-center gap-2.5 min-w-0 flex-1 text-start"
        :aria-expanded="open"
        data-testid="broadcast-attachment-toggle"
        @click="open = !open"
      >
        <span class="w-8 h-8 rounded-lg bg-blue-50 dark:bg-blue-950/50 text-blue-600 dark:text-blue-400 flex items-center justify-center shrink-0">
          <Icon name="heroicons:megaphone" class="w-4 h-4" />
        </span>
        <span class="min-w-0 flex-1">
          <span class="block text-xs font-medium text-gray-900 dark:text-gray-100 truncate" dir="auto">{{ title }}</span>
          <span class="block text-2xs text-ink-muted truncate">
            {{ $t('broadcasts.attachment.label') }}<template v-if="senderName"> · {{ senderName }}</template><template v-if="files.length"> · {{ $t('broadcasts.attachment.files', { n: files.length }, files.length) }}</template>
          </span>
        </span>
        <Icon :name="open ? 'heroicons:chevron-up' : 'heroicons:chevron-down'" class="w-3.5 h-3.5 text-ink-muted shrink-0" />
      </button>
      <button
        v-if="removable"
        type="button"
        class="p-1 rounded-md text-ink-muted hover:text-ink-2 hover:bg-gray-100 dark:hover:bg-gray-800 shrink-0"
        :aria-label="$t('broadcasts.chip.remove')"
        data-testid="broadcast-chip-remove"
        @click="$emit('remove')"
      >
        <Icon name="heroicons:x-mark" class="w-3.5 h-3.5" />
      </button>
    </div>
    <div v-if="open" class="border-t border-gray-100 dark:border-gray-800 px-3 py-2 space-y-2" data-testid="broadcast-attachment-body">
      <div class="text-xs text-gray-700 dark:text-gray-300 whitespace-pre-line max-h-48 overflow-y-auto" dir="auto">{{ delivery.body || delivery.short_body }}</div>
      <div class="flex flex-wrap items-center gap-1.5">
        <span
          v-for="(f, i) in files" :key="i"
          class="inline-flex items-center gap-1 rounded-md border border-gray-200 dark:border-gray-700 px-1.5 py-0.5 text-2xs text-gray-600 dark:text-gray-300"
        >
          <Icon name="heroicons:document-arrow-down" class="w-3 h-3 text-green-600" />{{ f.filename }}<span v-if="f.rows != null" class="text-ink-muted">· {{ $t('broadcasts.preview.rows', { n: f.rows }, f.rows) }}</span>
        </span>
        <span class="flex-1"></span>
        <NuxtLink
          :to="`/broadcasts/deliveries/${delivery.id}/open?view=1`"
          class="text-2xs text-blue-600 dark:text-blue-400 hover:underline inline-flex items-center gap-0.5"
          data-testid="broadcast-chip-view"
        >{{ $t('broadcasts.attachment.open') }}<Icon name="heroicons:arrow-up-right" class="w-3 h-3 rtl-flip" /></NuxtLink>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'

const props = defineProps<{
  delivery: {
    id: string
    subject?: string | null
    short_body?: string | null
    body?: string | null
    attachments?: { filename?: string, rows?: number | null }[]
    broadcast?: { title?: string } | null
    sender?: { name?: string | null, email?: string | null } | null
  }
  removable?: boolean
  block?: boolean
}>()
defineEmits<{ (e: 'remove'): void }>()

const open = ref(false)
const title = computed(() => props.delivery.subject || props.delivery.broadcast?.title || '')
const senderName = computed(() => props.delivery.sender?.name || props.delivery.sender?.email || '')
const files = computed(() => (props.delivery.attachments || []).filter(f => f && f.filename))
</script>
