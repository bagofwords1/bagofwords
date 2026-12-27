<template>
  <section v-if="canCompare || results.length || planned.length" class="space-y-3 border-t border-line pt-3">
    <header class="flex flex-wrap items-center justify-between gap-2">
      <h4 class="text-sm font-medium text-ink">{{ t('modelTraining.comparison') }}</h4>
      <button
        v-if="canCompare && !busy"
        type="button"
        class="inline-flex items-center gap-1.5 rounded-lg border border-line px-3 py-1.5 text-xs font-medium text-ink hover:bg-surface-muted"
        :aria-expanded="open"
        data-testid="compare-models"
        @click="toggle"
      >
        <UIcon name="i-heroicons-scale" class="size-4 text-teal-600" />
        {{ t('modelTraining.compare') }}
      </button>
    </header>
    <div v-if="planned.length" class="text-xs text-ink-2">
      <p>{{ t('modelTraining.compareNotice', { n: num(total) }) }}</p>
      <div v-for="row in planned" :key="row.id" class="flex items-center justify-between py-1">
        <bdi>{{ row.name }}</bdi
        ><span>{{ money(row.estimated_usd) }}</span>
      </div>
    </div>
    <div v-if="open" class="space-y-3 rounded-lg border border-line bg-surface-subtle p-3 text-xs">
      <p class="text-ink-2">{{ t('modelTraining.compareNotice', { n: num(total) }) }}</p>
      <p v-if="loading" role="status">{{ t('modelTraining.loadingModels') }}</p>
      <p v-else-if="!options.length">{{ t('modelTraining.unavailable') }}</p>
      <div v-else class="max-h-52 overflow-y-auto rounded-md border border-line bg-surface">
        <label
          v-for="option in options"
          :key="option.id"
          class="flex cursor-pointer items-center gap-2 px-3 py-2 hover:bg-surface-muted"
        >
          <input
            v-model="selected"
            type="checkbox"
            :value="option.id"
            class="accent-teal-600"
            :disabled="cached(option) || (selected.length >= 8 && !selected.includes(option.id))"
          />
          <span class="min-w-0 grow break-words"
            ><bdi class="font-medium">{{ option.name }}</bdi>
            <bdi class="ms-2 text-ink-muted">{{ option.provider }}</bdi></span
          >
          <span class="text-ink-muted">{{
            cached(option) ? t('modelTraining.compared') : money(option.estimated_usd)
          }}</span>
        </label>
      </div>
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-ink-2">{{ t('modelTraining.cost') }} · {{ money(estimate) }}</span>
        <button
          type="button"
          class="rounded-md bg-teal-700 px-3 py-2 font-medium text-white disabled:opacity-50"
          data-testid="send-comparison"
          :disabled="!selected.length || sending || !canCompare"
          @click="send"
        >
          {{ t('modelTraining.sendComparison') }}
        </button>
      </div>
    </div>
    <p v-if="error" role="alert" class="text-xs text-red-600">{{ error }}</p>
    <div v-if="results.length" class="overflow-x-auto">
      <table class="w-full text-start text-xs tabular-nums">
        <thead class="text-ink-muted">
          <tr>
            <th class="py-2 text-start font-medium">{{ t('modelTraining.model') }}</th>
            <th
              v-for="title in columns"
              :key="title"
              class="ps-3 text-end font-medium"
            >
              {{ t('modelTraining.' + title) }}
            </th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="row in [student, ...results]"
            :key="row.id"
            class="border-t border-line"
            :class="row.id === 'student' ? 'font-semibold text-teal-700 dark:text-teal-400' : 'text-ink'"
          >
            <td class="max-w-48 break-words py-2">
              <bdi>{{ row.name }}</bdi>
            </td>
            <template v-if="row.status === 'complete'">
              <td class="ps-3 text-end">{{ pct(row.correct / total) }}</td>
              <td
                v-if="incomplete"
                class="ps-3 text-end"
                :class="{ 'font-medium text-amber-700 dark:text-amber-400': row.answered < total }"
              >
                <bdi>{{ num(row.answered) }}/{{ num(total) }}</bdi>
              </td>
              <td class="whitespace-nowrap ps-3 text-end">
                <bdi>{{ row.latency_ms == null ? '—' : num(row.latency_ms) + ' ms' }}</bdi>
              </td>
              <td class="ps-3 text-end">{{ money(row.cost_per_1000_usd) }}</td>
            </template>
            <td v-else :colspan="columns.length" role="status" class="ps-3 text-end text-ink-2">
              {{ t('modelTraining.' + row.status) }}
              <bdi v-if="row.status === 'running'">{{ num(row.processed || 0) }}/{{ num(total) }}</bdi>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-if="incomplete" class="mt-1 text-xs text-ink-muted">{{ t('modelTraining.compareNote') }}</p>
    </div>
    <div v-for="row in finished" :key="row.id" class="space-y-1 text-xs text-ink-2">
      <div class="flex flex-wrap items-center gap-2">
        <bdi class="font-medium">{{ row.name }}</bdi>
        <span v-if="row.projected_monthly_savings_usd != null"
          >{{ t('modelTraining.monthlySavings') }} · {{ money(row.projected_monthly_savings_usd) }}</span
        >
        <button
          v-if="row.disagreements && run.is_author"
          class="ms-auto text-teal-700 underline dark:text-teal-400"
          type="button"
          :aria-expanded="expanded === row.id"
          @click="review(row.id)"
        >
          {{ t('modelTraining.differences', { n: num(row.disagreements) }) }}
        </button>
      </div>
      <div v-if="expanded === row.id" class="max-h-60 overflow-y-auto rounded-lg bg-surface-muted p-3">
        <p v-if="examples === null">{{ t('modelTraining.loadingModels') }}</p>
        <p v-else-if="!examples.length">{{ t('modelTraining.refreshError') }}</p>
        <div
          v-for="(example, i) in examples"
          :key="i"
          class="space-y-1 border-b border-line py-2 last:border-0"
        >
          <p v-for="(v, k) in example.inputs" :key="k" class="whitespace-pre-wrap break-words text-ink">
            <bdi>{{ k }} · {{ v }}</bdi>
          </p>
          <p class="flex flex-wrap gap-x-4">
            <bdi>{{ run.recipe.target_column }} · {{ example.label }}</bdi>
            <bdi>{{ run.name }} · {{ example.student }}</bdi
            ><bdi>{{ row.name }} · {{ example.other }}</bdi>
          </p>
        </div>
      </div>
    </div>
  </section>
</template>
<script setup lang="ts">
const props = defineProps<{ run: any }>()
const emit = defineEmits<{ requested: [] }>()
const chat = inject<{
  active: ComputedRef<boolean>
  sendMessage: (text: string) => Promise<boolean> | false
} | null>('trainingChat', null)
const { t, locale } = useI18n()
const num = (n: number) => new Intl.NumberFormat(locale.value, { maximumFractionDigits: 1 }).format(n)
const pct = (n: number) =>
  new Intl.NumberFormat(locale.value, { style: 'percent', maximumFractionDigits: 1 }).format(n)
const money = (n?: number | null) =>
  n == null
    ? '—'
    : new Intl.NumberFormat(locale.value, {
        style: 'currency',
        currency: 'USD',
        maximumFractionDigits: Math.abs(n) < 0.01 ? 5 : 3,
      }).format(n)
const canCompare = computed(
  () =>
    chat?.active.value && props.run.is_author && ['trained', 'ready', 'retired'].includes(props.run.status),
)
const total = computed(() => props.run.metrics.samples.test)
const metric = computed(() =>
  props.run.recipe.label_source === 'teacher'
    ? 'agreement'
    : ['outcome', 'reviewed'].includes(props.run.recipe.label_source)
      ? 'accuracyPct'
      : 'labelMatch',
)
const results = computed(() => Object.values<any>(props.run.metrics.comparisons || {}))
const planned = computed(() =>
  ['draft', 'training'].includes(props.run.status) ? props.run.metrics.comparison_estimates || [] : [],
)
const complete = computed(() => results.value.filter((row) => row.status === 'complete'))
const finished = computed(() =>
  complete.value.filter((row) => (row.disagreements && props.run.is_author) || row.projected_monthly_savings_usd != null),
)
const incomplete = computed(() => complete.value.some((row) => row.answered < total.value))
const columns = computed(() => [metric.value, ...(incomplete.value ? ['coverage'] : []), 'latency', 'perThousand'])
const busy = computed(() => results.value.some((row) => ['queued', 'running'].includes(row.status)))
const student = computed(() => ({
  ...props.run.metrics.evaluation,
  id: 'student',
  name: props.run.name,
  status: 'complete',
  answered: total.value,
  cost_per_1000_usd: props.run.metrics.cost_per_1000_usd,
}))
const selected = ref<string[]>([])
const options = ref<any[]>([])
const open = ref(false)
const loading = ref(false)
const sending = ref(false)
const error = ref('')
const expanded = ref('')
const examples = ref<any[] | null>(null)
const base = '/model-training/runs/' + props.run.id
function cached(option: any) {
  const row = props.run.metrics.comparisons?.[option.id]
  return row?.status === 'complete' && row.fingerprint === option.fingerprint
}
const estimate = computed(() => {
  const chosen = options.value.filter((o) => selected.value.includes(o.id))
  if (!chosen.length || chosen.some((o) => o.estimated_usd == null)) return null
  return chosen.reduce((sum, o) => sum + o.estimated_usd, 0)
})
async function toggle() {
  open.value = !open.value
  if (!open.value || loading.value) return
  selected.value = []
  error.value = ''
  loading.value = true
  try {
    const res = await useMyFetch<any[]>(base + '/comparison-models')
    if (res.error.value) throw res.error.value
    options.value = res.data.value || []
  } catch {
    error.value = t('modelTraining.refreshError')
  } finally {
    loading.value = false
  }
}
async function send() {
  if (!chat || sending.value || !selected.value.length) return
  sending.value = true
  error.value = ''
  try {
    const models = options.value.filter((o) => selected.value.includes(o.id) && !cached(o))
    if (
      !models.length ||
      !(await chat.sendMessage(
        t('modelTraining.comparisonPrompt', {
          run: props.run.id,
          models: models.map((o) => o.name + ' (' + o.id + ')').join(', '),
        }),
      ))
    ) {
      error.value = t('modelTraining.sendError')
      return
    }
    open.value = false
    emit('requested')
  } catch {
    error.value = t('modelTraining.sendError')
  } finally {
    sending.value = false
  }
}
async function review(id: string) {
  expanded.value = expanded.value === id ? '' : id
  if (!expanded.value) return
  examples.value = null
  try {
    const res = await useMyFetch<any[]>(base + '/disagreements/' + id)
    if (expanded.value === id) examples.value = res.data.value || []
  } catch {
    if (expanded.value === id) examples.value = []
  }
}
</script>
