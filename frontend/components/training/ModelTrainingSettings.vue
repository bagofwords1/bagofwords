<template>
  <section class="space-y-5 training-panel" data-testid="training-settings">
    <div v-if="selected" class="flex flex-wrap items-center gap-3">
      <button type="button" class="inline-flex items-center gap-1.5 text-sm font-medium text-ink-2 hover:text-ink" data-testid="models-back" @click="emit('select', '')">
        <UIcon name="i-heroicons-arrow-left" class="size-4 rtl:rotate-180" />{{ t('common.back') }}
      </button>
      <bdi v-if="current && tab === 'data'" class="min-w-0 truncate text-sm font-semibold text-ink">{{ current.name }}</bdi>
      <UButton v-if="current && chatLink(current)" class="ms-auto" color="blue" icon="i-heroicons-chat-bubble-left-right" data-testid="test-in-chat" :to="chatLink(current)">
        {{ t('modelTraining.testChat') }}
      </UButton>
    </div>
    <div v-else class="flex flex-wrap items-center justify-between gap-3">
      <h2 class="flex items-center gap-2 text-base font-semibold text-ink">
        {{ t('connectionIndexing.runsTitle') }}
        <span v-if="loaded" class="rounded-md bg-surface-muted px-2 py-0.5 text-xs font-medium text-ink-muted">{{ runs.length }}</span>
      </h2>
      <UButton v-if="canTrain" color="blue" icon="i-heroicons-chat-bubble-left" :to="trainLink">{{ t('modelTraining.new') }}</UButton>
    </div>
    <p v-if="error" class="text-sm text-red-600" role="alert">{{ error }}</p>
    <template v-if="current">
      <div class="flex gap-5 border-b border-line text-sm" role="tablist">
        <button v-for="item in tabs" :key="item.id" type="button" role="tab" :aria-selected="tab === item.id" :data-testid="'model-tab-' + item.id"
          class="-mb-px border-b-2 pb-2 font-medium" :class="tab === item.id ? 'border-blue-600 text-ink' : 'border-transparent text-ink-muted hover:text-ink'"
          @click="tab = item.id">{{ item.label }}</button>
      </div>
      <ModelTrainingCard v-if="tab === 'overview'" :key="current.id" :initial="current">
        <TryDecision v-if="current.recipe.model_type === 'decision' && ['trained', 'ready'].includes(current.status)" :run="current" />
        <ModelScope :run="current" @changed="reload(); emit('changed')" />
      </ModelTrainingCard>
      <TrainingDataset v-else :key="current.id" :run="current" :twins="twins" full @select="emit('select', $event)" />
    </template>
    <div v-else-if="!selected && runs.length" class="overflow-x-auto rounded-xl border border-line">
      <table class="w-full text-sm" data-testid="model-list">
        <thead class="bg-surface-subtle text-xs text-ink-muted">
          <tr>
            <th class="px-4 py-2.5 text-start font-medium">{{ t('modelTraining.model') }}</th>
            <th class="px-4 py-2.5 text-start font-medium">{{ t('evals.runs.colStatus') }}</th>
            <th class="px-4 py-2.5 text-end font-medium">{{ t('modelTraining.score') }}</th>
            <th class="wide px-4 py-2.5 text-start font-medium">{{ t('monitoring.cost.tabAgents') }}</th>
            <th class="wide px-4 py-2.5 text-end font-medium">{{ t('reports.columnCreated') }}</th>
          </tr>
        </thead>
        <tbody class="divide-y divide-line">
          <tr v-for="r in runs" :key="r.id" class="cursor-pointer hover:bg-surface-subtle" @click="emit('select', r.id)">
            <td class="px-4 py-3">
              <button type="button" class="text-start font-medium text-ink"><bdi class="line-clamp-2">{{ r.name }}</bdi></button>
              <p class="text-xs text-ink-muted"><bdi>{{ r.recipe.base_model?.split('/').pop() }}</bdi></p>
            </td>
            <td class="whitespace-nowrap px-4 py-3 text-ink-2">
              <span class="me-1.5 inline-block size-1.5 rounded-full align-middle" :class="dot(r.status)" />{{ t('modelTraining.' + r.status) }}
            </td>
            <td class="px-4 py-3 text-end tabular-nums text-ink">{{ score(r) }}</td>
            <td class="wide px-4 py-3">
              <div class="flex items-center gap-1.5">
                <UTooltip v-for="agent in r.agents.slice(0, 4)" :key="agent.id" :text="agent.name">
                  <DataSourceIcon :type="agent.type" :icon-token="agent.icon_token" class="h-4 w-auto" />
                </UTooltip>
                <span v-if="r.agents.length > 4" class="text-xs text-ink-muted">+{{ r.agents.length - 4 }}</span>
              </div>
            </td>
            <td class="wide whitespace-nowrap px-4 py-3 text-end text-xs text-ink-muted"><time v-if="r.created_at">{{ trainingTime(r.created_at, true) }}</time></td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-else-if="!selected && loaded && !error" class="grid justify-items-center gap-3 rounded-xl border border-dashed border-line py-16 text-sm text-ink-muted">
      <UIcon name="i-heroicons-chart-bar" class="size-8" />{{ t('modelTraining.empty') }}
    </div>
  </section>
</template>
<script setup lang="ts">
import { useTrainingTime } from '~/composables/useTrainingTime'
import DataSourceIcon from '~/components/DataSourceIcon.vue'
import { modelChatLink as chatLink } from '~/utils/modelChat'
import ModelScope from './ModelScope.vue'
import TrainingDataset from './TrainingDataset.vue'
import TryDecision from './TryDecision.vue'
import ModelTrainingCard from './ModelTrainingCard.vue'
const { t, locale } = useI18n()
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
const trainLink = computed(() => ({path:'/sessions/new', query:{mode:'training',folder:folder.value || undefined}}))
const current = computed(() => selected.value ? runs.value.find(r => r.id === selected.value) : null)
const tab = ref<'overview' | 'data'>('overview')
watch(selected, () => { tab.value = 'overview' })
const tabs = computed(() => [
  { id: 'overview' as const, label: t('agentFlyout.overview') },
  { id: 'data' as const, label: t('nav.data') },
])
// Runs trained on exactly the same rows: their scores compare directly.
const twins = computed(() => current.value?.recipe.dataset_version
  ? all.value.filter(r => r.id !== current.value.id && r.recipe.dataset_version === current.value.recipe.dataset_version) : [])
function score(run: any) {
  const e = run.metrics?.evaluation
  return e?.total ? new Intl.NumberFormat(locale.value, { style: 'percent', maximumFractionDigits: 1 }).format(e.correct / e.total) : '—'
}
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
@container (max-width: 640px) {
  .wide { display: none; }
}
</style>
