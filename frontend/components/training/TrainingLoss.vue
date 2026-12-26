<template>
  <figure dir="ltr" class="space-y-4" data-testid="training-loss">
    <figcaption class="flex flex-wrap items-center gap-x-5 gap-y-1 text-xs text-ink-2">
      <div v-for="line in series" :key="line.key" class="flex items-center gap-1.5">
        <span class="h-0 w-4 border-t-2" :class="line.border" />
        {{ line.name }}
        <b class="font-medium tabular-nums text-ink">{{ format(active[line.key]) }}</b>
      </div>
      <span class="ms-auto tabular-nums text-ink-muted">{{ t('traceModal.subAgents.steps') }} · {{ active.step }} / {{ last.total_steps }}</span>
    </figcaption>
    <div class="relative ms-11 me-3 h-36 cursor-crosshair outline-none focus-visible:ring-2 focus-visible:ring-blue-500"
      role="slider" tabindex="0" :aria-label="t('modelTraining.loss')" :aria-valuemin="first"
      :aria-valuemax="last.step" :aria-valuenow="active.step" :aria-valuetext="active.step + ' · ' + format(active.loss)"
      @pointermove="inspect" @pointerleave="index = null" @blur="index = null"
      @keydown.left.prevent="shift(-1)" @keydown.right.prevent="shift(1)">
      <div v-for="tick in [0, 1, 2, 3, 4]" :key="tick" class="absolute w-full border-t border-dashed border-line" :style="{ top: tick * 25 + '%' }">
        <span class="absolute -start-11 w-9 -translate-y-1/2 text-end text-2xs tabular-nums text-ink-muted">{{ format(upper - tick * interval, interval < .01 ? 3 : 2) }}</span>
      </div>
      <svg viewBox="0 0 100 100" preserveAspectRatio="none" class="absolute inset-0 h-full w-full overflow-visible" aria-hidden="true">
        <defs>
          <linearGradient :id="gradient" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#3b82f6" stop-opacity=".16" />
            <stop offset="100%" stop-color="#3b82f6" stop-opacity=".01" />
          </linearGradient>
        </defs>
        <polygon :points="area" :fill="'url(#' + gradient + ')'" />
        <polyline v-for="line in series" :key="line.key" :points="line.points" fill="none" stroke-width="2.25"
          stroke-linejoin="round" stroke-linecap="round" :stroke="line.color" :stroke-dasharray="line.dash" vector-effect="non-scaling-stroke" />
      </svg>
      <div v-if="index !== null" class="absolute inset-y-0 border-s border-ink-muted/40" :style="{ left: x(active) + '%' }" />
      <div v-for="line in series" :key="line.key">
        <span v-for="d in line.dots" :key="d.step" class="absolute size-2 -translate-x-1/2 -translate-y-1/2 rounded-full ring-2 ring-surface"
          :class="{ 'scale-125': d.step === active.step }" :style="{ backgroundColor: line.color, left: x(d) + '%', top: y(d[line.key]) + '%' }" />
      </div>
    </div>
    <div class="relative ms-11 me-3 h-4 text-2xs tabular-nums text-ink-muted">
      <span v-for="step in ticks" :key="step" class="absolute -translate-x-1/2" :style="{ left: x({step}) + '%' }">{{ step }}</span>
    </div>
  </figure>
</template>
<script setup lang="ts">
const props = defineProps<{ curve: any[] }>()
const { t, locale } = useI18n()
const gradient = 'loss-' + useId().replace(/:/g, '')
const index = ref<number | null>(null)
const last = computed(() => props.curve.at(-1))
const active = computed(() => props.curve[index.value ?? -1] ?? last.value)
const format = (v: number, digits = 3) => v == null ? '—' : new Intl.NumberFormat(locale.value, { maximumFractionDigits: digits }).format(v)
const values = computed(() => props.curve.flatMap(d => [d.loss, d.validation_loss]).filter(Number.isFinite))
const interval = computed(() => {
  const span = Math.max(...values.value) - Math.min(...values.value)
  return Math.max(0.001, Number(((span || Math.max(...values.value) * .2) / 3).toPrecision(2)))
})
const upper = computed(() => Math.max(4, Math.ceil(Math.max(...values.value) / interval.value)) * interval.value)
// Decision runs record the untrained loss as step 0.
const first = computed(() => props.curve[0].step)
const x = (d: any) => 100 * (d.step - first.value) / Math.max(1, (last.value.total_steps || last.value.step) - first.value)
const y = (loss: number) => 25 * (upper.value - loss) / interval.value
const ticks = computed(() => {
  const n = last.value.total_steps || last.value.step
  const start = first.value
  const gaps = Math.min(5, n - start)
  return Array.from({ length: gaps + 1 }, (_, i) => start + Math.round(i * (n - start) / Math.max(1, gaps)))
})
const series = computed(() => [
  { key: 'loss', name: t('modelTraining.train'), color: '#2563eb', border: 'border-blue-600', dash: undefined },
  { key: 'validation_loss', name: t('modelTraining.validation'), color: '#0d9488', border: 'border-dashed border-teal-600', dash: '5 5' },
].map(line => {
  const rows = props.curve.filter(d => d[line.key] != null)
  return { ...line, points: rows.map(d => x(d) + ',' + y(d[line.key])).join(' '),
    dots: rows.length <= 12 ? rows : rows.filter(d => d.step === active.value.step) }
}).filter(line => line.points))
const area = computed(() => x(props.curve[0]) + ',100 ' + series.value[0]?.points + ' ' + x(last.value) + ',100')
function inspect(event: PointerEvent) {
  const bounds = (event.currentTarget as HTMLElement).getBoundingClientRect()
  const at = 100 * (event.clientX - bounds.left) / bounds.width
  index.value = props.curve.reduce((best, d, i) => Math.abs(x(d) - at) < Math.abs(x(props.curve[best]) - at) ? i : best, 0)
}
function shift(n: number) {
  index.value = Math.max(0, Math.min(props.curve.length - 1, (index.value ?? props.curve.length - 1) + n))
}
</script>
