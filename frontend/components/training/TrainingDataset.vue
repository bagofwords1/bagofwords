<template>
  <div class="space-y-3" data-testid="training-dataset">
    <dl v-if="full" class="flex flex-wrap gap-x-10 gap-y-4 text-sm">
      <div v-if="run.recipe.dataset_version">
        <dt class="text-xs text-ink-muted">{{ t('modelTraining.datasetId') }}</dt>
        <dd class="mt-1 flex items-center gap-1.5 text-ink">
          <code dir="ltr" class="text-xs">{{ run.recipe.dataset_version }}</code>
          <button type="button" :aria-label="t('common.copy')" :title="t(copied ? 'common.copied' : 'common.copy')" class="text-ink-muted hover:text-ink" @click="copyId">
            <UIcon :name="copied ? 'i-heroicons-check' : 'i-heroicons-clipboard-document'" class="block size-4" />
          </button>
        </dd>
      </div>
      <div>
        <dt class="text-xs text-ink-muted">{{ t('modelTraining.examples') }}</dt>
        <dd class="mt-1 tabular-nums text-ink">{{ num(total) }}</dd>
      </div>
      <div v-if="origin">
        <dt class="text-xs text-ink-muted">{{ t('triggers.source') }}</dt>
        <dd class="mt-1 text-ink">{{ origin }}</dd>
      </div>
      <div v-if="twins?.length">
        <dt class="text-xs text-ink-muted">{{ t('modelTraining.sameData') }}</dt>
        <dd class="mt-1 flex flex-wrap gap-x-3">
          <button v-for="twin in twins" :key="twin.id" type="button" class="text-blue-600 hover:underline" @click="emit('select', twin.id)"><bdi>{{ twin.name }}</bdi></button>
        </dd>
      </div>
    </dl>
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
    <template v-if="full">
      <TrainingRows v-if="mayRead" :run="run" />
      <p v-else class="text-sm text-ink-muted">{{ t('modelTraining.authorOnly') }}</p>
    </template>
    <details v-else-if="m.samples && mayRead" class="group rounded-lg border border-line" @toggle="opened = true">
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
      <TrainingRows v-if="opened" class="border-t border-line p-3" :run="run" />
    </details>
  </div>
</template>
<script setup lang="ts">
import { copyText } from '~/utils/clipboard'
import TrainingRows from './TrainingRows.vue'
const props = defineProps<{ run: any; full?: boolean; twins?: any[] }>()
const emit = defineEmits<{ select: [id: string] }>()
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
const opened = ref(false)
const mayRead = computed(() => props.run.can_train !== false && props.run.is_author !== false)
const origin = computed(() => {
  const sources = m.value.sources || (props.run.recipe.step_id ? { query: 1 } : {})
  return ['conversations', 'query', 'authored'].filter(key => sources[key]).map(key => t('modelTraining.from_' + key)).join(' · ')
})
const copied = ref(false)
async function copyId() {
  await copyText(props.run.recipe.dataset_version)
  copied.value = true
  setTimeout(() => { copied.value = false }, 2000)
}
</script>
