<template>
  <div class="min-w-0">
    <ToolCallHeader :tool-execution="toolExecution" icon="heroicons-folder-arrow-down" :expanded="toolHeaderExpanded" @toggle="toolHeaderExpanded = !toolHeaderExpanded">
      <template #label>
      <template v-if="status === 'running'">{{ t('tools.moveEvals.moving') }}</template>
      <template v-else-if="success">{{ t('tools.moveEvals.moved', { n: movedCount }, movedCount) }}</template>
      <template v-else>{{ t('tools.moveEvals.failed') }}</template></template>
    </ToolCallHeader>
    <div v-show="toolHeaderExpanded" class="tool-call-details w-full min-w-0 mt-2">
      <p v-if="message" v-text-dir class="mb-2 text-chat-3 text-ink-muted break-words">{{ message }}</p>
      <div v-if="suiteName" class="flex items-center py-1 px-1 text-chat-2 text-gray-600 dark:text-gray-400">
        <Icon name="heroicons-folder" class="w-3 h-3 me-1 text-purple-400 flex-shrink-0" />
        <span v-text-dir class="font-medium text-gray-700 dark:text-gray-300 truncate">{{ suiteName }}</span>
        <span v-if="createdSuite" class="ms-1.5 text-chat-3 px-1 py-0.5 rounded bg-blue-100 dark:bg-blue-900/50 text-blue-800 dark:text-blue-300 flex-shrink-0">{{ t('tools.moveEvals.newSuite') }}</span>
      </div>
      <div v-if="rejected.length" class="ms-1 mt-1 space-y-0.5 text-chat-2 text-gray-500 dark:text-gray-400">
        <div class="text-chat-3 font-medium">{{ t('tools.moveEvals.notMoved', { n: rejected.length }, rejected.length) }}</div>
        <div v-for="r in rejected" :key="r.case_id" v-text-dir class="truncate">{{ r.case_name || r.case_id }} — {{ r.message || r.reason }}</div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import ToolCallHeader from '~/components/tools/ToolCallHeader.vue'
import { useResponseI18n } from '~/composables/useResponseI18n'

const { t } = useResponseI18n()
const toolHeaderExpanded = ref(false)

interface ToolExecution {
  id: string
  tool_name: string
  status: string
  result_json?: any
  arguments_json?: any
}

const props = defineProps<{ toolExecution: ToolExecution }>()

const status = computed(() => props.toolExecution?.status || '')
const result = computed<any>(() => props.toolExecution?.result_json || {})
const success = computed<boolean>(() => !!result.value?.success)
const movedCount = computed<number>(() => (Array.isArray(result.value?.moved) ? result.value.moved.length : 0))
const suiteName = computed<string>(() => result.value?.suite_name || '')
const createdSuite = computed<boolean>(() => !!result.value?.created_suite)
const message = computed<string>(() => result.value?.message || '')
const rejected = computed<any[]>(() => (Array.isArray(result.value?.rejected) ? result.value.rejected : []))
</script>
