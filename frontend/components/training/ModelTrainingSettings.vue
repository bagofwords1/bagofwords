<template>
  <section class="mx-auto my-6 max-w-4xl space-y-4 px-4" data-testid="training-settings">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <h2 class="text-lg font-semibold text-ink">{{ t('modelTraining.title') }}</h2>
      <div class="flex gap-2">
        <UButton
          v-if="canConfigure"
          color="gray"
          variant="outline"
          icon="i-heroicons-cog-6-tooth"
          @click="editing = !editing"
          >SageMaker</UButton
        >
        <UButton
          color="gray"
          variant="solid"
          icon="i-heroicons-chat-bubble-left"
          to="/reports/new?mode=training"
          >{{ t('modelTraining.new') }}</UButton
        >
      </div>
    </div>
    <form
      v-if="editing && canConfigure"
      class="grid gap-3 rounded-lg border border-line p-4 sm:grid-cols-2"
      @submit.prevent="save"
    >
      <label v-for="f in fields" :key="f" class="space-y-1 text-xs text-ink-2">
        <span>{{ t('modelTraining.' + f) }}</span>
        <UInput
          v-model="form[f]"
          :type="
            ['secret_access_key', 'access_key_id', 'session_token'].includes(f)
              ? 'password'
              : typeof defaults[f] === 'number'
                ? 'number'
                : 'text'
          "
          :step="'any'"
          autocomplete="off"
        />
      </label>
      <div class="sm:col-span-2">
        <UButton type="submit" :loading="busy">{{ t('modelTraining.save') }}</UButton>
      </div>
    </form>
    <p v-if="error" class="text-sm text-red-600" role="alert">{{ error }}</p>
    <div v-if="runs.length" class="divide-y divide-line rounded-lg border border-line">
      <div v-for="r in runs" :key="r.id">
        <button
          class="flex w-full items-center gap-3 p-3 text-start"
          :aria-expanded="selected === r.id"
          @click="selected = selected === r.id ? '' : r.id"
        >
          <UIcon name="i-heroicons-cpu-chip" class="text-ink-muted" /><span
            class="grow text-sm font-medium text-ink"
            >{{ r.name }}</span
          >
          <span class="text-xs text-ink-muted">{{ r.recipe?.model_type === 'decision' ? t('modelTraining.decision') : 'LoRA' }}</span>
          <span class="text-xs text-ink-muted">{{ t('modelTraining.' + r.status) }}</span
          ><UIcon name="i-heroicons-chevron-down" />
        </button>
        <div v-if="selected === r.id" class="px-3 pb-3">
          <ModelTrainingCard :initial="r" /><NuxtLink
            :to="'/reports/' + r.report_id"
            class="text-xs underline"
            >{{ t('modelTraining.open') }}</NuxtLink
          >
        </div>
      </div>
    </div>
    <p v-else-if="loaded" class="text-sm text-ink-muted">{{ t('modelTraining.empty') }}</p>
  </section>
</template>
<script setup lang="ts">
import ModelTrainingCard from './ModelTrainingCard.vue'
const { t } = useI18n()
const canConfigure = computed(() => useCan('manage_llm'))
const defaults: Record<string, any> = {
  region: 'us-east-1',
  bucket: '',
  role_arn: '',
  endpoint: '',
  base_component: '',
  base_model: 'Qwen/Qwen2.5-1.5B-Instruct',
  revision: '989aa7980e4cf806f80c7fef2b1adb7bc71aa306',
  context_window: 2048,
  training_hourly_usd: 1.408,
  endpoint_hourly_usd: 1.515,
  access_key_id: '',
  secret_access_key: '',
  session_token: '',
}
const fields = Object.keys(defaults)
const form = reactive({ ...defaults })
const editing = ref(false),
  busy = ref(false),
  loaded = ref(false),
  error = ref(''),
  selected = ref('')
const runs = ref<any[]>([])
let mounted = true
let refreshTimer: ReturnType<typeof setTimeout>

function scheduleActiveRuns() {
  if (!mounted) return
  const active = runs.value.filter((run) =>
    ['submitting', 'training', 'deploying', 'retiring'].includes(run.status),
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
    const r = await useMyFetch<any>('/model-training/connection')
    if (r.data.value?.config) Object.assign(form, r.data.value.config)
  }
})
async function save() {
  busy.value = true
  error.value = ''
  try {
    const res = await useMyFetch('/model-training/connection', {
      method: 'PUT',
      body: {
        ...form,
        access_key_id: form.access_key_id || null,
        secret_access_key: form.secret_access_key || null,
        session_token: form.session_token || null,
      },
    })
    if (res.error.value) throw res.error.value
    form.access_key_id = ''
    form.secret_access_key = ''
    form.session_token = ''
    editing.value = false
  } catch {
    error.value = t('modelTraining.saveError')
  } finally {
    busy.value = false
  }
}
</script>
