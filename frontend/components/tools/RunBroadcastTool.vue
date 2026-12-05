<template>
  <div class="min-w-0" data-testid="run-broadcast-tool">
    <ToolCallHeader :tool-execution="toolExecution" icon="heroicons-megaphone" :expanded="expanded" @toggle="expanded = !expanded">
      <template #label>
        <template v-if="isRunning">{{ t('tools.runBroadcast.running') }}</template>
        <template v-else-if="output.success">{{ t('tools.runBroadcast.ready', { n: output.to_send || 0 }, output.to_send || 0) }}</template>
        <template v-else>{{ t('tools.runBroadcast.failed') }}</template>
      </template>
    </ToolCallHeader>
    <div v-show="expanded && !isRunning" class="tool-call-details mt-1 ms-1 text-chat-2 text-gray-500 dark:text-gray-400 max-w-chat">
      <span dir="auto">{{ output.message }}</span>
      <button
        v-if="!readonly && output.broadcast_id"
        class="ms-1 text-blue-600 dark:text-blue-400 hover:underline"
        data-testid="run-broadcast-open"
        @click="openBroadcastPanel(output.broadcast_id)"
      >{{ t('tools.createBroadcast.openPanel') }}</button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import ToolCallHeader from '~/components/tools/ToolCallHeader.vue'
import { openBroadcastPanel } from '~/composables/useBroadcasts'

const { t } = useResponseI18n()
const props = defineProps<{ toolExecution: any, systemCompletionId?: string, readonly?: boolean }>()
const expanded = ref(true)
const isRunning = computed(() => ['running', 'in_progress'].includes(props.toolExecution?.status || ''))
const output = computed<any>(() => {
  const r = props.toolExecution?.result_json || {}
  return (r.output && typeof r.output === 'object') ? r.output : r
})
const readonly = computed(() => !!props.readonly)
</script>
