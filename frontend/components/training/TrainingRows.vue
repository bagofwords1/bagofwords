<template>
  <div class="space-y-3 text-xs">
    <div class="flex flex-wrap items-center gap-2">
      <UInput v-model="search" size="xs" icon="i-heroicons-magnifying-glass" :placeholder="t('common.search')" :aria-label="t('common.search')" class="min-w-40 grow" />
      <div class="flex rounded-md border border-line p-0.5">
        <button v-for="key in ['', 'train', 'validation', 'test']" :key="key" type="button" :aria-pressed="split === key"
          class="rounded px-2 py-1" :class="split === key ? 'bg-surface-muted font-medium text-ink' : 'text-ink-muted hover:text-ink'"
          @click="split = key">{{ key ? t('modelTraining.' + key) : t('reviewFeed.all') }}</button>
      </div>
    </div>
    <NuxtLink v-if="page?.query" :to="'/sessions/' + page.query.report_id" class="inline-flex items-center gap-1.5 text-blue-600 hover:underline">
      <UIcon name="i-heroicons-table-cells" class="size-4" /><bdi>{{ page.query.title || t('modelTraining.from_query') }}</bdi>
    </NuxtLink>
    <p v-if="error" class="text-red-600" role="alert">{{ error }}</p>
    <p v-else-if="!page" class="text-ink-muted">{{ t('modelTraining.loadingModels') }}</p>
    <p v-else-if="!page.items.length" class="text-ink-muted">{{ t('filePicker.noResults') }}</p>
    <div v-else class="divide-y divide-line rounded-lg border border-line" data-testid="example-list">
      <details v-for="row in page.items" :key="row.number" class="group/item">
        <summary class="flex cursor-pointer items-center gap-2 px-3 py-2.5 hover:bg-surface-subtle [&::-webkit-details-marker]:hidden">
          <span class="w-8 shrink-0 tabular-nums text-ink-muted">{{ row.number }}</span>
          <bdi class="min-w-0 grow truncate font-medium text-ink">{{ asked(row)?.content }}</bdi>
          <span class="shrink-0 text-ink-muted">{{ t('modelTraining.' + row.split) }}</span>
          <NuxtLink v-if="row.report_id" :to="'/sessions/' + row.report_id" :title="t('modelTraining.open')" :aria-label="t('modelTraining.open')" class="shrink-0 text-ink-muted hover:text-blue-600" @click.stop>
            <UIcon name="i-heroicons-chat-bubble-left" class="block size-4" />
          </NuxtLink>
          <UIcon name="i-heroicons-chevron-down" class="size-4 shrink-0 text-ink-muted group-open/item:rotate-180" />
        </summary>
        <div class="space-y-2 px-3 pb-3 text-ink-2">
          <template v-for="(message, j) in row.messages" :key="j">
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
            <p v-else-if="message !== asked(row)" class="whitespace-pre-wrap break-words leading-5" dir="auto">
              <strong class="me-1 font-medium text-ink">{{ message.role }}</strong>
              <span v-if="message.train === false" class="text-amber-700">{{ t('modelTraining.contextOnly') }}</span> {{ message.content }}
            </p>
          </template>
        </div>
      </details>
    </div>
    <div v-if="page && page.total > size" class="flex items-center justify-end gap-2 tabular-nums text-ink-muted">
      <bdi>{{ offset + 1 }}–{{ Math.min(offset + size, page.total) }} / {{ page.total }}</bdi>
      <UButton size="2xs" color="gray" icon="i-heroicons-chevron-left" class="rtl:-scale-x-100" :aria-label="t('common.previous')" :disabled="!offset" @click="offset -= size" />
      <UButton size="2xs" color="gray" icon="i-heroicons-chevron-right" class="rtl:-scale-x-100" :aria-label="t('common.next')" :disabled="offset + size >= page.total" @click="offset += size" />
    </div>
  </div>
</template>
<script setup lang="ts">
const props = defineProps<{ run: any }>()
const { t } = useI18n()
const size = 20
const search = ref('')
const query = ref('')
const split = ref('')
const offset = ref(0)
const page = ref<any>(null)
const error = ref('')
const asked = (row: any) => row.messages.find((message: any) => message.role === 'user')
function formatted(value: unknown) {
  if (typeof value === 'string') {
    try { return JSON.stringify(JSON.parse(value), null, 2) } catch { return value }
  }
  return JSON.stringify(value, null, 2)
}
let request = 0
async function load() {
  const token = ++request
  const result = await useMyFetch<any>('/model-training/runs/' + props.run.id + '/examples', {
    query: { q: query.value, split: split.value, offset: offset.value, limit: size },
  })
  if (token !== request) return
  error.value = result.error.value ? t('modelTraining.refreshError') : ''
  if (result.data.value) page.value = result.data.value
}
let typing: ReturnType<typeof setTimeout>
watch(search, (value) => {
  clearTimeout(typing)
  typing = setTimeout(() => { query.value = value }, 250)
})
watch([query, split], () => {
  if (offset.value) offset.value = 0
  else void load()
})
watch(offset, load)
onMounted(load)
onBeforeUnmount(() => {
  request++
  clearTimeout(typing)
})
</script>
