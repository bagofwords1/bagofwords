<template>
  <!-- A sub-agent's record (finish_subtask): summary, findings, ruled out,
       caveats, the named unknown and evidence. Shared by the delegate card,
       the sub-agent run panel and the console trace. -->
  <div class="space-y-2 text-chat-2 text-gray-600 dark:text-gray-400" data-testid="sub-agent-record">
    <p v-if="record.summary" dir="auto" class="text-gray-700 dark:text-gray-300">{{ record.summary }}</p>
    <div v-if="record.findings?.length">
      <div class="text-chat-3 uppercase tracking-wide text-ink-muted mb-0.5">{{ t('tools.delegate.findings') }}</div>
      <ul class="list-disc ms-4 space-y-0.5">
        <li v-for="(f, i) in record.findings" :key="i"><bdi>{{ f.claim }}</bdi><span v-if="f.magnitude" class="text-ink-muted"> ({{ f.magnitude }})</span></li>
      </ul>
    </div>
    <div v-if="record.ruled_out?.length">
      <div class="text-chat-3 uppercase tracking-wide text-ink-muted mb-0.5">{{ t('tools.delegate.ruledOut') }}</div>
      <ul class="list-disc ms-4 space-y-0.5"><li v-for="(r, i) in record.ruled_out" :key="i"><bdi>{{ r }}</bdi></li></ul>
    </div>
    <div v-if="record.caveats?.length">
      <div class="text-chat-3 uppercase tracking-wide text-ink-muted mb-0.5">{{ t('tools.delegate.caveats') }}</div>
      <ul class="list-disc ms-4 space-y-0.5"><li v-for="(c, i) in record.caveats" :key="i"><bdi>{{ c }}</bdi></li></ul>
    </div>
    <p v-if="record.unknown" class="text-amber-700 dark:text-amber-400"><span class="font-medium">{{ t('tools.delegate.unknown') }}:</span> <bdi>{{ record.unknown }}</bdi></p>
    <div v-if="record.evidence?.length" class="flex flex-wrap gap-1">
      <span v-for="(e, i) in record.evidence" :key="i" class="px-1.5 py-0.5 rounded bg-gray-100 dark:bg-gray-800 text-chat-3 text-ink-muted" :title="e.id">{{ e.kind }}<span v-if="e.label">: {{ e.label }}</span></span>
    </div>
    <p v-if="record.synthesized" class="text-chat-2 text-ink-muted italic">{{ t('tools.delegate.synthesized') }}</p>
  </div>
</template>

<script setup lang="ts">
import { useResponseI18n } from '~/composables/useResponseI18n'

defineProps<{ record: any }>()
const { t } = useResponseI18n()
</script>
