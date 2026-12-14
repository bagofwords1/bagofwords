<template>
  <!-- Background tool runs (docs/design/background-tool-execution.md §4.8).
       Under a backgroundable step's card: the elapsed clock and, after 60 s,
       "Run in background"; once detached, a chip with progress and Stop. -->
  <div v-if="visible" class="tool-job-strip mt-1.5 ms-4 flex flex-wrap items-center gap-x-2 gap-y-1 text-chat-2 text-ink-muted" data-testid="tool-job-strip" :data-status="job.status.value">
    <!-- Inline and still running: clock + the button. -->
    <template v-if="job.isRunning.value">
      <Icon name="heroicons-clock" class="w-3 h-3 shrink-0" aria-hidden="true" />
      <span class="nums" data-testid="tool-job-elapsed">{{ t('toolJob.elapsed', { time: job.elapsedLabel.value }) }}</span>
      <button
        v-if="showButton"
        type="button"
        class="ms-1 inline-flex items-center gap-1 rounded border border-gray-300 dark:border-gray-600 px-2 py-0.5 text-chat-3 text-gray-700 dark:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800 disabled:opacity-60"
        :disabled="!!job.busy.value || job.requested.value"
        data-testid="tool-job-run-in-background"
        @click="job.runInBackground()"
      >
        <Spinner v-if="job.busy.value === 'background' || job.requested.value" class="w-3 h-3" />
        <Icon v-else name="heroicons-arrow-down-on-square-stack" class="w-3 h-3" aria-hidden="true" />
        {{ job.requested.value ? t('toolJob.movingToBackground') : t('toolJob.runInBackground') }}
      </button>
    </template>

    <!-- Detached: still running in the background. -->
    <template v-else-if="job.isBackground.value">
      <span class="inline-flex items-center gap-1.5 rounded-full bg-blue-50 dark:bg-blue-950 px-2 py-0.5 text-blue-700 dark:text-blue-300" data-testid="tool-job-background-chip">
        <Spinner class="w-3 h-3" />
        <span>{{ t('toolJob.runningInBackground') }}</span>
        <span v-if="job.progress.value?.pct != null" class="nums">· {{ job.progress.value.pct }}%</span>
        <span class="nums">· {{ job.elapsedLabel.value }}</span>
      </span>
      <span v-if="progressText" class="nums" dir="auto">{{ progressText }}</span>
      <button
        v-if="canAct"
        type="button"
        class="inline-flex items-center gap-1 rounded border border-gray-300 dark:border-gray-600 px-2 py-0.5 text-chat-3 text-gray-700 dark:text-gray-200 hover:bg-gray-100 dark:hover:bg-gray-800 disabled:opacity-60"
        :disabled="!!job.busy.value || stopRequested"
        data-testid="tool-job-stop"
        @click="job.stop()"
      >
        <Spinner v-if="job.busy.value === 'stop' || stopRequested" class="w-3 h-3" />
        <Icon v-else name="heroicons-stop-circle" class="w-3 h-3" aria-hidden="true" />
        {{ stopRequested ? t('toolJob.stopping') : t('toolJob.stop') }}
      </button>
      <div v-if="job.progress.value?.pct != null" class="basis-full h-1 max-w-xs rounded bg-gray-100 dark:bg-gray-800 overflow-hidden" role="progressbar" :aria-valuenow="job.progress.value.pct" aria-valuemin="0" aria-valuemax="100">
        <div class="h-full bg-blue-400 dark:bg-blue-500 transition-all" :style="{ width: job.progress.value.pct + '%' }" />
      </div>
    </template>

    <!-- Ended after running in the background. -->
    <template v-else-if="job.ranInBackground.value">
      <Icon :name="endedIcon" class="w-3 h-3 shrink-0" aria-hidden="true" />
      <span data-testid="tool-job-ended">{{ endedLabel }}</span>
    </template>

    <span v-if="job.actionError.value" class="text-amber-600 dark:text-amber-300" role="alert">{{ job.actionError.value }}</span>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import Spinner from '~/components/Spinner.vue'
import { useResponseI18n } from '~/composables/useResponseI18n'
import { RUN_IN_BACKGROUND_AFTER_S, useToolJob, type ToolJobStatus } from '~/composables/useToolJob'

const props = defineProps<{
  toolExecution: any
  reportId?: string | null
  // The viewer started the run or owns the report (the server checks again).
  canAct?: boolean
  // The run was started by a person in the app (not scheduled, a webhook or a
  // wake): only such a run offers "Run in background".
  interactive?: boolean
}>()
const emit = defineEmits<{ (e: 'finished', status: ToolJobStatus): void }>()

const { t } = useResponseI18n()

const job = useToolJob({
  reportId: () => props.reportId,
  toolExecution: () => props.toolExecution,
  onFinished: (s) => emit('finished', s),
})

const stopRequested = ref(false)
const _stop = job.stop
job.stop = async () => { await _stop(); if (!job.actionError.value) stopRequested.value = true }

// Only a step the server marked backgroundable (tool.started carries it live).
const backgroundable = computed(() => !!props.toolExecution?.backgroundable)
const showButton = computed(() =>
  !!props.canAct && props.interactive !== false && !!job.realId.value
  && job.elapsedS.value >= RUN_IN_BACKGROUND_AFTER_S,
)
// Fast steps keep a clean card: nothing until 10 s.
const visible = computed(() => {
  if (!backgroundable.value && !job.ranInBackground.value) return false
  if (job.isRunning.value) return job.elapsedS.value >= 10
  return job.isBackground.value || job.ranInBackground.value
})

const progressText = computed(() => {
  const p: any = job.progress.value
  if (!p) return ''
  if (p.message) return String(p.message)
  if (p.done != null && p.total != null) return `${Number(p.done).toLocaleString()}/${Number(p.total).toLocaleString()}${p.unit ? ' ' + p.unit : ''}`
  return ''
})

const endedIcon = computed(() => {
  const s = job.status.value
  if (s === 'success') return 'heroicons-check-circle'
  if (s === 'stopped') return 'heroicons-stop-circle'
  return 'heroicons-exclamation-triangle'
})
const endedLabel = computed(() => {
  const time = job.elapsedLabel.value
  switch (job.status.value) {
    case 'success': return t('toolJob.ranInBackground', { time })
    case 'stopped': return t('toolJob.stopped', { time })
    case 'interrupted': return t('toolJob.interrupted')
    default: return t('toolJob.failedInBackground', { time })
  }
})
</script>
