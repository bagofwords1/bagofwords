<template>
  <div class="min-w-0">
    <ToolCallHeader :tool-execution="toolExecution" icon="heroicons-eye" :label="label" :expanded="open" @toggle="open = !open" />
    <div v-if="open" class="mt-2 min-w-0 text-chat-2">
      <div v-if="rj.success === false || toolExecution.status === 'error'" class="break-words text-ink-muted">{{ rj.error || rj.message }}</div>
      <div v-else-if="rj.success && rj.rule" class="rounded-lg border border-line bg-surface p-3">
        <div class="font-medium text-ink"><bdi>{{ rj.title }}</bdi></div>
        <div class="mt-0.5 text-chat-3 text-ink-2"><span>{{ ruleText(rj.rule, t) }}</span> · {{ scheduleText(rj) }}</div>
        <NuxtLink v-if="!readonly && rj.status !== 'not started'" :to="`/automations?tab=watches&watch=${rj.watch_id}`" class="mt-2 inline-block text-chat-3 text-blue-600 hover:underline dark:text-blue-400">{{ t('watches.open') }}</NuxtLink>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import ToolCallHeader from '~/components/tools/ToolCallHeader.vue'
import { ruleText } from '~/utils/watches'
import { useResponseI18n } from '~/composables/useResponseI18n'

const props = defineProps<{ toolExecution: any; readonly?: boolean }>()
const { t } = useResponseI18n()
const scheduleText = useWatchSchedule()
const open = ref(true)
const rj = computed<any>(() => props.toolExecution?.result_json || {})
const LABELS: Record<string, string> = { change: 'changedInChat', pause: 'pausedInChat', resume: 'resumedInChat', delete: 'deletedInChat' }
const label = computed(() => (rj.value.success ? t(`watches.${LABELS[rj.value.action] || LABELS.change}`, { title: rj.value.title || '' }) : t('watches.settingUp')))
</script>
