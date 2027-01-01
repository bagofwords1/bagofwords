<template>
  <!-- The checked number over time, with the rule's limit. Only for numbers:
       text, dates and yes/no read better in the table below it. -->
  <figure v-if="bars.length > 1" data-testid="watch-chart">
    <figcaption class="mb-2 text-xs text-ink-muted">{{ $t('watches.lastChecks', { column: `\u2068${label}\u2069`, n: bars.length }) }}</figcaption>
    <div class="relative h-32" dir="ltr">
      <div class="absolute inset-0 flex items-stretch gap-[2px]">
        <div v-for="b in bars" :key="b.id" class="relative min-w-0 flex-1" :title="`${b.when}: ${b.text}`">
          <div
            v-if="b.value !== null" class="absolute inset-x-0 mx-auto max-w-[28px] rounded-sm"
            :class="b.matched ? 'bg-amber-500' : 'bg-blue-300 dark:bg-blue-700'"
            :style="{ bottom: `${Math.min(y(0), y(b.value))}%`, height: `max(2px, ${Math.abs(y(b.value) - y(0))}%)` }"
          />
        </div>
      </div>
      <div v-if="limit !== null" class="pointer-events-none absolute inset-x-0 border-t border-dashed border-ink-muted" :style="{ bottom: `${y(limit)}%` }">
        <span class="absolute -top-4 end-0 bg-surface px-1 text-2xs text-ink-muted nums">{{ $t('watches.limit', { value: watchNumber(limit) }) }}</span>
      </div>
    </div>
    <div class="mt-1 flex justify-between text-2xs text-ink-muted nums" dir="ltr"><span>{{ bars[0].when }}</span><span>{{ bars[bars.length - 1].when }}</span></div>
  </figure>
</template>

<script setup lang="ts">
import { headlineValue, watchNumber, type WatchRule } from '~/utils/watches'

const props = defineProps<{ rule: WatchRule; checks: any[] }>()
const { t } = useI18n()
const { formatDateTime } = useFormatDate()

const condition = computed(() => props.rule?.conditions?.[0])
const label = computed(() => (props.rule?.has_rows ? t('watches.rowsMatching') : condition.value?.column || ''))
const numeric = computed(() => props.rule?.has_rows || condition.value?.type === 'number')
const limit = computed(() => (!props.rule?.has_rows && condition.value && ['lt', 'gt'].includes(condition.value.op) ? Number(condition.value.value) : null))
const bars = computed(() => (!numeric.value ? [] : [...props.checks].slice(0, 30).reverse().map((c) => {
  const raw = props.rule?.has_rows ? (c.value ? c.value.matched_rows ?? 0 : null) : c.value?.items?.[0]?.value
  return { id: c.id, when: formatDateTime(c.checked_at), matched: !!c.matched, value: typeof raw === 'number' ? raw : null, text: headlineValue(props.rule, c.value, t) || t(`watches.status.${c.status}`) }
})))
const range = computed(() => {
  const all = [0, limit.value ?? 0, ...bars.value.map((b) => b.value ?? 0)]
  const top = Math.max(...all), low = Math.min(...all)
  return { low, span: (top - low) * 1.15 || 1 }
})
const y = (v: number) => ((v - range.value.low) / range.value.span) * 100
</script>
