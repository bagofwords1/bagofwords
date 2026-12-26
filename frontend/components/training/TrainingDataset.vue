<template>
  <div class="space-y-3">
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
    <details v-if="m.samples && run.can_train !== false && run.is_author !== false" class="group rounded-lg border border-line" @toggle="loadExamples">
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
  </div>
</template>
<script setup lang="ts">
const props = defineProps<{ run: any }>()
const { t, locale } = useI18n()
const m = computed(() => props.run.metrics || {})
const num = (v: number) => new Intl.NumberFormat(locale.value).format(v)
const colors = ['#0d9488', '#6366f1', '#e09f32', '#0284c7', '#d55c86', '#8493a8']
const total = computed(() => Object.values<number>(m.value.samples || {}).reduce((a, b) => a + b, 0))
const labels = computed(() => Object.entries<number>(m.value.labels || {}).sort((a, b) => b[1] - a[1])
  .map(([name, n]) => ({ name, n, share: 100 * n / total.value + '%' })))
const splits = [
  { key: 'train', color: 'bg-blue-500' },
  { key: 'validation', color: 'bg-teal-500' },
  { key: 'test', color: 'bg-amber-400' },
]
const examples = ref<any[]>([])
const exampleError = ref('')
function formatted(value: unknown) {
  if (typeof value === 'string') {
    try { return JSON.stringify(JSON.parse(value), null, 2) } catch { return value }
  }
  return JSON.stringify(value, null, 2)
}
async function loadExamples(event: Event) {
  if (!(event.target as HTMLDetailsElement).open || examples.value.length) return
  const result = await useMyFetch<any[]>('/model-training/runs/' + props.run.id + '/examples')
  exampleError.value = result.error.value ? t('modelTraining.refreshError') : ''
  examples.value = result.data.value || []
}
</script>
