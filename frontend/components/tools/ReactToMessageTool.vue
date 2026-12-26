<template>
  <div class="min-w-0">
    <ToolCallHeader
      :tool-execution="toolExecution" icon="heroicons-face-smile"
      :expandable="!!errorMessage" :expanded="expanded" @toggle="expanded = !expanded"
    >
      <template #label>
        <template v-if="running">{{ t('tools.reactToMessage.reacting') }}</template>
        <template v-else-if="failed">{{ t('tools.reactToMessage.failed') }}</template>
        <template v-else>{{ t('tools.reactToMessage.reacted', { emoji }) }}</template>
      </template>
    </ToolCallHeader>
    <p v-if="expanded && errorMessage" class="mt-1 text-chat-3 text-ink-muted break-words" dir="auto">{{ errorMessage }}</p>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import ToolCallHeader from '~/components/tools/ToolCallHeader.vue'
import { useResponseI18n } from '~/composables/useResponseI18n'

const props = defineProps<{ toolExecution: { status?: string; result_json?: any; arguments_json?: any; error_message?: any } }>()
const { t } = useResponseI18n()
const expanded = ref(false)

const result = computed<any>(() => props.toolExecution?.result_json || {})
const status = computed(() => props.toolExecution?.status || '')
const failed = computed(() => status.value === 'error' || result.value.success === false)
const running = computed(() => !failed.value && !result.value.emoji)
const emoji = computed<string>(() => result.value.emoji || '')
const errorMessage = computed<string>(() => failed.value ? String(result.value.error || props.toolExecution?.error_message || '') : '')
</script>
