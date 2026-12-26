<template>
  <!-- One line per channel: a person may be reached on several channels
       (in-app and WhatsApp), so a single "sent" count can't say what is
       still waiting where. Falls back to the run-level line for runs that
       carry no per-channel counts. -->
  <div class="space-y-0.5" data-testid="broadcast-channel-progress">
    <template v-if="lines.length">
      <div v-for="l in lines" :key="l.channel" class="flex gap-2" :data-testid="`broadcast-progress-${l.channel}`">
        <span class="shrink-0 w-20 text-ink-muted">{{ t(`broadcasts.channels.${l.channel}`) }}</span>
        <span class="min-w-0">
          <span>{{ t('broadcasts.progress.received', { n: l.sent, total: l.total }) }}</span>
          <span v-if="l.queued" class="text-amber-600 dark:text-amber-400"> · {{ t('broadcasts.progress.waiting', { n: l.queued, date: l.until }, l.queued) }}</span>
          <span v-if="l.expired" class="text-ink-muted"> · {{ t('broadcasts.progress.expired', { n: l.expired }, l.expired) }}</span>
          <span v-if="l.failed" class="text-red-500"> · {{ t('broadcasts.progress.failed', { n: l.failed }, l.failed) }}</span>
        </span>
      </div>
    </template>
    <div v-else class="flex justify-between">
      <span>{{ t('tools.createBroadcast.progress', { sent: run.sent || 0, total: run.to_send || 0 }) }}</span>
      <span v-if="run.failed" class="text-red-500">{{ t('tools.createBroadcast.failedCount', { n: run.failed }, run.failed) }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

// ``t``: the caller's translator when it differs from the UI's (the chat
// card answers in the conversation's language).
const props = defineProps<{ run: any, t?: (...args: any[]) => string }>()
const i18n = useI18n()
const t = (...args: any[]) => (props.t || (i18n.t as any))(...args)
const locale = i18n.locale

const ORDER = ['in_app', 'whatsapp', 'email', 'slack']
const rank = (c: string) => (ORDER.includes(c) ? ORDER.indexOf(c) : ORDER.length)

// Server times are UTC without a zone.
function day(iso: string | null) {
  if (!iso) return ''
  const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + 'Z')
  return new Intl.DateTimeFormat(locale.value, { day: 'numeric', month: 'short' }).format(d)
}

const lines = computed(() => {
  const counts = props.run?.channel_counts || {}
  return Object.keys(counts)
    .sort((a, b) => rank(a) - rank(b))
    .map((channel) => {
      const c = counts[channel] || {}
      const sent = c.sent || 0, queued = c.queued || 0, failed = c.failed || 0, expired = c.expired || 0
      return { channel, sent, queued, failed, expired, total: sent + queued + failed + expired, until: day(c.until) }
    })
    .filter(l => l.total > 0)
})
</script>
