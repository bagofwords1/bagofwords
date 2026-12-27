<template>
  <form class="space-y-3 border-t border-line pt-4 text-sm" data-testid="try-decision" @submit.prevent="run">
    <h4 class="font-medium text-ink">{{ t('modelTraining.tryIt') }}</h4>
    <label v-for="column in columns" :key="column" class="block space-y-1">
      <span class="text-xs text-ink-muted"><bdi>{{ column }}</bdi></span>
      <UInput v-model="inputs[column]" size="sm" dir="auto" />
    </label>
    <div class="flex flex-wrap items-center gap-3">
      <UButton type="submit" color="gray" size="xs" :loading="busy" :disabled="!columns.some(c => inputs[c]?.trim())">{{ t('modelTraining.tryIt') }}</UButton>
      <p v-if="error" class="text-xs text-red-600" role="alert">{{ error }}</p>
      <p v-else-if="result" class="flex flex-wrap gap-x-4 text-xs text-ink-2" role="status">
        <span v-for="(item, i) in result.scores.slice(0, 5)" :key="item.label" :class="{ 'font-semibold text-ink': !i }">
          <bdi>{{ item.label }}</bdi> <span class="tabular-nums">{{ percent(item.probability) }}</span>
        </span>
      </p>
    </div>
  </form>
</template>
<script setup lang="ts">
const props = defineProps<{ run: any }>()
const { t, locale } = useI18n()
const columns = computed<string[]>(() => props.run.recipe.input_columns || [])
const inputs = reactive<Record<string, string>>({})
const result = ref<any>(null)
const error = ref('')
const busy = ref(false)
const percent = (v: number) => new Intl.NumberFormat(locale.value, { style: 'percent', maximumFractionDigits: 1 }).format(v)
async function run() {
  busy.value = true
  error.value = ''
  result.value = null
  const response = await useMyFetch<any>('/model-training/runs/' + props.run.id + '/try', {
    method: 'POST',
    body: { inputs: Object.fromEntries(columns.value.map(column => [column, inputs[column] || ''])) },
  })
  busy.value = false
  if (response.error.value) error.value = response.error.value.data?.detail || t('modelTraining.refreshError')
  else result.value = response.data.value
}
</script>
