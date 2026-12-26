<template>
  <section
    v-if="run"
    class="training-card min-w-0 overflow-hidden rounded-xl border border-line bg-surface text-sm shadow-sm"
    :class="{ 'my-3': !initial }"
    data-testid="model-training-card"
  >
    <header class="flex items-start gap-3 px-5 pt-5">
      <div class="grid size-10 shrink-0 place-items-center rounded-xl bg-blue-50 text-blue-600 dark:bg-blue-950 dark:text-blue-300">
        <UIcon name="i-heroicons-cpu-chip" class="size-6" />
      </div>
      <div class="min-w-0 grow">
        <h3 class="break-words font-semibold leading-5 text-ink" :class="{ 'text-base': initial }" dir="auto">{{ run.name }}</h3>
        <div class="mt-1 flex flex-wrap items-center gap-x-1.5 text-xs text-ink-muted">
          <bdi>{{ run.recipe?.base_model?.split('/').pop() }}</bdi>
          <span v-if="run.recipe?.model_type === 'decision'">→ {{ run.recipe.target_column }}</span>
          <template v-else>
            <span v-if="run.recipe?.provider === 'tinker'">· Tinker · SFT</span>
            <span>· LoRA r{{ run.recipe?.rank }}</span>
          </template>
        </div>
      </div>
      <span class="flex shrink-0 items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium" :class="statusStyle">
        <span class="size-1.5 rounded-full bg-current" :class="{ 'animate-pulse': run.status === 'training' }" />
        {{ t('modelTraining.' + run.status) }}
      </span>
    </header>
    <div class="space-y-5 p-5">
      <div v-if="run.recipe?.provider === 'tinker'" class="space-y-3">
        <div class="flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-ink-2">
          <span class="inline-flex min-w-0 items-center gap-1.5" :title="t('harnesses.picker.title')">
            <UIcon name="i-heroicons-adjustments-horizontal" class="size-4 shrink-0 text-ink-muted" />
            <bdi class="truncate">{{ run.recipe.harness_name || t('harnesses.orgDefault.name') }}</bdi>
          </span>
          <span class="inline-flex items-center gap-1.5"><UIcon name="i-heroicons-queue-list" class="size-4 text-ink-muted" />{{ t('modelTraining.actions', { n: m.supervised_actions }) }}</span>
          <span v-if="m.health" :title="m.probe_tokens_per_second ? t('modelTraining.probe') + ' · ' + num(m.probe_tokens_per_second) : ''" class="ms-auto inline-flex items-center gap-1" :class="m.health === 'healthy' ? 'text-emerald-700 dark:text-emerald-300' : 'text-red-600'">
            <UIcon :name="m.health === 'healthy' ? 'i-heroicons-check-circle' : 'i-heroicons-exclamation-circle'" class="size-4" />
            {{ t(m.health === 'healthy' ? 'modelTraining.healthy' : 'modelTraining.trainingUnavailable') }}
          </span>
        </div>
        <p v-if="m.other_harness" class="text-xs text-amber-700 dark:text-amber-300">{{ t('modelTraining.mismatch', { n: m.other_harness }) }}</p>
        <p v-if="m.exported === false" class="text-xs text-amber-700 dark:text-amber-300">{{ t('modelTraining.exportFailed') }}</p>
        <div v-if="run.status === 'training'" class="h-1.5 overflow-hidden rounded-full bg-surface-muted" role="progressbar"
          :aria-label="t('modelTraining.training')" :aria-valuenow="last.step" :aria-valuemax="m.total_steps || 1">
          <div class="h-full rounded-full bg-teal-600 transition-all" :class="{ 'animate-pulse': !last.step }"
            :style="{ width: last.step ? 100 * last.step / m.total_steps + '%' : '18%' }" />
        </div>
      </div>
      <div v-if="run.recipe?.question" class="space-y-1">
        <h4 class="font-medium text-ink" v-text-dir>{{ run.recipe.question }}</h4>
        <div class="flex flex-wrap gap-1.5">
          <code v-for="col in run.recipe.input_columns" :key="col" class="rounded bg-surface-muted px-1.5 py-0.5 text-xs text-ink-2">{{ col }}</code>
        </div>
      </div>
      <div v-if="labels.length" class="space-y-2">
        <div class="flex h-2 overflow-hidden rounded-full bg-surface-muted" aria-hidden="true">
          <div v-for="(entry,i) in labels" :key="entry.name" :style="{width: entry.share, backgroundColor: colors[i % colors.length]}" />
        </div>
        <div class="flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-2">
          <span v-for="(entry,i) in labels" :key="entry.name" class="flex items-center gap-1.5">
            <span class="size-2 rounded-full" :style="{backgroundColor: colors[i % colors.length]}" />
            <bdi>{{ entry.name }}</bdi><strong class="tabular-nums">{{ num(entry.n) }}</strong>
          </span>
        </div>
      </div>
      <div v-if="m.coverage && Object.keys(m.coverage).length" class="flex flex-wrap gap-4 text-xs text-ink-muted">
        <span v-for="(count, name) in m.coverage" :key="name">
          {{ t('modelTraining.' + name) }} · {{ t('modelTraining.coverage') }} <bdi>{{ count }} / {{ num(total) }}</bdi>
        </span>
      </div>
      <div v-if="m.duplicates || m.low_confidence || m.flagged || m.reserved_evals" class="flex flex-wrap gap-3 text-xs text-ink-muted">
        <span v-if="m.reserved_evals">{{ t('modelTraining.reserved') }} · {{ num(m.reserved_evals) }}</span>
        <span v-if="m.duplicates">{{ t('modelTraining.duplicates') }} · {{ num(m.duplicates) }}</span>
        <span v-if="m.low_confidence" class="text-amber-700">{{ t('modelTraining.uncertain') }} · {{ num(m.low_confidence) }}</span>
        <span v-if="m.flagged" class="text-red-600">{{ t('modelTraining.flagged') }} · {{ num(m.flagged) }}</span>
      </div>
      <div v-if="run.status === 'training' && m.labels" aria-live="polite" class="space-y-1 text-xs text-ink-2">
        <div class="flex items-center justify-between">
          <span>{{ t('modelTraining.encoding') }} · {{ num(m.encoded || 0) }} / {{ num(total) }}</span>
          <span v-if="m.eta_seconds > 0">≈ {{ num(Math.ceil(m.eta_seconds)) }} s</span>
        </div>
        <progress class="h-1.5 w-full accent-teal-600" :value="m.encoded || 0" :max="total" />
      </div>
      <details v-if="m.samples && run.can_train !== false && (!run.recipe?.step_id || run.is_author !== false)" class="group rounded-lg border border-line" @toggle="loadExamples">
        <summary class="flex cursor-pointer list-none flex-wrap items-center gap-2 px-3 py-2.5 text-xs text-ink-2 [&::-webkit-details-marker]:hidden">
          <UIcon name="i-heroicons-chevron-right" class="size-3.5 shrink-0 text-ink-muted transition-transform group-open:rotate-90 rtl:-scale-x-100" />
          <span class="font-medium text-ink">{{ t('modelTraining.version') }}</span>
          <div dir="ltr" class="mx-2 flex h-1.5 min-w-12 grow overflow-hidden rounded-full bg-surface-muted">
            <span v-for="split in splits" :key="split.key" :class="split.color" :style="{ width: 100 * (m.samples[split.key] || 0) / Math.max(1, total) + '%' }" />
          </div>
          <span v-for="split in splits" :key="split.key" class="flex items-center gap-1.5">
            <span class="size-1.5 rounded-full" :class="split.color" />
            {{ t('modelTraining.' + split.key) }} <b class="font-medium text-ink">{{ m.samples[split.key] || 0 }}</b>
          </span>
        </summary>
        <div class="max-h-72 divide-y divide-line overflow-auto border-t border-line" data-testid="example-list">
          <p v-if="exampleError" class="p-3 text-xs text-red-600" role="alert">{{ exampleError }}</p>
          <p v-else-if="!examples.length" class="p-3 text-xs text-ink-muted">{{ t('modelTraining.loadingModels') }}</p>
          <details v-for="(pair, i) in examples" :key="i" class="group/item text-xs">
            <summary class="flex cursor-pointer items-center gap-2 px-3 py-3 hover:bg-surface-subtle [&::-webkit-details-marker]:hidden">
              <span class="grid size-5 shrink-0 place-items-center rounded bg-surface-muted tabular-nums text-ink-muted">{{ i + 1 }}</span>
              <bdi class="min-w-0 grow font-medium text-ink">{{ pair.find((entry: any) => entry.role === 'user')?.content }}</bdi>
              <UIcon name="i-heroicons-chevron-down" class="size-4 shrink-0 text-ink-muted group-open/item:rotate-180" />
            </summary>
            <div class="space-y-2 px-3 pb-3 text-ink-2">
              <template v-for="(message, j) in pair" :key="j">
                <details v-if="message.tool_calls?.length || message.role === 'tool'" class="rounded-md bg-surface-subtle p-2">
                  <summary class="flex cursor-pointer items-center gap-2 text-ink-2">
                    <UIcon :name="message.role === 'tool' ? 'i-heroicons-arrow-turn-down-right' : 'i-heroicons-wrench-screwdriver'" class="size-3.5 shrink-0 text-ink-muted" />
                    <code class="text-blue-600 dark:text-blue-300">{{ message.name || message.tool_calls?.[0]?.function?.name }}</code>
                    <span class="truncate">{{ message.tool_calls?.[0]?.function?.arguments?.title }}</span>
                    <span v-if="message.role === 'tool' || message.train === false" class="ms-auto shrink-0 text-ink-muted">{{ t('modelTraining.contextOnly') }}</span>
                    <UIcon name="i-heroicons-code-bracket" class="ms-auto size-4 shrink-0 text-ink-muted" />
                  </summary>
                  <pre dir="ltr" class="mt-2 max-h-44 overflow-auto whitespace-pre-wrap break-all text-2xs">{{ formatted(message.tool_calls || message.content) }}</pre>
                </details>
                <p v-else-if="message !== pair.find((entry: any) => entry.role === 'user')" class="whitespace-pre-wrap break-words leading-5" dir="auto">
                  <strong class="me-1 font-medium text-ink">{{ message.role }}</strong>
                  <span v-if="message.train === false" class="text-amber-700">{{ t('modelTraining.contextOnly') }}</span> {{ message.content }}
                </p>
              </template>
            </div>
          </details>
          <p v-if="run.recipe?.dataset_version" class="px-3 py-2 font-mono text-2xs text-ink-muted">{{ run.recipe.dataset_version }}</p>
        </div>
      </details>
      <dl class="grid grid-cols-2 gap-y-3 rounded-lg bg-surface-subtle py-3"
        :class="metrics.length > 2 ? 'training-metrics' : ''">
        <div v-for="item in metrics" :key="item.key" class="min-w-0 px-3 sm:px-4">
          <dt class="text-xs text-ink-muted">{{ item.key === 'F1' ? 'Macro F1' : t('modelTraining.' + item.key) }}</dt>
          <dd class="mt-1.5 text-xl font-semibold leading-tight tabular-nums tracking-tight text-ink">{{ item.value }}</dd>
          <dd v-if="item.coverage" class="mt-1 text-xs text-ink-muted">
            {{ t('modelTraining.coverage') }} <bdi>{{ item.coverage }}</bdi>
          </dd>
        </div>
      </dl>
      <TrainingLoss v-if="curve.length" :curve="curve" />
      <p v-if="run.recipe?.compute_hourly_usd" class="text-xs text-ink-muted">
        {{ t('modelTraining.computeOnly') }} · {{ money(run.recipe.compute_hourly_usd) }}/h
      </p>
      <div v-if="m.projected_roi_pct != null" class="border-t border-line pt-3 text-xs text-ink-muted">
        {{ t('modelTraining.roi') }} <strong class="text-ink">{{ num(m.projected_roi_pct) }}%</strong> ·
        {{ num(m.monthly_cases) }} {{ t('modelTraining.monthly') }}
        <template v-if="m.baseline_cost_per_case_usd"> · {{ t('modelTraining.baseline') }} <bdi>{{ money(m.baseline_cost_per_case_usd) }}</bdi></template>
        <template v-if="m.endpoint_hourly_usd"> · 730 h × {{ money(m.endpoint_hourly_usd) }}</template>
        <template v-if="m.projected_monthly_savings_usd != null"> · {{ t('modelTraining.savings') }} {{ money(m.projected_monthly_savings_usd) }}</template>
        <template v-if="m.break_even_cases"> · {{ t('modelTraining.breakeven') }} {{ num(m.break_even_cases) }}</template>
      </div>
      <div v-if="m.benchmarks?.length" class="overflow-auto">
        <table class="w-full text-xs tabular-nums text-ink-2">
          <thead>
            <tr class="text-end text-ink-muted">
              <th class="py-2 text-start font-medium">{{ t('modelTraining.model') }}</th>
              <th class="px-2 text-end font-medium">{{ t('modelTraining.evalResults') }}</th>
              <th class="px-2 text-end font-medium">{{ t('evals.runs.colDuration') }}</th>
              <th class="px-2 text-end font-medium">{{ t('modelTraining.endToEnd') }}</th>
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
              <td class="px-2">{{ row.tokens_per_second ? num(row.tokens_per_second) : '—' }}</td>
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
      <p v-if="run.failure || error" class="text-xs text-red-600" role="status">{{ run.failure || error }}</p>
    </div>
    <footer v-if="run.can_train || run.can_manage" class="flex flex-wrap items-center gap-2 border-t border-line px-5 py-3 text-xs">
      <NuxtLink v-if="!initial" :to="'/agents/models/' + run.id" class="inline-flex items-center gap-1.5 font-medium text-ink-2 hover:text-blue-600">
        <UIcon name="i-heroicons-cpu-chip" class="size-4" />{{ t('monitoring.cost.tabModels') }}
      </NuxtLink>
      <NuxtLink v-if="initial && run.report_id && run.is_author !== false" :to="'/reports/' + run.report_id" class="inline-flex items-center gap-1.5 font-medium text-ink-2 hover:text-blue-600">
        <UIcon name="i-heroicons-chat-bubble-left" class="size-4" />{{ t('modelTraining.open') }}
      </NuxtLink>
      <UButton v-if="m.exported && run.can_manage !== false" class="ms-auto" color="gray" size="xs" icon="i-heroicons-arrow-down-tray" :loading="downloading" @click="download">
        {{ t('modelTraining.download') }}
      </UButton>
    </footer>
  </section>
  <p v-else-if="error" class="my-2 text-xs text-ink-muted" role="status">{{ error }}</p>
</template>
<script setup lang="ts">
import TrainingLoss from './TrainingLoss.vue'
import ModelComparisons from './ModelComparisons.vue'
const props = defineProps<{ toolExecution?: any; initial?: any }>()
const { t, locale } = useI18n()
const { isModelTrainingEnabled } = useOrgSettings()
const snapshot = computed(() => isModelTrainingEnabled.value ? props.initial || props.toolExecution?.result_json : null)
const live = ref<any>(null)
const run = computed(() => (live.value?.id === snapshot.value?.id ? live.value : null))
const m = computed(() => run.value?.metrics || {})
const colors = ['#0d9488', '#6366f1', '#e09f32', '#0284c7', '#d55c86', '#8493a8']
const total = computed(() => Object.values<number>(m.value.samples || {}).reduce((a, b) => a + b, 0))
const labels = computed(() => Object.entries<number>(m.value.labels || {}).sort((a,b) => b[1]-a[1])
  .map(([name,n]) => ({name, n, share: (100*n/total.value) + '%'})))
const curve = computed<any[]>(() => m.value.curve || [])
const splits = [
  { key: 'train', color: 'bg-blue-500' },
  { key: 'validation', color: 'bg-teal-500' },
  { key: 'test', color: 'bg-amber-400' },
]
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
    maximumFractionDigits: Math.abs(v) < 0.01 ? 5 : 3,
  }).format(v)
const metrics = computed(() => {
  const samples = m.value.samples || {}
  const data: {key: string; value: string; coverage?: string}[] = [
    {
      key: 'examples',
      value: num(Number(samples.train || 0) + Number(samples.validation || 0) + Number(samples.test || 0)),
    },
  ]
  if (m.value.encoding_tokens_per_second) data.push({key:'speed', value:num(m.value.encoding_tokens_per_second)})
  if (last.value.loss != null) data.push({ key: 'loss', value: num(last.value.loss) })
  if (last.value.tokens_per_second != null)
    data.push({ key: 'speed', value: num(last.value.tokens_per_second) })
  if (m.value.estimated_training_usd != null)
    data.push({ key: 'cost', value: money(m.value.estimated_training_usd) })
  if (m.value.max_training_usd != null && m.value.estimated_training_usd == null)
    data.push({ key: 'maxCost', value: money(m.value.max_training_usd) })
  if (run.value?.recipe?.model_type === 'decision' && m.value.evaluation?.total) {
    const evaluation = m.value.evaluation
    const percent = (value: number) => new Intl.NumberFormat(locale.value, {
      style: 'percent', maximumFractionDigits: 1,
    }).format(value)
    data.push({ key: 'majority', value: percent(evaluation.base.correct / evaluation.base.total) })
    if (evaluation.auc != null) data.push({ key: 'auc', value: num(evaluation.auc) })
    const origin = run.value.recipe.label_source
    const key = origin === 'teacher' ? 'agreement' : ['outcome','reviewed'].includes(origin) ? 'accuracyPct' : 'labelMatch'
    data.push({ key, value: percent(evaluation.correct / evaluation.total) + ' · ' + evaluation.correct + '/' + evaluation.total })
    if (evaluation.macro_f1 != null) data.push({key:'F1',value:percent(evaluation.macro_f1)})
    if (evaluation.latency_ms != null) data.push({key:'latency',value:num(evaluation.latency_ms)+' ms'})
    if (m.value.cost_per_1000_usd != null) data.push({key:'perThousand',value:money(m.value.cost_per_1000_usd)})
    for (const key of ['teacher','baseline']) {
      const score = evaluation[key]
      if (score?.total) data.push({
        key,
        value: percent(score.correct / score.total) + ' · ' + num(score.correct) + '/' + num(score.total),
        coverage: num(score.total) + '/' + num(evaluation.total),
      })
    }
    return data
  }
  if (m.value.evaluation?.base)
    data.push({
      key: 'baseAccuracy',
      value: m.value.evaluation.base.correct + ' / ' + m.value.evaluation.base.total,
    })
  if (m.value.evaluation?.total)
    data.push(
      { key: 'accuracy', value: m.value.evaluation.correct + ' / ' + m.value.evaluation.total },
      ...(m.value.evaluation.generation_tokens_per_second != null ? [{ key: 'generation', value: num(m.value.evaluation.generation_tokens_per_second) }] : []),
    )
  return data
})
const examples = ref<any[]>([])
const exampleError = ref('')
function formatted(value: unknown) {
  if (typeof value === 'string') {
    try { return JSON.stringify(JSON.parse(value), null, 2) } catch { return value }
  }
  return JSON.stringify(value, null, 2)
}
async function loadExamples(event: Event) {
  if (!(event.target as HTMLDetailsElement).open || examples.value.length || !run.value) return
  const id = run.value.id
  const result = await useMyFetch<any[]>('/model-training/runs/' + id + '/examples')
  if (run.value?.id !== id) return
  exampleError.value = result.error.value ? t('modelTraining.refreshError') : ''
  examples.value = result.data.value || []
}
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
      examples.value = []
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
    if (live.value?.id !== snapshot.value?.id) {
      examples.value = []
      exampleError.value = ''
    }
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
@container (min-width: 460px) {
  .training-metrics { grid-template-columns: repeat(4, minmax(0, 1fr)); }
}
</style>
