<template>
  <div class="min-w-0" data-testid="broadcast-message-preview">
    <div v-if="failedChecks.length" class="mb-2 space-y-1">
      <div
        v-for="c in failedChecks" :key="c.name"
        class="flex items-start gap-1.5 text-chat-2 rounded-md px-2 py-1 bg-amber-50 dark:bg-amber-950/40 text-amber-800 dark:text-amber-300"
        data-testid="broadcast-check-failed"
      >
        <Icon name="heroicons-exclamation-triangle" class="w-3.5 h-3.5 mt-0.5 flex-shrink-0" />
        <span><span class="font-medium">{{ checkLabel(c.name) }}</span><template v-if="c.detail"> · {{ c.detail }}</template></span>
      </div>
    </div>
    <div
      class="rounded-md border border-gray-200 dark:border-gray-800 overflow-hidden"
      :class="variant === 'slack' ? 'bg-white dark:bg-gray-900' : 'bg-gray-50/60 dark:bg-gray-900'"
    >
      <template v-if="variant === 'slack'">
        <div class="flex gap-2 p-2.5">
          <div class="w-7 h-7 rounded bg-blue-600 text-white text-chat-3 font-semibold flex items-center justify-center flex-shrink-0">BOW</div>
          <div class="min-w-0">
            <div class="text-chat-2"><span class="font-semibold text-gray-900 dark:text-gray-100">BOW</span> <span class="text-ink-muted text-chat-3">{{ t('broadcasts.preview.app') }}</span></div>
            <div class="text-chat-2 font-semibold text-gray-900 dark:text-gray-100 mt-0.5" dir="auto">{{ subject }}</div>
            <div class="text-chat-2 text-gray-800 dark:text-gray-200 whitespace-pre-wrap leading-relaxed" dir="auto">{{ body }}</div>
          </div>
        </div>
      </template>
      <template v-else>
        <div class="px-3 py-2 border-b border-gray-200 dark:border-gray-800 text-chat-2">
          <div v-if="to" class="text-ink-muted truncate">{{ t('broadcasts.preview.to') }} <bdi class="text-gray-700 dark:text-gray-300">{{ to }}</bdi></div>
          <div class="font-medium text-gray-900 dark:text-gray-100 truncate" dir="auto" data-testid="broadcast-preview-subject">{{ subject }}</div>
        </div>
        <div class="px-3 py-2.5 text-chat-2 text-gray-800 dark:text-gray-200 whitespace-pre-wrap leading-relaxed" dir="auto" data-testid="broadcast-preview-body">{{ body }}</div>
      </template>
      <div v-if="attachments.length" class="px-3 pb-2 flex flex-wrap gap-1.5">
        <span
          v-for="a in attachments" :key="a.filename"
          class="inline-flex items-center gap-1 text-chat-3 px-1.5 py-0.5 rounded border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-800 text-gray-600 dark:text-gray-300"
        >
          <Icon name="heroicons-document-arrow-down" class="w-3 h-3 text-emerald-600" />
          <bdi>{{ a.filename }}</bdi>
          <span v-if="a.rows != null" class="text-ink-muted">· {{ t('broadcasts.preview.rows', { n: a.rows }, a.rows) }}</span>
        </span>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'

const props = withDefaults(defineProps<{
  subject?: string | null
  body?: string | null
  to?: string | null
  checks?: any[]
  attachments?: any[]
  variant?: 'email' | 'slack'
  useResponseLocale?: boolean
}>(), { variant: 'email', checks: () => [], attachments: () => [], useResponseLocale: false })

const { t } = props.useResponseLocale ? useResponseI18n() : useI18n()
const failedChecks = computed(() => (props.checks || []).filter((c: any) => c && c.ok === false))
const attachments = computed(() => props.attachments || [])

function checkLabel(name: string): string {
  const key = `broadcasts.checks.${name}`
  const v = t(key)
  return v === key ? name : v
}
</script>
