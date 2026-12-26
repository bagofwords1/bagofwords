<template>
  <section class="space-y-5" data-testid="training-settings">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <h2 class="flex items-center gap-2 text-base font-semibold text-ink">
        {{ t('connectionIndexing.runsTitle') }}
        <span v-if="loaded" class="rounded-md bg-surface-muted px-2 py-0.5 text-xs font-medium text-ink-muted">{{ runs.length }}</span>
      </h2>
      <div class="flex items-center gap-2">
        <UButton v-if="canConfigure" color="gray" data-testid="tinker-settings" @click="editing = true">
          <span class="size-2 rounded-full" :class="configured ? 'bg-emerald-500' : 'bg-gray-400'" />
          Tinker <UIcon name="i-heroicons-cog-6-tooth" class="size-4 text-ink-muted" />
        </UButton>
        <UButton color="blue" icon="i-heroicons-chat-bubble-left" to="/reports/new?mode=training">{{ t('modelTraining.new') }}</UButton>
      </div>
    </div>
    <UModal v-if="canConfigure" v-model="editing">
      <div class="space-y-5 p-6">
        <div class="flex items-center gap-3">
          <span class="grid size-10 place-items-center rounded-lg bg-surface-muted"><UIcon name="i-heroicons-cpu-chip" class="size-6 text-ink-2" /></span>
          <div class="grow">
            <h3 class="font-semibold text-ink">Tinker</h3>
            <p class="text-xs text-ink-muted"><span v-if="configured" class="text-emerald-600">{{ t('modelTraining.connected') }} · </span>SFT · LoRA</p>
          </div>
          <UButton color="gray" variant="ghost" icon="i-heroicons-x-mark" :aria-label="t('common.close')" @click="editing = false" />
        </div>
        <form class="space-y-5" @submit.prevent="save">
          <label class="block space-y-2 text-sm font-medium text-ink-2">
            <span>{{ t('modelTraining.apiKey') }}</span>
            <UInput v-model="apiKey" type="password" name="tinker-key" dir="ltr" autocomplete="new-password" :required="!configured" :placeholder="configured ? '••••••••' : ''" />
          </label>
          <div v-if="bases.length" class="divide-y divide-line text-xs">
            <div v-for="base in bases" :key="base.base_model" class="flex flex-wrap items-center gap-2 py-3">
              <div class="grow">
                <bdi class="font-medium text-ink">{{ base.base_model }}</bdi>
                <div class="mt-1 text-ink-muted">{{ t('modelTraining.context_window') }} · {{ base.context_window.toLocaleString() }}</div>
              </div>
              <bdi class="tabular-nums text-ink-2">{{ t('modelTraining.rate', { rate: base.training_rate }) }}</bdi>
            </div>
          </div>
          <p v-if="error" class="text-sm text-red-600" role="alert">{{ error }}</p>
          <div class="flex justify-end gap-2">
            <UButton color="gray" @click="editing = false">{{ t('common.cancel') }}</UButton>
            <UButton type="submit" color="blue" :loading="busy">{{ configured && !apiKey ? t('modelTraining.refresh') : t('modelTraining.save') }}</UButton>
          </div>
        </form>
      </div>
    </UModal>
    <p v-if="error && !editing" class="text-sm text-red-600" role="alert">{{ error }}</p>
    <div v-if="runs.length" class="grid min-w-0 items-start gap-5 lg:grid-cols-[minmax(220px,26%)_minmax(0,1fr)]">
      <div class="flex max-h-[65vh] gap-1 overflow-auto lg:flex-col">
        <button v-for="r in runs" :key="r.id" class="min-w-52 rounded-lg border p-3 text-start transition-colors lg:min-w-0"
          :class="current?.id === r.id ? 'border-blue-200 bg-blue-50/70 dark:border-blue-800 dark:bg-blue-950/40' : 'border-transparent hover:bg-surface-subtle'"
          :aria-pressed="current?.id === r.id" @click="selected = r.id">
          <bdi class="line-clamp-2 text-sm font-medium leading-5 text-ink">{{ r.name }}</bdi>
          <div class="my-1.5 truncate text-xs text-ink-muted">{{ r.recipe?.model_type === 'decision' ? t('modelTraining.decision') : r.recipe?.base_model?.split('/').pop() }}</div>
          <div class="flex items-center gap-1.5 text-xs text-ink-2">
            <span class="size-1.5 rounded-full" :class="dot(r.status)" />{{ t('modelTraining.' + r.status) }}
            <time v-if="r.created_at" class="ms-auto text-ink-muted">{{ date.format(new Date(r.created_at)) }}</time>
          </div>
        </button>
      </div>
      <ModelTrainingCard v-if="current" :key="current.id" :initial="current" />
    </div>
    <div v-else-if="loaded && !error" class="grid justify-items-center gap-3 rounded-xl border border-dashed border-line py-16 text-sm text-ink-muted">
      <UIcon name="i-heroicons-chart-bar" class="size-8" />{{ t('modelTraining.empty') }}
    </div>
  </section>
</template>
<script setup lang="ts">
import ModelTrainingCard from './ModelTrainingCard.vue'
const { t, locale } = useI18n()
const route = useRoute()
const date = computed(() => new Intl.DateTimeFormat(locale.value, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }))
const dot = (status: string) => {
  if (['ready', 'trained'].includes(status)) return 'bg-emerald-500'
  if (['failed', 'deployment_failed'].includes(status)) return 'bg-red-500'
  return ['stopped', 'retired', 'draft'].includes(status) ? 'bg-gray-400' : 'bg-blue-500 animate-pulse'
}
const canConfigure = computed(() => useCan('manage_llm'))
const apiKey = ref('')
const bases = ref<any[]>([])
const configured = ref(false)
const editing = ref(false),
  busy = ref(false),
  loaded = ref(false),
  error = ref(''),
  selected = ref(String(route.query.run || ''))
const runs = ref<any[]>([])
const current = computed(() => runs.value.find(r => selected.value === r.id)
  || runs.value.find(r => ['training', 'deploying', 'submitting'].includes(r.status))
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
        else if ([401, 403, 404].includes(result.error.value?.statusCode || 0))
          runs.value = runs.value.filter((item) => item.id !== run.id)
      }),
    )
    scheduleActiveRuns()
  }, 10000)
}
onBeforeUnmount(() => {
  mounted = false
  clearTimeout(refreshTimer)
})
onMounted(async () => {
  const list = await useMyFetch<any[]>('/model-training/runs')
  if (list.error.value) error.value = t('modelTraining.refreshError')
  runs.value = list.data.value || []
  loaded.value = true
  scheduleActiveRuns()
  if (canConfigure.value) {
    const r = await useMyFetch<any>('/model-training/tinker')
    configured.value = !!r.data.value?.configured
    bases.value = r.data.value?.models || []
  }
})
async function save() {
  busy.value = true
  error.value = ''
  try {
    const res = await useMyFetch<any>('/model-training/tinker', {
      method: 'PUT',
      body: { api_key: apiKey.value || null },
    })
    if (res.error.value) throw res.error.value
    configured.value = !!res.data.value?.configured
    bases.value = res.data.value?.models || []
    editing.value = false
  } catch {
    error.value = t('modelTraining.saveError')
  } finally {
    apiKey.value = ''
    busy.value = false
  }
}
watch(editing, () => { apiKey.value = '' })
</script>
