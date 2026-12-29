<template>
  <section
    v-if="run"
    class="training-card min-w-0 overflow-hidden rounded-xl border border-line bg-surface text-sm shadow-sm"
    :class="{ 'my-3': !initial }"
    data-testid="model-training-card"
  >
    <header class="flex items-start gap-3 px-5 pt-5">
      <div class="min-w-0 grow">
        <h3 class="break-words font-semibold leading-5 text-ink" :class="{ 'text-base': initial }"><bdi>{{ run.name }}</bdi></h3>
        <p v-if="run.recipe?.question" class="mt-1 text-ink-2"><bdi>{{ run.recipe.question }}</bdi></p>
        <p class="mt-1 text-xs text-ink-muted">
          <bdi>{{ baseModel }}</bdi>
          <span v-if="run.status === 'ready' && m.health === 'healthy'" class="text-emerald-700 dark:text-emerald-300"> · {{ t('modelTraining.healthy') }}</span>
        </p>
      </div>
      <span class="flex shrink-0 items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium" :class="statusStyle">
        <span class="size-1.5 rounded-full bg-current" :class="{ 'animate-pulse': run.status === 'training' }" />
        {{ t('modelTraining.' + run.status) }}
      </span>
    </header>
    <div class="space-y-5 p-5">
      <ul v-if="notices.length" class="space-y-1.5 text-xs" role="status">
        <li v-for="item in notices" :key="item.text" class="flex items-start gap-1.5"
          :class="item.severe ? 'text-red-600 dark:text-red-400' : 'text-amber-700 dark:text-amber-300'">
          <UIcon name="i-heroicons-exclamation-triangle" class="size-4 shrink-0" />{{ item.text }}
        </li>
      </ul>
      <div v-if="progress" class="space-y-2" aria-live="polite">
        <div class="flex items-center justify-between gap-3 text-xs tabular-nums text-ink-2">
          <span>{{ progress.label }}</span>
          <span v-if="progress.left">≈ {{ progress.left }}</span>
        </div>
        <div class="h-2 overflow-hidden rounded-full bg-surface-muted" role="progressbar"
          :aria-label="t('modelTraining.training')" :aria-valuenow="Math.round(progress.share)" aria-valuemax="100">
          <div class="h-full rounded-full bg-blue-600 transition-all" :class="{ 'animate-pulse': !progress.share }"
            :style="{ width: (progress.share || 12) + '%' }" />
        </div>
      </div>
      <dl class="headline grid grid-cols-2 gap-x-6 gap-y-4">
        <div v-for="item in headline" :key="item.key" class="min-w-0">
          <dt class="text-xs text-ink-muted">{{ t('modelTraining.' + item.key) }}</dt>
          <dd class="mt-1 text-xl font-semibold tabular-nums tracking-tight text-ink"><bdi>{{ item.value }}</bdi></dd>
          <dd v-if="item.note" class="text-xs tabular-nums text-ink-muted"><bdi>{{ item.note }}</bdi></dd>
        </div>
      </dl>
      <TrainingDataset v-if="run.status === 'draft'" :key="run.id" :run="run" />
      <div v-if="m.benchmarks?.length" class="overflow-auto">
        <table class="w-full text-xs tabular-nums text-ink-2">
          <thead>
            <tr class="text-end text-ink-muted">
              <th class="py-2 text-start font-medium">{{ t('modelTraining.model') }}</th>
              <th class="px-2 text-end font-medium">{{ t('modelTraining.evalResults') }}</th>
              <th class="px-2 text-end font-medium">{{ t('evals.runs.colDuration') }}</th>
              <th class="wide px-2 text-end font-medium">{{ t('modelTraining.endToEnd') }}</th>
              <th class="py-2 text-end font-medium">{{ t('monitoring.cost.metricCost') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in m.benchmarks" :key="row.eval_run_id" class="border-t border-line text-end">
              <td class="min-w-24 py-3 text-start font-medium text-ink">
                <bdi>{{ row.name }}</bdi>
                <p v-if="row.status === 'in_progress'" class="text-blue-600">{{ t('modelTraining.running') }}</p>
                <p v-else-if="row.verified !== row.total" class="text-amber-600">{{ t('modelTraining.partial') }}</p>
              </td>
              <td class="whitespace-nowrap px-2">
                <span v-if="row.verified" class="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 font-medium"
                  :class="row.passed === row.total ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300' : 'bg-amber-50 text-amber-800 dark:bg-amber-950 dark:text-amber-300'">
                  <UIcon :name="row.passed === row.total ? 'i-heroicons-check-circle' : 'i-heroicons-exclamation-circle'" />
                  <bdi>{{ row.passed || 0 }} / {{ row.total }}</bdi>
                </span>
                <span v-else>—</span>
              </td>
              <td class="whitespace-nowrap px-2">{{ row.seconds ? num(row.seconds) + ' s' : '—' }}</td>
              <td class="wide px-2">{{ row.tokens_per_second ? num(row.tokens_per_second) : '—' }}</td>
              <td>{{ row.cost_usd != null ? money(row.cost_usd) : '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <ModelComparisons
        v-if="run.recipe?.model_type === 'decision'"
        :key="run.id"
        :run="run"
        @requested="watchComparison"
      />
      <slot />
      <details class="group/details border-t border-line pt-4" data-testid="training-details">
        <summary class="flex cursor-pointer list-none items-center gap-1.5 text-xs font-medium text-ink-2 hover:text-ink [&::-webkit-details-marker]:hidden">
          <UIcon name="i-heroicons-chevron-right" class="size-3.5 text-ink-muted transition-transform group-open/details:rotate-90 rtl:-scale-x-100" />
          {{ t('agentsPage.details') }}
        </summary>
        <div class="space-y-5 pt-4">
          <TrainingLoss v-if="curve.length" :curve="curve" />
          <TrainingDataset v-if="run.status !== 'draft' && !initial" :key="run.id" :run="run" />
          <dl class="facts grid gap-x-8 text-xs">
            <div v-for="item in facts" :key="item.name" class="flex justify-between gap-4 border-b border-line py-2">
              <dt class="text-ink-muted">{{ item.name }}</dt>
              <dd class="max-w-[65%] shrink-0 text-end tabular-nums text-ink"><bdi>{{ item.value }}</bdi></dd>
            </div>
          </dl>
        </div>
      </details>
    </div>
    <footer v-if="run.can_train || run.can_manage" class="flex flex-wrap items-center gap-2 border-t border-line px-5 py-3 text-xs">
      <NuxtLink v-if="!initial" :to="'/agents/models/' + run.id" class="inline-flex items-center gap-1.5 font-medium text-ink-2 hover:text-blue-600">
        <UIcon name="i-heroicons-cpu-chip" class="size-4" />{{ t('monitoring.cost.tabModels') }}
      </NuxtLink>
      <NuxtLink v-if="initial && run.report_id && run.is_author !== false" :to="'/sessions/' + run.report_id" class="inline-flex items-center gap-1.5 font-medium text-ink-2 hover:text-blue-600">
        <UIcon name="i-heroicons-chat-bubble-left" class="size-4" />{{ t('modelTraining.open') }}
      </NuxtLink>
      <NuxtLink v-if="!initial && modelChatLink(run)" :to="modelChatLink(run)!" class="inline-flex items-center gap-1.5 font-medium text-blue-600 hover:text-blue-700">
        <UIcon name="i-heroicons-chat-bubble-left-right" class="size-4" />{{ t('modelTraining.testChat') }}
      </NuxtLink>
      <UButton v-if="m.exported && run.can_manage !== false" class="ms-auto" color="gray" size="xs" icon="i-heroicons-arrow-down-tray" :loading="downloading" @click="download">
        {{ t('modelTraining.download') }}
      </UButton>
    </footer>
  </section>
  <p v-else-if="error" class="my-2 text-xs text-ink-muted" role="status">{{ error }}</p>
</template>
<script setup lang="ts">
import { modelChatLink } from '~/utils/modelChat'
import TrainingLoss from './TrainingLoss.vue'
import TrainingDataset from './TrainingDataset.vue'
import { useTrainingTime } from '~/composables/useTrainingTime'
import ModelComparisons from './ModelComparisons.vue'
const props = defineProps<{ toolExecution?: any; initial?: any }>()
const { t, locale } = useI18n()
const { isModelTrainingEnabled } = useOrgSettings()
const snapshot = computed(() => isModelTrainingEnabled.value ? props.initial || props.toolExecution?.result_json : null)
const live = ref<any>(null)
const run = computed(() => (live.value?.id === snapshot.value?.id ? live.value : null))
const m = computed(() => run.value?.metrics || {})
const total = computed(() => Object.values<number>(m.value.samples || {}).reduce((a, b) => a + b, 0))
const curve = computed<any[]>(() => m.value.curve || [])
const statusStyle = computed(() => {
  const status = run.value?.status
  if (['ready', 'trained'].includes(status)) return 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300'
  if (['failed', 'deployment_failed'].includes(status)) return 'bg-red-50 text-red-700 dark:bg-red-950 dark:text-red-300'
  if (['stopped', 'draft', 'retired'].includes(status)) return 'bg-surface-muted text-ink-2'
  return 'bg-blue-50 text-blue-700 dark:bg-blue-950 dark:text-blue-300'
})
const last = computed(() => curve.value.at(-1) || {})
const num = (v: number) => new Intl.NumberFormat(locale.value, { maximumFractionDigits: 2 }).format(v)
const money = (v: number) =>
  new Intl.NumberFormat(locale.value, {
    style: 'currency',
    currency: 'USD',
    maximumFractionDigits: Math.abs(v) < 0.01 ? 5 : Math.abs(v) < 1 ? 3 : 2,
  }).format(v)
const percent = (v: number) => new Intl.NumberFormat(locale.value, { style: 'percent', maximumFractionDigits: 1 }).format(v)
const trainingTime = useTrainingTime()
const isDecision = computed(() => run.value?.recipe?.model_type === 'decision')
const baseModel = computed(() => run.value?.recipe?.base_model?.split('/').pop())
type Tile = { key: string; value: string; note?: string }

// Only what needs a decision before spending or using the model.
const notices = computed(() => {
  const counted = (key: string, n: number) => t('modelTraining.' + key) + ' · ' + num(n)
  return [
    { severe: true, text: run.value.failure || error.value },
    { severe: true, text: !run.value.failure && m.value.health === 'unavailable' && t('modelTraining.trainingUnavailable') },
    { severe: true, text: m.value.flagged && counted('flagged', m.value.flagged) },
    { severe: false, text: run.value.status === 'draft' && m.value.other_harness && t('modelTraining.mismatch', { n: m.value.other_harness }) },
    { severe: false, text: run.value.status === 'draft' && m.value.low_confidence && counted('uncertain', m.value.low_confidence) },
    { severe: false, text: m.value.exported === false && t('modelTraining.exportFailed') },
  ].filter(item => item.text)
})

function duration(seconds: number) {
  const minutes = seconds >= 90
  return new Intl.NumberFormat(locale.value, { style: 'unit', unit: minutes ? 'minute' : 'second', maximumFractionDigits: 0 })
    .format(Math.ceil(minutes ? seconds / 60 : seconds))
}
const progress = computed(() => {
  if (run.value.status !== 'training') return null
  const step = last.value.step || 0
  const encoding = isDecision.value && !step
  const done = encoding ? m.value.encoded || 0 : step
  const all = (encoding ? total.value : m.value.total_steps || last.value.total_steps) || 1
  const elapsed = run.value.started_at ? (Date.now() - Date.parse(run.value.started_at + 'Z')) / 1000 : 0
  const left = m.value.eta_seconds || (done && !encoding ? elapsed * (all - done) / done : 0)
  return {
    share: Math.min(100, 100 * done / all),
    label: !done && !encoding ? t('modelTraining.training')
      : t(encoding ? 'modelTraining.encoding' : 'traceModal.subAgents.steps') + ' · ' + num(done) + ' / ' + num(all),
    left: left > 0 ? duration(left) : '',
  }
})

const accuracyKey = computed(() => {
  const origin = run.value.recipe.label_source
  return origin === 'teacher' ? 'agreement' : ['outcome', 'reviewed'].includes(origin) ? 'accuracyPct' : 'labelMatch'
})
const score = (key: string, row: any): Tile => ({ key, value: percent(row.correct / row.total), note: num(row.correct) + ' / ' + num(row.total) })
// The number to beat: today's model when it was measured, else the untrained floor.
const reference = computed<Tile | null>(() => {
  const evaluation = m.value.evaluation
  if (!isDecision.value) return evaluation?.base?.total ? score('baseAccuracy', evaluation.base) : null
  if (evaluation.baseline?.total) return score('baseline', evaluation.baseline)
  if (evaluation.teacher?.total && accuracyKey.value !== 'agreement') return score('teacher', evaluation.teacher)
  return evaluation.base?.total ? score('majority', evaluation.base) : null
})
const headline = computed<Tile[]>(() => {
  const spent = m.value.estimated_training_usd
  const cost = spent != null ? { key: 'cost', value: money(spent) }
    : m.value.max_training_usd != null ? { key: 'maxCost', value: money(m.value.max_training_usd) } : null
  const tiles = m.value.evaluation?.total
    ? [score(isDecision.value ? accuracyKey.value : 'accuracy', m.value.evaluation), reference.value, cost]
    : [{ key: 'examples', value: num(total.value) }, cost]
  return tiles.filter(Boolean) as Tile[]
})

// Everything else, for the person who wants to check the work.
const facts = computed(() => {
  const { recipe } = run.value
  const v = m.value
  const e = v.evaluation || {}
  const rows: [string, any][] = [
    [t('modelTraining.lastTrain'), run.value.trained_at && trainingTime(run.value.trained_at)],
    [t('harnesses.picker.title'), recipe.provider === 'tinker' && (recipe.harness_name || t('harnesses.orgDefault.name'))],
    ['LoRA', !isDecision.value && 'SFT · r' + recipe.rank],
    [t('modelTraining.examples'), e.total && num(total.value)],
    [t('modelTraining.duplicates'), v.duplicates && num(v.duplicates)],
    [t('modelTraining.uncertain'), run.value.status !== 'draft' && v.low_confidence && num(v.low_confidence)],
    [t('modelTraining.reserved'), v.reserved_evals && num(v.reserved_evals)],
    ...['teacher', 'baseline'].map((key): [string, any] => [
      t('modelTraining.' + key) + ' · ' + t('modelTraining.coverage'),
      v.coverage?.[key] != null && num(v.coverage[key]) + ' / ' + num(total.value),
    ]),
    ...(isDecision.value ? [['teacher', e.teacher], ['baseline', e.baseline], ['majority', e.base]] : [])
      .filter(([key, row]: any) => row?.total && key !== reference.value?.key)
      .map(([key, row]: any): [string, any] => [t('modelTraining.' + key), percent(row.correct / row.total) + ' · ' + num(row.correct) + ' / ' + num(row.total)]),
    ['Macro F1', e.macro_f1 != null && percent(e.macro_f1)],
    [t('modelTraining.auc'), e.auc != null && num(e.auc)],
    [t('modelTraining.latency'), e.latency_ms != null && num(e.latency_ms) + ' ms'],
    [t('modelTraining.perThousand'), v.cost_per_1000_usd != null && money(v.cost_per_1000_usd)],
    [t('modelTraining.generation'), e.generation_tokens_per_second != null && num(e.generation_tokens_per_second)],
    [t('modelTraining.speed'), (v.encoding_tokens_per_second ?? last.value.tokens_per_second) != null && num(v.encoding_tokens_per_second ?? last.value.tokens_per_second)],
    [t('modelTraining.probe'), v.probe_tokens_per_second && num(v.probe_tokens_per_second)],
    [t('modelTraining.computeOnly'), recipe.compute_hourly_usd && money(recipe.compute_hourly_usd) + '/h'],
    [t('modelTraining.endpoint_hourly_usd'), v.endpoint_hourly_usd && money(v.endpoint_hourly_usd)],
    [t('modelTraining.roi'), v.projected_roi_pct != null && num(v.projected_roi_pct) + '% · ' + num(v.monthly_cases) + ' ' + t('modelTraining.monthly')],
    [t('modelTraining.savings'), v.projected_monthly_savings_usd != null && money(v.projected_monthly_savings_usd)],
    [t('modelTraining.breakeven'), v.break_even_cases && num(v.break_even_cases)],
  ]
  return rows.filter(([, value]) => value).map(([name, value]) => ({ name, value }))
})
const downloading = ref(false)
async function download() {
  downloading.value = true
  try {
    await saveAdapter()
  } finally {
    downloading.value = false
  }
}
async function saveAdapter() {
  const response = await useMyFetch<Blob>('/model-training/runs/' + run.value.id + '/adapter', { responseType: 'blob' })
  if (!response.data.value || response.error.value) {
    error.value = t('modelTraining.refreshError')
    return
  }
  const anchor = document.createElement('a')
  anchor.href = URL.createObjectURL(response.data.value)
  anchor.download = 'adapter-' + run.value.id + '.zip'
  anchor.click()
  setTimeout(() => URL.revokeObjectURL(anchor.href), 30000)
}
const error = ref('')
let timer: ReturnType<typeof setTimeout>
let version = 0
let waitUntil = 0
function watchComparison() {
  waitUntil = Date.now() + 60000
  clearTimeout(timer)
  void poll(run.value.id, ++version)
}
async function poll(id: string, token: number) {
  if (!id || token !== version) return
  try {
    const result = await useMyFetch<any>('/model-training/runs/' + id)
    if (token !== version) return
    if (result.error.value) throw result.error.value
    const previous = live.value?.metrics?.comparisons
    live.value = result.data.value
    if (waitUntil && JSON.stringify(previous) !== JSON.stringify(live.value?.metrics?.comparisons))
      waitUntil = 0
    error.value = ''
  } catch (failure: any) {
    if (token !== version) return
    if ([401, 402, 403, 404].includes(failure?.statusCode || failure?.status)) {
      live.value = null
      return
    }
    error.value = t('modelTraining.refreshError')
  }
  if (
    token === version &&
    (error.value || Date.now() < waitUntil ||
      m.value.benchmarks?.some((row: any) => row.status === 'in_progress') ||
      Object.values<any>(m.value.comparisons || {}).some(row => ['queued', 'running'].includes(row.status)) ||
      ['submitting', 'training', 'deploying', 'retiring'].includes(run.value?.status))
  )
    timer = setTimeout(() => poll(id, token), run.value?.recipe?.model_type === 'decision' ? 1250 : 5000)
}
watch(
  () => [snapshot.value?.id, snapshot.value?.status, snapshot.value?.metrics?.comparisons],
  () => {
    clearTimeout(timer)
    version++
    if (snapshot.value?.id) void poll(snapshot.value.id, version)
  },
  { immediate: true },
)
onBeforeUnmount(() => {
  version++
  clearTimeout(timer)
})
</script>

<style scoped>
.training-card { container-type: inline-size; }
@container (max-width: 459px) {
  .wide { display: none; }
}
@container (min-width: 460px) {
  .headline { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .facts { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
