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
        <span v-if="m.phase" class="ms-auto">{{ m.phase }}</span>
      </p>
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
          <dt class="text-xs text-ink-muted">{{ t('modelTraining.' + item.key) }}</dt>
          <dd class="mt-1 text-lg font-semibold leading-tight tabular-nums text-ink">{{ item.value }}</dd>
        </div>
      </dl>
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
      <div v-if="m.projected_roi_pct != null" class="border-t border-line pt-3 text-xs text-ink-muted">
        {{ t('modelTraining.roi') }} <strong class="text-ink">{{ num(m.projected_roi_pct) }}%</strong> ·
        {{ num(m.monthly_cases) }} {{ t('modelTraining.monthly') }} · 730 h ×
        {{ money(m.endpoint_hourly_usd) }}
      </div>
      <p v-if="run.failure || error" class="text-xs text-red-600" role="status">{{ run.failure || error }}</p>
    </div>
  </section>
  <p v-else-if="error" class="my-2 text-xs text-ink-muted" role="status">{{ error }}</p>
</template>
<script setup lang="ts">
const props = defineProps<{ toolExecution?: any; initial?: any }>()
const { t, locale } = useI18n()
const snapshot = computed(() => props.initial || props.toolExecution?.result_json)
const live = ref<any>(null)
const run = computed(() => (live.value?.id === snapshot.value?.id ? live.value : null))
const m = computed(() => run.value?.metrics || {})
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
    maximumFractionDigits: 3,
  }).format(v)
const metrics = computed(() => {
  const samples = m.value.samples || {}
  const data = [
    {
      key: 'examples',
      value: num(Number(samples.train || 0) + Number(samples.validation || 0) + Number(samples.test || 0)),
    },
  ]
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
    data.push({ key: 'accuracyPct', value: percent(evaluation.correct / evaluation.total) })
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
async function poll(id: string, token: number) {
  if (!id || token !== version) return
  try {
    const result = await useMyFetch<any>('/model-training/runs/' + id)
    if (token !== version) return
    if (result.error.value) throw result.error.value
    live.value = result.data.value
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
    (error.value || ['submitting', 'training', 'deploying', 'retiring'].includes(run.value?.status))
  )
    timer = setTimeout(() => poll(id, token), 5000)
}
watch(
  () => [snapshot.value?.id, snapshot.value?.status],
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
