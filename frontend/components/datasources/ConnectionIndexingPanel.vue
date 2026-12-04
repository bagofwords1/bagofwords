<template>
  <div class="connection-indexing min-w-0" data-testid="connection-indexing">
    <!-- Nothing loaded yet: a spinner, or why it could not load. -->
    <div v-if="!loaded && !loadError" class="flex justify-center py-10" data-testid="indexing-loading">
      <Spinner class="h-5 w-5" />
    </div>
    <div v-else-if="!loaded" role="alert" class="flex flex-col items-center gap-2 rounded-lg border border-dashed border-line px-6 py-10 text-center" data-testid="indexing-unavailable">
      <UIcon name="i-heroicons-exclamation-triangle" class="h-6 w-6 text-amber-500" aria-hidden="true" />
      <p class="text-sm font-medium text-ink">{{ $t('connectionIndexing.unavailableTitle') }}</p>
      <p class="max-w-md text-xs text-ink-muted">{{ loadError }}</p>
      <UButton size="xs" color="gray" variant="soft" icon="i-heroicons-arrow-path" class="mt-1" :loading="refreshing" @click="refresh">{{ $t('common.retry') }}</UButton>
    </div>
    <template v-else>
      <!-- Where the index stands, and the one action: Reindex (Stop while it runs). -->
      <div class="flex flex-wrap items-start gap-x-4 gap-y-3" data-testid="indexing-summary">
        <div class="min-w-0 flex-1">
          <div class="flex items-center gap-2 text-sm text-ink">
            <span v-if="current && isActive(current)" class="h-2 w-2 shrink-0 rounded-full bg-blue-500 motion-safe:animate-pulse" aria-hidden="true" />
            <UIcon v-else :name="headlineIcon.name" class="h-4 w-4 shrink-0" :class="headlineIcon.class" aria-hidden="true" />
            <span class="font-medium break-words" data-testid="indexing-headline">{{ headline }}</span>
          </div>
          <div v-if="current && isActive(current)" class="mt-2 max-w-md">
            <div role="progressbar" :aria-label="headline" :aria-valuenow="percent(current) ?? undefined" aria-valuemin="0" aria-valuemax="100" class="h-1.5 w-full overflow-hidden rounded bg-surface-muted">
              <div class="h-full bg-blue-500 transition-all duration-300" :class="{ 'w-1/3 motion-safe:animate-pulse': percent(current) === null }" :style="percent(current) !== null ? { width: percent(current) + '%' } : {}" />
            </div>
          </div>
          <p class="mt-1 text-xs text-ink-muted" data-testid="indexing-subline">{{ subline }}</p>
        </div>
        <div class="flex shrink-0 items-center gap-2">
          <UButton size="xs" color="gray" variant="ghost" icon="i-heroicons-arrow-path" :loading="refreshing" :aria-label="$t('connectionQueries.refresh')" @click="refresh" />
          <UButton v-if="current && isActive(current)" size="sm" color="red" variant="soft" icon="i-heroicons-stop-circle" :loading="stopping" data-testid="indexing-stop" @click="stopRun">
            {{ stopping ? $t('data.stopping') : $t('data.stop') }}
          </UButton>
          <UButton v-else size="sm" color="gray" icon="i-heroicons-arrow-path" :loading="starting" :disabled="disabled" data-testid="indexing-reindex" @click="reindex">
            {{ $t(personal ? 'data.reindexMine' : 'data.reindex') }}
          </UButton>
        </div>
      </div>
      <p v-if="actionError" role="alert" class="mt-2 text-xs text-red-600" data-testid="indexing-action-error">{{ actionError }}</p>
      <p v-if="loadError" role="alert" class="mt-2 text-xs text-red-600">{{ loadError }}</p>

      <!-- Run history -->
      <section class="mt-6" aria-labelledby="indexing-runs-heading">
        <div class="flex flex-wrap items-center gap-2">
          <h4 id="indexing-runs-heading" class="me-auto text-sm font-medium text-ink">{{ $t('connectionIndexing.runsTitle') }}</h4>
          <USelectMenu v-model="statusFilter" :options="statusOptions" value-attribute="value" option-attribute="label" size="xs" class="w-40" data-testid="indexing-status-filter" />
        </div>
        <div v-if="!runs.length" class="mt-2 rounded-lg border border-dashed border-line px-4 py-6 text-center text-sm text-ink-muted" data-testid="indexing-runs-empty">
          {{ statusFilter === 'all' ? $t('connectionIndexing.noRuns') : $t('connectionIndexing.noMatches') }}
        </div>
        <div v-else class="mt-2 overflow-x-auto rounded-lg border border-line">
          <table class="w-full text-xs" data-testid="indexing-runs-table">
            <thead class="bg-surface-subtle text-ink-muted">
              <tr>
                <th class="w-6 px-0 py-2" />
                <th class="px-3 py-2 text-start font-medium">{{ $t('connectionQueries.colStatus') }}</th>
                <th class="px-3 py-2 text-start font-medium">{{ $t('connectionIndexing.colStarted') }}</th>
                <th class="px-3 py-2 text-end font-medium">{{ $t('connectionQueries.colDuration') }}</th>
                <th class="px-3 py-2 text-start font-medium">{{ $t('connectionIndexing.colTrigger') }}</th>
                <th class="px-3 py-2 text-start font-medium">{{ $t('connectionIndexing.colResult') }}</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-line">
              <template v-for="run in runs" :key="run.id">
                <tr class="cursor-pointer hover:bg-surface-subtle" :data-testid="`indexing-run-${run.id}`" :data-status="run.status" :aria-expanded="expanded === run.id" tabindex="0" @click="toggle(run.id)" @keydown.enter.prevent="toggle(run.id)" @keydown.space.prevent="toggle(run.id)">
                  <td class="ps-2 pe-0 py-2 align-top text-ink-muted">
                    <UIcon :name="expanded === run.id ? 'i-heroicons-chevron-down' : 'i-heroicons-chevron-right'" class="h-3.5 w-3.5 rtl:-scale-x-100" :class="{ 'rtl:scale-x-100': expanded === run.id }" aria-hidden="true" />
                  </td>
                  <td class="px-3 py-2 align-top whitespace-nowrap"><StatusChip :status="run.status" /></td>
                  <td class="px-3 py-2 align-top whitespace-nowrap text-ink-2" :title="relativeTime(run.started_at || run.created_at)">{{ when(run.started_at || run.created_at) }}</td>
                  <td class="px-3 py-2 align-top text-end nums text-ink-2 whitespace-nowrap" data-testid="indexing-run-duration">{{ duration(liveSeconds(run)) }}</td>
                  <td class="px-3 py-2 align-top text-ink-2">
                    <span class="block max-w-[11rem] truncate" data-testid="indexing-run-trigger">{{ triggerLabel(run) }}</span>
                    <span v-if="triggerWho(run)" class="block max-w-[11rem] truncate text-2xs text-ink-muted" data-testid="indexing-run-who">{{ triggerWho(run) }}</span>
                    <span v-if="run.scope === 'user'" class="mt-0.5 inline-flex max-w-[11rem] items-center rounded bg-surface-muted px-1 py-px text-2xs text-ink-muted" data-testid="indexing-run-scope">
                      <span class="truncate">{{ $t('connectionIndexing.scopeUser', { name: run.scope_user?.name || $t('connectionIndexing.someone') }) }}</span>
                    </span>
                  </td>
                  <td class="max-w-[20rem] px-3 py-2 align-top" data-testid="indexing-run-result">
                    <span class="block truncate" :class="run.status === 'failed' ? 'text-red-600' : 'text-ink-2'" :title="resultLine(run)">{{ resultLine(run) }}</span>
                    <span v-if="run.skipped_count && run.status === 'completed'" class="mt-0.5 block text-2xs text-amber-700 dark:text-amber-400" data-testid="indexing-run-skipped">{{ $t('connectionIndexing.skippedCount', { n: run.skipped_count }, run.skipped_count) }}</span>
                  </td>
                </tr>
                <tr v-if="expanded === run.id">
                  <td colspan="6" class="bg-surface-subtle px-3 pb-3 pt-2">
                    <RunDetail :run="detail && detail.id === run.id ? detail : null" :error="detailError" />
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
        <div v-if="hasMore" class="mt-2 flex justify-center">
          <UButton size="xs" color="gray" variant="ghost" :loading="loadingMore" data-testid="indexing-load-more" @click="loadMore">{{ $t('connectionQueries.loadMore') }}</UButton>
        </div>
        <p class="mt-3 text-2xs text-ink-muted">{{ $t('connectionIndexing.retentionNote') }}</p>
      </section>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, defineComponent, h, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import Spinner from '~/components/Spinner.vue'
import { stopConnectionIndexing } from '~/composables/useConnectionStatus'

interface RunUser { id: string; name?: string | null }
interface RunEvent { ts?: string | null; level?: string; phase?: string | null; message: string; omitted?: number }
interface IndexingRun {
  id: string
  status: string
  scope: string
  scope_user?: RunUser | null
  trigger?: string | null
  triggered_by?: RunUser | null
  created_at?: string | null
  started_at?: string | null
  finished_at?: string | null
  last_activity_at?: string | null
  duration_s?: number | null
  phase?: string | null
  progress_done: number
  progress_total: number
  error?: string | null
  item_count?: number | null
  item_noun?: string | null
  item_noun_plural?: string | null
  skipped_count: number
  attempt: number
  stats?: Record<string, any> | null
  events?: RunEvent[] | null
}

const props = defineProps<{
  connectionId: string
  connectionName?: string
  active?: boolean
  // The connection is managed with the viewer's own account: Reindex and Stop
  // act on their catalog, not the shared one.
  personal?: boolean
  disabled?: boolean
}>()
const emit = defineEmits<{ (e: 'changed'): void }>()

const { t, te } = useI18n()
const { relativeTime } = useRelativeTime()
const { format, formatDateTime, toDate } = useFormatDate()
const { getErrorMessage } = useErrorMessage()

const PAGE = 20
const runs = ref<IndexingRun[]>([])
const total = ref(0)
const loaded = ref(false)
const loadError = ref('')
const refreshing = ref(false)
const loadingMore = ref(false)
const starting = ref(false)
const stopping = ref(false)
const actionError = ref('')
const statusFilter = ref('all')
const expanded = ref<string | null>(null)
const detail = ref<IndexingRun | null>(null)
const detailError = ref('')
const now = ref(Date.now())
// The newest run of the scope the button acts on, whatever the filter shows.
const current = ref<IndexingRun | null>(null)

const scope = computed(() => (props.personal ? 'user' : 'org'))
const hasMore = computed(() => runs.value.length < total.value)
const statusOptions = computed(() => [
  { value: 'all', label: t('connectionQueries.filterAll') },
  ...['completed', 'failed', 'cancelled', 'running', 'pending'].map(value => ({ value, label: t(`connectionIndexing.status.${value}`) })),
])

function isActive(run?: IndexingRun | null): boolean {
  return !!run && (run.status === 'pending' || run.status === 'running')
}
function percent(run: IndexingRun): number | null {
  if (run.status !== 'running' || !run.progress_total) return null
  return Math.min(100, Math.floor((run.progress_done / run.progress_total) * 100))
}
function phaseLabel(phase?: string | null): string {
  if (!phase) return t('connectionIndexing.status.running')
  const key = `data.setupPhases.${phase}`
  return te(key) ? t(key) : String(phase).replace(/_/g, ' ')
}
function duration(seconds: number | null | undefined): string {
  if (seconds == null) return '—'
  if (seconds < 60) return t('connectionIndexing.seconds', { n: seconds < 10 ? Math.round(seconds * 10) / 10 : Math.round(seconds) })
  const m = Math.floor(seconds / 60)
  if (m < 60) return t('connectionIndexing.minutes', { m, s: Math.round(seconds - m * 60) })
  return t('connectionIndexing.hours', { h: Math.floor(m / 60), m: m % 60 })
}
// A run in flight keeps counting between polls.
function liveSeconds(run: IndexingRun): number | null {
  if (run.status === 'running' && run.started_at) {
    const start = toDate(run.started_at)
    if (!isNaN(start.getTime())) return Math.max(0, (now.value - start.getTime()) / 1000)
  }
  return run.duration_s ?? null
}
function when(iso?: string | null): string {
  return iso ? formatDateTime(iso, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : '—'
}
function itemsLabel(run: IndexingRun): string {
  const n = run.item_count ?? 0
  // The server names the unit in English; "table" has a translation here.
  const tables = !run.item_noun || run.item_noun === 'table'
  const noun = n === 1
    ? (tables ? t('data.nounTable') : run.item_noun)
    : (tables ? t('data.nounTables') : (run.item_noun_plural || `${run.item_noun}s`))
  return `${n.toLocaleString()} ${noun}`
}
function triggerLabel(run: IndexingRun): string {
  return run.trigger && te(`connectionIndexing.trigger.${run.trigger}`)
    ? t(`connectionIndexing.trigger.${run.trigger}`)
    : t('connectionIndexing.trigger.unknown')
}
function triggerWho(run: IndexingRun): string {
  if (run.triggered_by) return run.triggered_by.name || t('connectionIndexing.removedUser')
  return run.trigger === 'schedule' ? t('connectionQueries.system') : ''
}
function oneLine(text?: string | null): string {
  return (text || '').replace(/\s+/g, ' ').trim()
}
function resultLine(run: IndexingRun): string {
  if (run.status === 'completed') return run.item_count != null ? itemsLabel(run) : t('connectionIndexing.status.completed')
  if (run.status === 'failed') return oneLine(run.error) || t('data.indexingFailed')
  if (run.status === 'cancelled') return oneLine(run.error) || t('data.indexingStopped')
  if (run.status === 'pending') return t('data.setupQueued')
  const count = run.progress_total ? ` (${run.progress_done.toLocaleString()}/${run.progress_total.toLocaleString()})` : ''
  return `${phaseLabel(run.phase)}${count}`
}

const headlineIcon = computed(() => {
  const run = current.value
  if (!run) return { name: 'i-heroicons-minus-circle', class: 'text-ink-muted' }
  if (run.status === 'failed') return { name: 'i-heroicons-exclamation-triangle', class: 'text-red-600' }
  if (run.status === 'cancelled') return { name: 'i-heroicons-stop-circle', class: 'text-ink-muted' }
  if (run.skipped_count) return { name: 'i-heroicons-exclamation-triangle', class: 'text-amber-600' }
  return { name: 'i-heroicons-check-circle', class: 'text-green-600' }
})
const headline = computed(() => {
  const run = current.value
  if (!run) return t('connectionIndexing.neverIndexed')
  if (run.status === 'pending') return t('data.setupQueued')
  if (run.status === 'running') {
    const p = percent(run)
    return `${resultLine(run)}${p !== null ? ` · ${p}%` : ''}`
  }
  if (run.status === 'failed') return t('data.indexingFailed')
  if (run.status === 'cancelled') return t('data.indexingStopped')
  return run.item_count != null ? t('connectionIndexing.indexedCount', { items: itemsLabel(run) }) : t('connectionIndexing.status.completed')
})
const subline = computed(() => {
  const run = current.value
  if (!run) return t('connectionIndexing.neverIndexedHint')
  if (run.status === 'pending') return t('connectionIndexing.queuedSince', { time: relativeTime(run.created_at) })
  if (run.status === 'running') return t('connectionIndexing.runningFor', { time: duration(liveSeconds(run)) })
  const parts = [relativeTime(run.finished_at || run.created_at), duration(run.duration_s)]
  if (run.status === 'completed' && run.skipped_count) parts.push(t('connectionIndexing.skippedCount', { n: run.skipped_count }, run.skipped_count))
  if (run.status === 'failed' && run.error) return `${parts.join(' · ')} — ${oneLine(run.error)}`
  return parts.join(' · ')
})

async function fetchRuns(limit = Math.max(PAGE, runs.value.length)) {
  const query: Record<string, any> = { limit: Math.min(100, limit), offset: 0 }
  if (statusFilter.value !== 'all') query.status = statusFilter.value
  const { data, error } = await useMyFetch(`/connections/${props.connectionId}/indexing/runs`, { method: 'GET', query })
  if (error.value) {
    loadError.value = getErrorMessage(error.value, t('connectionIndexing.loadFailed'))
    return
  }
  const body: any = data.value || {}
  const wasActive = isActive(current.value)
  loadError.value = ''
  runs.value = body.runs || []
  total.value = body.total || 0
  if (statusFilter.value === 'all') {
    current.value = runs.value.find(run => run.scope === scope.value) || null
  } else {
    await fetchCurrent()
  }
  loaded.value = true
  // A run just ended: whoever shows this connection elsewhere should re-read it.
  if (wasActive && !isActive(current.value)) emit('changed')
}
async function fetchCurrent() {
  const { data, error } = await useMyFetch(`/connections/${props.connectionId}/indexing/runs`, { method: 'GET', query: { limit: 10, offset: 0 } })
  if (!error.value) current.value = (((data.value as any)?.runs || []) as IndexingRun[]).find(run => run.scope === scope.value) || null
}
async function fetchDetail(id: string) {
  const { data, error } = await useMyFetch(`/connections/${props.connectionId}/indexing/runs/${id}`, { method: 'GET' })
  if (expanded.value !== id) return
  if (error.value) {
    detailError.value = getErrorMessage(error.value, t('connectionIndexing.loadFailed'))
    return
  }
  detailError.value = ''
  detail.value = data.value as IndexingRun
}
async function refresh() {
  refreshing.value = true
  try {
    await fetchRuns()
    if (expanded.value) await fetchDetail(expanded.value)
  } finally {
    refreshing.value = false
  }
}
async function loadMore() {
  loadingMore.value = true
  try {
    await fetchRuns(runs.value.length + PAGE)
  } finally {
    loadingMore.value = false
  }
}
function toggle(id: string) {
  if (expanded.value === id) {
    expanded.value = null
    return
  }
  expanded.value = id
  detail.value = null
  detailError.value = ''
  fetchDetail(id)
}

async function reindex() {
  if (starting.value) return
  starting.value = true
  actionError.value = ''
  try {
    const action = props.personal ? 'my-schema/refresh?background=true' : 'reindex'
    const { error } = await useMyFetch(`/connections/${props.connectionId}/${action}`, { method: 'POST' })
    if (error.value) {
      actionError.value = getErrorMessage(error.value, t('data.reindexFailed'))
      return
    }
    statusFilter.value = 'all'
    // Restart the poll: the idle one would not look again for 20 seconds.
    start()
    emit('changed')
  } finally {
    starting.value = false
  }
}
async function stopRun() {
  if (stopping.value) return
  stopping.value = true
  actionError.value = ''
  try {
    await stopConnectionIndexing(props.connectionId, props.personal ? 'user' : 'org')
    await refresh()
    emit('changed')
  } catch (e: any) {
    actionError.value = getErrorMessage(e, t('data.stopFailed'))
  } finally {
    stopping.value = false
  }
}

// Live: every 2s while a run is in flight (the list, and the open run's log),
// every 20s otherwise so a scheduled run shows up without a reload.
let pollTimer: ReturnType<typeof setTimeout> | null = null
let clockTimer: ReturnType<typeof setInterval> | null = null
let generation = 0
function anyActive(): boolean {
  return isActive(current.value) || runs.value.some(isActive)
}
function schedule(mine: number) {
  pollTimer = setTimeout(async () => {
    if (mine !== generation) return
    const openRun = runs.value.find(run => run.id === expanded.value)
    const followLog = !!openRun && isActive(openRun)
    await fetchRuns()
    if (mine !== generation) return
    if (expanded.value && followLog) await fetchDetail(expanded.value)
    if (mine === generation) schedule(mine)
  }, anyActive() ? 2000 : 20000)
}
function start() {
  stop()
  const mine = generation
  refresh().then(() => { if (mine === generation) schedule(mine) })
  clockTimer = setInterval(() => { now.value = Date.now() }, 1000)
}
function stop() {
  generation++
  if (pollTimer) clearTimeout(pollTimer)
  if (clockTimer) clearInterval(clockTimer)
  pollTimer = clockTimer = null
}
// The parent starts or stops a run from its own button: read it right away.
function reload() {
  if (props.active === false) return
  start()
}
defineExpose({ reload })

watch(statusFilter, () => { expanded.value = null; fetchRuns(PAGE) })
watch(() => [props.connectionId, props.active, props.personal], () => {
  if (props.active === false) stop()
  else start()
})
onMounted(() => { if (props.active !== false) start() })
onBeforeUnmount(stop)

// ── Small presentational pieces ─────────────────────────────────────────────
const STATUS_STYLES: Record<string, string> = {
  running: 'bg-blue-50 text-blue-700 dark:bg-blue-950 dark:text-blue-300',
  pending: 'bg-amber-50 text-amber-800 dark:bg-amber-950 dark:text-amber-300',
  completed: 'bg-green-50 text-green-700 dark:bg-green-950 dark:text-green-300',
  failed: 'bg-red-50 text-red-700 dark:bg-red-950 dark:text-red-300',
  cancelled: 'bg-surface-muted text-ink-2',
}
const StatusChip = defineComponent({
  props: { status: { type: String, required: true } },
  setup(p) {
    return () => h('span', {
      class: ['inline-flex shrink-0 items-center gap-1 rounded-md px-1.5 py-0.5 text-2xs font-medium', STATUS_STYLES[p.status] || STATUS_STYLES.cancelled],
      'data-status': p.status,
    }, [
      p.status === 'running' ? h('span', { class: 'h-1.5 w-1.5 rounded-full bg-blue-500 motion-safe:animate-pulse' }) : null,
      te(`connectionIndexing.status.${p.status}`) ? t(`connectionIndexing.status.${p.status}`) : p.status,
    ])
  },
})

function logTime(ts?: string | null): string {
  return ts ? format(ts, { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }) : ''
}
// The log as text: what gets copied into a ticket or downloaded.
function logText(run: IndexingRun): string {
  const head = [
    `${props.connectionName || props.connectionId} — ${t('connectionIndexing.runLabel')} ${run.id}`,
    `${t('connectionQueries.colStatus')}: ${run.status}`,
    `${t('connectionIndexing.colTrigger')}: ${[triggerLabel(run), triggerWho(run)].filter(Boolean).join(' — ')}`,
    `${t('connectionQueries.started')}: ${run.started_at || run.created_at || ''}`,
    `${t('connectionQueries.ended')}: ${run.finished_at || ''}`,
  ]
  if (run.error) head.push(`${t('connectionIndexing.error')}: ${run.error}`)
  const lines = (run.events || []).map(ev => `${ev.ts || ''}\t${(ev.level || 'info').toUpperCase()}\t${ev.message}`)
  return [...head, '', ...lines, ''].join('\n')
}

const RunDetail = defineComponent({
  props: {
    run: { type: Object as () => IndexingRun | null, default: null },
    error: { type: String, default: '' },
  },
  setup(p) {
    const copied = ref(false)
    async function copy() {
      if (!p.run) return
      try {
        await navigator.clipboard.writeText(logText(p.run))
        copied.value = true
        setTimeout(() => { copied.value = false }, 1500)
      } catch { /* clipboard unavailable */ }
    }
    function download() {
      if (!p.run) return
      const url = URL.createObjectURL(new Blob([logText(p.run)], { type: 'text/plain;charset=utf-8' }))
      const a = document.createElement('a')
      a.href = url
      a.download = `indexing-run-${p.run.id}.log`
      document.body.appendChild(a)
      a.click()
      a.remove()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    }
    return () => {
      if (p.error) return h('p', { role: 'alert', class: 'py-2 text-xs text-red-600' }, p.error)
      const run = p.run
      if (!run) return h('div', { class: 'flex justify-center py-4' }, [h(Spinner, { class: 'h-4 w-4' })])
      const stats = run.stats || {}
      const facts: Array<[string, string]> = []
      facts.push([t('connectionIndexing.colTrigger'), [triggerLabel(run), triggerWho(run)].filter(Boolean).join(' — ')])
      if (run.scope === 'user') facts.push([t('connectionIndexing.scope'), t('connectionIndexing.scopeUser', { name: run.scope_user?.name || t('connectionIndexing.someone') })])
      facts.push([t('connectionIndexing.queued'), run.created_at ? formatDateTime(run.created_at) : '—'])
      if (run.started_at) facts.push([t('connectionQueries.started'), formatDateTime(run.started_at)])
      if (run.finished_at) facts.push([t('connectionQueries.ended'), formatDateTime(run.finished_at)])
      if (run.attempt > 1) facts.push([t('connectionIndexing.attempt'), t('connectionIndexing.attemptValue', { n: run.attempt })])
      if (stats.units_reused) facts.push([t('connectionIndexing.reused'), Number(stats.units_reused).toLocaleString()])
      if (stats.units_saved) facts.push([t('connectionIndexing.kept'), Number(stats.units_saved).toLocaleString()])
      const skipped: Array<Record<string, any>> = Array.isArray(stats.unreadable_datasets) ? stats.unreadable_datasets : []
      const events = run.events || []
      return h('div', { class: 'space-y-3', 'data-testid': 'indexing-run-detail' }, [
        run.error ? h('p', { class: 'whitespace-pre-wrap break-words rounded-md bg-red-50 px-3 py-2 text-xs text-red-700 dark:bg-red-950 dark:text-red-300', 'data-testid': 'indexing-run-error' }, run.error) : null,
        h('dl', { class: 'grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-2xs' }, facts.flatMap(([k, v]) => [
          h('dt', { class: 'text-ink-muted' }, k),
          h('dd', { class: 'break-words text-ink-2' }, v),
        ])),
        skipped.length ? h('div', { 'data-testid': 'indexing-run-skipped-list' }, [
          h('p', { class: 'text-2xs font-medium text-amber-700 dark:text-amber-400' }, t('connectionIndexing.skippedTitle', { n: skipped.length }, skipped.length)),
          h('ul', { class: 'mt-1 max-h-40 space-y-1 overflow-y-auto text-2xs' }, skipped.slice(0, 50).map(entry => h('li', { class: 'flex gap-2' }, [
            h('code', { class: 'shrink-0 font-mono text-ink', dir: 'ltr' }, String(entry.datasetName || entry.name || entry.datasetId || '?')),
            entry.reason ? h('span', { class: 'min-w-0 break-words text-ink-muted', dir: 'auto' }, String(entry.reason)) : null,
          ]))),
          skipped.length > 50 ? h('p', { class: 'mt-1 text-2xs text-ink-muted' }, t('connectionIndexing.andMore', { n: skipped.length - 50 })) : null,
        ]) : null,
        h('div', {}, [
          h('div', { class: 'flex items-center gap-2' }, [
            h('p', { class: 'me-auto text-2xs font-medium text-ink-2' }, t('connectionIndexing.logTitle', { n: events.length })),
            h('button', { type: 'button', class: 'rounded border border-line bg-surface px-2 py-0.5 text-2xs text-ink-2 hover:text-ink', 'data-testid': 'indexing-log-copy', onClick: (e: Event) => { e.stopPropagation(); copy() } },
              copied.value ? t('connectionQueries.copied') : t('connectionQueries.copy')),
            h('button', { type: 'button', class: 'rounded border border-line bg-surface px-2 py-0.5 text-2xs text-ink-2 hover:text-ink', 'data-testid': 'indexing-log-download', onClick: (e: Event) => { e.stopPropagation(); download() } },
              t('connectionIndexing.download')),
          ]),
          events.length
            ? h('div', { class: 'mt-1.5 max-h-72 space-y-0.5 overflow-y-auto rounded-md bg-surface-muted p-2 text-left font-mono text-2xs', dir: 'ltr', 'data-testid': 'indexing-run-log' }, events.map(ev => h('div', { class: 'flex gap-2', 'data-level': ev.level || 'info' }, [
              h('span', { class: 'flex-none text-ink-muted' }, logTime(ev.ts)),
              h('span', {
                class: ['min-w-0 whitespace-pre-wrap break-words',
                  ev.level === 'error' ? 'text-red-600' : (ev.level === 'warn' || ev.level === 'warning') ? 'text-amber-700 dark:text-amber-400' : ev.omitted ? 'italic text-ink-muted' : 'text-ink-2'],
              }, ev.message),
            ])))
            : h('p', { class: 'mt-1 text-2xs text-ink-muted' }, t('connectionIndexing.noLog')),
        ]),
      ])
    }
  },
})
</script>
