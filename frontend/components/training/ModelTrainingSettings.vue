<template>
  <section class="space-y-5 training-panel" data-testid="training-settings">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <h2 class="flex items-center gap-2 text-base font-semibold text-ink">
        {{ t('connectionIndexing.runsTitle') }}
        <span v-if="loaded" class="rounded-md bg-surface-muted px-2 py-0.5 text-xs font-medium text-ink-muted">{{ runs.length }}</span>
      </h2>
      <div class="flex items-center gap-2">
        <UButton v-if="canTrain" color="blue" icon="i-heroicons-chat-bubble-left" :to="chatLink">{{ t('modelTraining.new') }}</UButton>
      </div>
    </div>
    <p v-if="error" class="text-sm text-red-600" role="alert">{{ error }}</p>
    <div v-if="runs.length" class="grid min-w-0 items-start gap-5 training-grid">
      <div class="flex max-h-[65vh] gap-1 overflow-auto run-list">
        <button v-for="r in runs" :key="r.id" class="min-w-52 rounded-lg border p-3 text-start transition-colors run-row"
          :class="current?.id === r.id ? 'border-blue-200 bg-blue-50/70 dark:border-blue-800 dark:bg-blue-950/40' : 'border-transparent hover:bg-surface-subtle'"
          :aria-pressed="current?.id === r.id" @click="emit('select', r.id)">
          <bdi class="line-clamp-2 text-sm font-medium leading-5 text-ink">{{ r.name }}</bdi>
          <div class="my-1.5 truncate text-xs text-ink-muted">{{ r.recipe?.model_type === 'decision' ? t('modelTraining.decision') : r.recipe?.base_model?.split('/').pop() }}</div>
          <div class="flex items-center gap-1.5 text-xs text-ink-2">
            <span class="size-1.5 rounded-full" :class="dot(r.status)" />{{ t('modelTraining.' + r.status) }}
            <time v-if="r.created_at" class="ms-auto text-ink-muted">{{ trainingTime(r.created_at, true) }}</time>
          </div>
        </button>
      </div>
      <div v-if="current" :key="current.id" class="min-w-0 space-y-4">
        <ModelScope :run="current" @changed="reload(); emit('changed')" />
        <ModelTrainingCard :initial="current" />
      </div>
    </div>
    <div v-else-if="loaded && !error" class="grid justify-items-center gap-3 rounded-xl border border-dashed border-line py-16 text-sm text-ink-muted">
      <UIcon name="i-heroicons-chart-bar" class="size-8" />{{ t('modelTraining.empty') }}
    </div>
  </section>
</template>
<script setup lang="ts">
import { useTrainingTime } from '~/composables/useTrainingTime'
import ModelScope from './ModelScope.vue'
import ModelTrainingCard from './ModelTrainingCard.vue'
const { t } = useI18n()
const trainingTime = useTrainingTime()
const props = defineProps<{ run: string; folder: string }>()
const emit = defineEmits<{ select: [id: string]; changed: [] }>()
const dot = (status: string) => {
  if (['ready', 'trained'].includes(status)) return 'bg-emerald-500'
  if (['failed', 'deployment_failed'].includes(status)) return 'bg-red-500'
  return ['stopped', 'retired', 'draft'].includes(status) ? 'bg-gray-400' : 'bg-blue-500 animate-pulse'
}
const loaded = ref(false)
const error = ref('')
const selected = computed(() => props.run)
const all = ref<any[]>([])
const folder = computed(() => props.folder)
const runs = computed(() => all.value.filter(run =>
  (!folder.value || run.recipe.folder_ids?.includes(folder.value) || run.folder_ids?.includes(folder.value))))
const { isTrainingModeEnabled } = useOrgSettings()
const canTrain = computed(() => isTrainingModeEnabled.value && useCan('create_reports') && (folder.value ? useCan('train_models',{type:'folder',id:folder.value}) : useCanAny('train_models','data_source') || useCanAny('train_models','folder')))
const chatLink = computed(() => ({path:'/reports/new', query:{mode:'training',folder:folder.value || undefined}}))
const current = computed(() => selected.value ? runs.value.find(r => selected.value === r.id)
  : runs.value.find(r => ['training', 'deploying', 'submitting'].includes(r.status))
  || runs.value[0])
let mounted = true
let refreshTimer: ReturnType<typeof setTimeout>

function scheduleActiveRuns() {
  if (!mounted) return
  const active = runs.value.filter((run) =>
    ['submitting', 'training', 'deploying', 'retiring'].includes(run.status) || run.metrics?.benchmarks?.some((row: any) => row.status === 'in_progress'),
  )
  if (!active.length) return
  refreshTimer = setTimeout(async () => {
    await Promise.all(
      active.map(async (run) => {
        const result = await useMyFetch<any>('/model-training/runs/' + run.id)
        if (!mounted) return
        if (result.data.value) Object.assign(run, result.data.value)
        else if ([401, 402, 403, 404].includes(result.error.value?.statusCode || 0))
          all.value = all.value.filter((item) => item.id !== run.id)
      }),
    )
    scheduleActiveRuns()
  }, 10000)
}
onBeforeUnmount(() => {
  mounted = false
  clearTimeout(refreshTimer)
})
onMounted(reload)
async function reload() {
  clearTimeout(refreshTimer)
  error.value = ''
  const list = await useMyFetch<any[]>('/model-training/runs')
  if (list.error.value) error.value = t('modelTraining.refreshError')
  all.value = list.data.value || []
  loaded.value = true
  scheduleActiveRuns()
  if (selected.value && !all.value.some(run => run.id === selected.value)) error.value = t('modelTraining.refreshError')
}
</script>

<style scoped>
.training-panel { container-type: inline-size; }
@container (min-width: 760px) {
  .training-grid { grid-template-columns: minmax(205px, 25%) minmax(0, 1fr); }
  .run-list { flex-direction: column; }
  .run-row { min-width: 0; }
}
</style>
