<template>
  <section
    v-if="run"
    class="my-2 overflow-hidden rounded-xl border border-line bg-surface text-sm shadow-sm"
    data-testid="model-training-card"
  >
    <header class="flex items-center justify-between gap-3 border-b border-line px-4 py-3">
      <div class="flex min-w-0 items-center gap-2">
        <UIcon name="i-heroicons-cpu-chip" class="size-5 shrink-0 text-teal-600" />
        <h3 class="truncate font-semibold text-ink">{{ run.name }}</h3>
      </div>
      <span
        class="flex items-center gap-1.5 rounded-full bg-surface-muted px-2.5 py-1 text-xs font-medium text-ink-2"
        ><span
          class="size-1.5 rounded-full"
          :class="
            ['failed', 'deployment_failed'].includes(run.status)
              ? 'bg-red-500'
              : ['training', 'deploying'].includes(run.status)
                ? 'animate-pulse bg-amber-500'
                : 'bg-teal-500'
          "
        />{{ t('modelTraining.' + run.status) }}</span
      >
    </header>
    <div class="space-y-4 p-4">
      <p class="flex flex-wrap items-center gap-1.5 break-all font-mono text-xs text-ink-muted">
        {{ run.recipe?.base_model }} <span v-if="run.recipe?.model_type === 'decision'">→ {{ run.recipe.target_column }}</span>
        <span v-else>· LoRA r{{ run.recipe?.rank }}</span>
        <span v-if="run.recipe?.dataset_version" class="ms-auto">{{ t('modelTraining.version') }} · <bdi>{{ run.recipe.dataset_version }}</bdi></span>
        <span v-if="m.phase" class="ms-auto">{{ m.phase }}</span>
      </p>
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
      <details v-if="m.samples" @toggle="loadExamples">
        <summary class="cursor-pointer text-xs text-ink-2">
          {{ t('modelTraining.examples') }} · {{ m.samples.train }} / {{ m.samples.validation }} /
          {{ m.samples.test }} ({{ t('modelTraining.train') }} / {{ t('modelTraining.validation') }} /
          {{ t('modelTraining.test') }})
        </summary>
        <div class="mt-2 max-h-64 space-y-3 overflow-auto rounded border border-line p-3">
          <div v-for="(pair, i) in examples" :key="i" class="space-y-1 text-xs">
            <p v-for="(message, j) in pair" :key="j" class="whitespace-pre-wrap break-words text-ink-2">
              <strong>{{ message.role }}</strong> {{ message.content || JSON.stringify(message.tool_calls) }}
            </p>
          </div>
        </div>
      </details>
      <dl class="grid grid-cols-2 gap-x-4 gap-y-3 border-y border-line py-3 sm:grid-cols-4">
        <div v-for="item in metrics" :key="item.key">
          <dt class="text-xs text-ink-muted">{{ item.key === 'F1' ? 'Macro F1' : t('modelTraining.' + item.key) }}</dt>
          <dd class="mt-1 text-lg font-semibold leading-tight tabular-nums text-ink">{{ item.value }}</dd>
          <dd v-if="item.coverage" class="mt-1 text-xs text-ink-muted">
            {{ t('modelTraining.coverage') }} <bdi>{{ item.coverage }}</bdi>
          </dd>
        </div>
      </dl>
      <div v-if="check" class="space-y-2 rounded-md border border-line p-3" data-testid="baseline-check">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <h4 class="text-xs font-medium text-ink">{{ t('modelTraining.check') }}</h4>
          <span
            v-if="check.verdict"
            class="rounded-full border px-2 py-0.5 text-xs font-medium"
            :class="check.verdict.passed
              ? 'border-teal-600/40 text-teal-700 dark:text-teal-400'
              : 'border-amber-600/40 text-amber-700 dark:text-amber-400'"
            data-testid="baseline-verdict"
          >{{ t(check.verdict.passed ? 'modelTraining.gatePassed' : 'modelTraining.gateBlocked') }}</span>
        </div>
        <table v-if="check.rows.length" class="w-full text-xs">
          <tbody>
            <tr v-for="row in check.rows" :key="row.key">
              <th scope="row" class="py-0.5 text-start font-normal" :class="row.model ? 'font-medium text-ink' : 'text-ink-2'">
                {{ t('modelTraining.' + row.key) }}
              </th>
              <td class="py-0.5 text-end tabular-nums" :class="row.model ? 'font-semibold text-ink' : 'text-ink-2'">
                <bdi>{{ row.value }}</bdi>
              </td>
            </tr>
          </tbody>
        </table>
        <p v-if="check.metric" class="text-xs text-ink-muted">
          {{ t('modelTraining.metric_' + check.metric) }} ·
          {{ t(check.basis === 'cv' ? 'modelTraining.crossValidated' : 'modelTraining.heldOut', { n: num(check.total) }) }}
        </p>
        <p v-if="check.verdict" class="text-xs text-ink-2">{{ t('modelTraining.gate_' + check.verdict.reason) }}</p>
        <p v-if="check.verdict?.override" class="text-xs text-amber-700 dark:text-amber-400">
          {{ t('modelTraining.overridden') }} · <bdi v-text-dir>{{ check.verdict.override.reason }}</bdi>
        </p>
      </div>
      <div v-if="curve.length" class="rounded-md border border-line bg-surface-subtle p-3">
        <div class="flex justify-between gap-3 text-xs text-ink-2">
          <span>{{ t('modelTraining.loss') }}</span
          ><span class="font-mono">{{ last.step }} / {{ last.total_steps }}</span>
        </div>
        <div class="mt-2 flex items-stretch gap-2">
          <div class="flex shrink-0 flex-col justify-between py-1 font-mono text-[10px] text-ink-muted">
            <span>{{ num(maxLoss) }}</span
            ><span>0</span>
          </div>
          <svg
            viewBox="0 0 500 85"
            class="h-28 min-w-0 flex-1"
            preserveAspectRatio="none"
            role="img"
            :aria-label="t('modelTraining.loss')"
          >
            <path
              d="M0 20H500 M0 49H500 M0 79H500"
              stroke="currentColor"
              class="text-ink-muted opacity-20"
              fill="none"
            />
            <polyline
              :points="line('loss')"
              stroke="currentColor"
              class="text-teal-600"
              stroke-width="2"
              fill="none"
              vector-effect="non-scaling-stroke"
            />
            <polyline
              :points="line('validation_loss')"
              stroke="currentColor"
              class="text-indigo-500"
              stroke-width="2"
              stroke-dasharray="4 3"
              fill="none"
              vector-effect="non-scaling-stroke"
            />
          </svg>
        </div>
        <div class="flex gap-4 text-xs">
          <span class="text-teal-600">{{ t('modelTraining.train') }}</span
          ><span class="text-indigo-500"
            >{{ t('modelTraining.validation') }}
            <strong v-if="validationLoss != null" class="tabular-nums">{{
              num(validationLoss)
            }}</strong></span
          >
        </div>
      </div>
      <p v-if="run.recipe?.compute_hourly_usd" class="text-xs text-ink-muted">
        {{ t('modelTraining.computeOnly') }} · {{ money(run.recipe.compute_hourly_usd) }}/h
      </p>
      <div v-if="m.projected_roi_pct != null" class="border-t border-line pt-3 text-xs text-ink-muted">
        {{ t('modelTraining.roi') }} <strong class="text-ink">{{ num(m.projected_roi_pct) }}%</strong> ·
        {{ num(m.monthly_cases) }} {{ t('modelTraining.monthly') }}<template v-if="m.endpoint_hourly_usd"> · 730 h × {{ money(m.endpoint_hourly_usd) }}</template>
        <template v-if="m.projected_monthly_savings_usd != null"> · {{ t('modelTraining.savings') }} {{ money(m.projected_monthly_savings_usd) }}</template>
        <template v-if="m.break_even_cases"> · {{ t('modelTraining.breakeven') }} {{ num(m.break_even_cases) }}</template>
      </div>
      <ModelComparisons
        v-if="run.recipe?.model_type === 'decision'"
        :key="run.id"
        :run="run"
        @requested="watchComparison"
      />
      <p v-if="run.failure || error" class="text-xs text-red-600" role="status">{{ run.failure || error }}</p>
    </div>
  </section>
  <p v-else-if="error" class="my-2 text-xs text-ink-muted" role="status">{{ error }}</p>
</template>
<script setup lang="ts">
import ModelComparisons from './ModelComparisons.vue'
const props = defineProps<{ toolExecution?: any; initial?: any }>()
const { t, locale } = useI18n()
const snapshot = computed(() => props.initial || props.toolExecution?.result_json)
const live = ref<any>(null)
const run = computed(() => (live.value?.id === snapshot.value?.id ? live.value : null))
const m = computed(() => run.value?.metrics || {})
const colors = ['#0d9488', '#6366f1', '#e09f32', '#0284c7', '#d55c86', '#8493a8']
const total = computed(() => Object.values<number>(m.value.samples || {}).reduce((a, b) => a + b, 0))
const labels = computed(() => Object.entries<number>(m.value.labels || {}).sort((a,b) => b[1]-a[1])
  .map(([name,n]) => ({name, n, share: (100*n/total.value) + '%'})))
const curve = computed<any[]>(() => m.value.curve || [])
const maxLoss = computed(() =>
  Math.max(0.001, ...curve.value.flatMap((point) => [point.loss || 0, point.validation_loss || 0])),
)
const validationLoss = computed(
  () => curve.value.filter((point) => point.validation_loss != null).at(-1)?.validation_loss,
)
const last = computed(() => curve.value.at(-1) || {})
const num = (v: number) => new Intl.NumberFormat(locale.value, { maximumFractionDigits: 2 }).format(v)
const money = (v: number) =>
  new Intl.NumberFormat(locale.value, {
    style: 'currency',
    currency: 'USD',
    maximumFractionDigits: Math.abs(v) < 0.01 ? 5 : 3,
  }).format(v)
const percent = (value: number) =>
  new Intl.NumberFormat(locale.value, { style: 'percent', maximumFractionDigits: 1 }).format(value)
const referenceKeys: Record<string, string> = { majority: 'majority', words: 'wordsBaseline', base: 'baseModel' }
// What the run has to beat. A draft shows the references alone; a finished run
// adds its own score and the verdict that deploy and enable enforce.
const check = computed(() => {
  const gate = run.value?.gate
  const reference = (scores: Record<string, number>) =>
    Object.entries(scores).map(([name, value]) => ({ key: referenceKeys[name] || name, value: percent(value), model: false }))
  if (gate?.baselines)
    return {
      rows: [{ key: 'thisModel', value: percent(gate.model), model: true }, ...reference(gate.baselines)],
      metric: gate.metric, basis: gate.basis, total: gate.total, verdict: gate,
    }
  if (gate) return { rows: [], metric: '', basis: '', total: 0, verdict: gate }
  const drafted = m.value.baselines
  if (!drafted?.majority) return null
  const basis = drafted.majority.cv ? 'cv' : 'test'
  const metric = run.value?.recipe?.primary_metric || 'accuracy'
  return {
    rows: reference(Object.fromEntries(Object.entries<any>(drafted).map(([name, row]) => [name, row[basis][metric]]))),
    metric, basis, total: drafted.majority[basis].total, verdict: null,
  }
})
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
    data.push({ key: 'majority', value: percent(evaluation.base.correct / evaluation.base.total) })
    if (evaluation.auc != null) data.push({ key: 'auc', value: num(evaluation.auc) })
    const origin = run.value.recipe.label_source
    const key = origin === 'teacher' ? 'agreement' : ['outcome','reviewed'].includes(origin) ? 'accuracyPct' : 'labelMatch'
    data.push({ key, value: percent(evaluation.correct / evaluation.total) + ' · ' + evaluation.correct + '/' + evaluation.total })
    if (evaluation.interval) data.push({key:'interval',value:percent(evaluation.interval[0])+' – '+percent(evaluation.interval[1])})
    if (evaluation.cv) data.push({key:'cvScore',value:percent(evaluation.cv.correct / evaluation.cv.total)+' · '+num(evaluation.cv.correct)+'/'+num(evaluation.cv.total)})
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
function line(field: string) {
  return curve.value
    .filter((d) => d[field] != null)
    .map((d) =>
      [(500 * d.step) / Math.max(1, last.value.total_steps), 79 - (74 * d[field]) / maxLoss.value].join(','),
    )
    .join(' ')
}
const examples = ref<any[]>([])
async function loadExamples(event: Event) {
  if (!(event.target as HTMLDetailsElement).open || examples.value.length || !run.value) return
  const id = run.value.id
  const result = await useMyFetch<any[]>('/model-training/runs/' + id + '/examples')
  if (run.value?.id === id && !result.error.value) examples.value = result.data.value || []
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
    if ([401, 403, 404].includes(failure?.statusCode || failure?.status)) {
      live.value = null
      examples.value = []
      return
    }
    error.value = t('modelTraining.refreshError')
  }
  if (
    token === version &&
    (error.value || Date.now() < waitUntil ||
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
    examples.value = []
    if (snapshot.value?.id) void poll(snapshot.value.id, version)
  },
  { immediate: true },
)
onBeforeUnmount(() => {
  version++
  clearTimeout(timer)
})
</script>
